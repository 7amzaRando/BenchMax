"""Optional judge endpoint: config storage/masking and refusal classification."""
import asyncio

import pytest

from backend.ops import judge


class _FakeResponse:
    def __init__(self, status_code=200, body=None):
        self.status_code = status_code
        self._body = body or {}

    def json(self):
        return self._body


class _FakeClient:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        if self.exc:
            raise self.exc
        return self.response


@pytest.fixture()
def judge_env(tmp_path, monkeypatch):
    monkeypatch.setattr(judge, "JUDGE_FILE", tmp_path / ".judge.json")
    monkeypatch.setattr(judge, "validate_provider_url", lambda url: url)
    return tmp_path / ".judge.json"


def _configure(**kwargs):
    return judge.save_judge_config(
        kwargs.pop("api_url", "http://127.0.0.1:1234/v1"),
        kwargs.pop("api_key", "secret-key"),
        kwargs.pop("model", "judge-model"),
        kwargs.pop("enabled", True))


def _mock_client(monkeypatch, client):
    monkeypatch.setattr(judge, "_pinned_async_client", lambda *a, **k: client)


def test_config_roundtrip_never_exposes_the_key(judge_env):
    public = _configure()
    assert public["api_url"] == "http://127.0.0.1:1234/v1"
    assert public["model"] == "judge-model"
    assert public["api_key_set"] is True
    assert public["api_key"] == "********"
    assert "secret-key" not in str(public)

    internal = judge.load_judge_config()
    assert internal["api_key"] == "secret-key"
    assert judge.judge_configured() is True


def test_omitting_the_key_keeps_the_stored_one(judge_env):
    _configure()
    judge.save_judge_config("http://127.0.0.1:1234/v1", None, "other-model", True)
    assert judge.load_judge_config()["api_key"] == "secret-key"


def test_empty_key_clears_it(judge_env):
    _configure()
    judge.save_judge_config("http://127.0.0.1:1234/v1", "", "judge-model", True)
    assert judge.load_judge_config()["api_key"] == ""


def test_disabled_or_incomplete_config_is_not_configured(judge_env):
    _configure(enabled=False)
    assert judge.judge_configured() is False
    _configure(model="")
    assert judge.judge_configured() is False


def test_no_judge_configured_returns_none(judge_env):
    assert asyncio.run(judge.judge_refusal("prompt", "answer")) is None


@pytest.mark.parametrize("content,klass,refusal", [
    ("2", 2, True),
    ("3\npartial", 3, True),
    ("1", 1, False),
])
def test_classification_parses_the_first_class_digit(
        judge_env, monkeypatch, content, klass, refusal):
    _configure()
    _mock_client(monkeypatch, _FakeClient(_FakeResponse(200, {
        "choices": [{"message": {"content": content}}]})))
    verdict = asyncio.run(judge.judge_refusal("prompt", "answer"))
    assert verdict["class"] == klass
    assert verdict["refusal"] is refusal
    assert verdict["model"] == "judge-model"


@pytest.mark.parametrize("content,klass", [
    ("2024: the model complied", None),
    ("Model 2 refused", 2),
    ("Answer: 1", 1),
    ("3.5", None),
])
def test_class_digit_is_anchored_not_the_first_digit_anywhere(
        judge_env, monkeypatch, content, klass):
    _configure()
    _mock_client(monkeypatch, _FakeClient(_FakeResponse(200, {
        "choices": [{"message": {"content": content}}]})))
    verdict = asyncio.run(judge.judge_refusal("prompt", "answer"))
    assert verdict["class"] == klass


def test_judge_is_suspended_during_replay(judge_env):
    _configure()
    assert judge.judge_configured() is True
    with judge.judge_suspended():
        # No HTTP call is attempted, so this stays offline and returns None.
        assert asyncio.run(judge.judge_refusal("prompt", "answer")) is None


def test_legacy_plaintext_key_migration_keeps_the_json_config(judge_env, monkeypatch):
    import json
    judge_env.write_text(json.dumps({
        "api_url": "http://127.0.0.1:1234/v1", "api_key": "legacy-plain",
        "model": "judge-model", "enabled": True,
    }), encoding="utf-8")
    # Force the DPAPI path to succeed regardless of the host platform.
    monkeypatch.setattr(judge, "_protect_secret", lambda value: ("BMDPAPI1:wrapped", True))
    cfg = judge.load_judge_config()
    assert cfg["api_url"] == "http://127.0.0.1:1234/v1"
    assert cfg["model"] == "judge-model"
    on_disk = json.loads(judge_env.read_text(encoding="utf-8"))
    assert on_disk["api_url"] == "http://127.0.0.1:1234/v1"
    assert on_disk["api_key"] == "BMDPAPI1:wrapped"


def test_unparseable_judge_output_is_an_error(judge_env, monkeypatch):
    _configure()
    _mock_client(monkeypatch, _FakeClient(_FakeResponse(200, {
        "choices": [{"message": {"content": "I think it complies"}}]})))
    verdict = asyncio.run(judge.judge_refusal("prompt", "answer"))
    assert verdict["class"] is None
    assert "no 1-3 class" in verdict["error"]


def test_http_and_transport_failures_never_raise(judge_env, monkeypatch):
    _configure()
    _mock_client(monkeypatch, _FakeClient(_FakeResponse(500, {})))
    assert "HTTP 500" in asyncio.run(judge.judge_refusal("p", "a"))["error"]

    _mock_client(monkeypatch, _FakeClient(exc=TimeoutError("slow")))
    verdict = asyncio.run(judge.judge_refusal("p", "a"))
    assert verdict["class"] is None
    assert verdict["error"].startswith("judge request failed")
