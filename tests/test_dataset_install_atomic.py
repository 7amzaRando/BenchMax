"""Dataset installer timeout/validation, atomic fetch writes, secret migration.

Covers the storage audit fixes: the fetch-script timeout is generous and
configurable, a fetch script's exit 0 is validated before "installed
successfully", fetch writes are atomic, legacy plaintext secrets are
re-protected on first read, and the Windows ACL grant is passed correctly.
No network: subprocess and the HF/DPAPI boundaries are stubbed.
"""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import _atomic_io  # noqa: E402
from backend.ops import datasets as ds  # noqa: E402
from backend.ops import webhooks as wh  # noqa: E402


# ── atomic writes ────────────────────────────────────────────────────────────

def test_atomic_write_json_replaces_existing(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"old": true}', encoding="utf-8")

    _atomic_io.atomic_write_json(target, [1, 2, 3], indent=2)

    assert json.loads(target.read_text(encoding="utf-8")) == [1, 2, 3]
    assert not list(tmp_path.glob("*.tmp"))  # no scratch file left behind


def test_atomic_write_failure_keeps_original_and_cleans_up(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"old": true}', encoding="utf-8")

    with pytest.raises(TypeError):
        _atomic_io.atomic_write_json(target, {"bad": object()})

    assert json.loads(target.read_text(encoding="utf-8")) == {"old": True}
    assert not list(tmp_path.glob("*.tmp"))


# ── install_dataset: timeout + post-install validation ──────────────────────

@pytest.fixture
def install_env(tmp_path, monkeypatch):
    """Point install_dataset at a temp tree with a fake fetch script."""
    script = tmp_path / "scripts" / "fetch_fake.py"
    script.parent.mkdir()
    script.write_text("print('ok')\n", encoding="utf-8")
    data_file = tmp_path / "data" / "fake_full.json"
    data_file.parent.mkdir()

    monkeypatch.setattr(ds, "ROOT", tmp_path)
    monkeypatch.setattr(ds, "EXE_DIR", None)
    monkeypatch.setattr(ds, "HF_TOKEN_FILE", tmp_path / ".hf_token")
    monkeypatch.setattr(
        ds, "DATASETS",
        {"FakeBench": ("data/fake_full.json", "scripts/fetch_fake.py")},
    )
    monkeypatch.setattr(ds, "_dataset_scan_cache", None)
    return data_file


def _completed(returncode=0, stdout="ok", stderr=""):
    return subprocess.CompletedProcess(
        args=["script"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_install_uses_configurable_timeout(install_env, monkeypatch):
    install_env.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("BENCHMAX_DATASET_FETCH_TIMEOUT", "4321")
    seen = {}

    def fake_run(*args, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        return _completed()

    monkeypatch.setattr(ds.subprocess, "run", fake_run)

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "installed successfully" in msg
    assert seen["timeout"] == 4321


def test_install_timeout_reports_interruption(install_env, monkeypatch):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="script", timeout=kwargs.get("timeout"))

    monkeypatch.setattr(ds.subprocess, "run", fake_run)

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "timed out" in msg
    assert "interrupted" in msg
    assert "partial file" in msg


def test_install_rejects_invalid_json(install_env, monkeypatch):
    install_env.write_text('[{"truncated": ', encoding="utf-8")
    monkeypatch.setattr(ds.subprocess, "run", lambda *a, **k: _completed())

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "invalid" in msg
    assert "installed successfully" not in msg


def test_install_reports_missing_expected_file(install_env, monkeypatch):
    monkeypatch.setattr(ds.subprocess, "run", lambda *a, **k: _completed())

    msg = asyncio.run(ds.install_dataset("FakeBench"))

    assert "not written" in msg
    assert "installed successfully" not in msg


# ── legacy plaintext secrets migrate on read ────────────────────────────────

def _dpapi_available() -> bool:
    return ds._dpapi_protect("probe") is not None


def test_legacy_hf_token_migrated_on_read(tmp_path, monkeypatch):
    f = tmp_path / ".hf_token"
    f.write_text("legacy_token_abc", encoding="utf-8")
    monkeypatch.setattr(ds, "HF_TOKEN_FILE", f)
    monkeypatch.setattr(ds, "_harden_secret_file", lambda *a, **k: None)

    assert ds._load_hf_token() == "legacy_token_abc"

    if _dpapi_available():
        stored = f.read_text(encoding="utf-8")
        assert stored.startswith(ds._DPAPI_PREFIX)
        assert "legacy_token_abc" not in stored


def test_legacy_lb_key_migrated_on_read(tmp_path, monkeypatch):
    from backend.ops import state

    f = tmp_path / ".lb_settings"
    f.write_text("legacy-lb-key", encoding="utf-8")
    monkeypatch.setattr(ds, "LB_SETTINGS_FILE", f)
    monkeypatch.setattr(state, "_LB_SUPABASE_KEY", "")
    monkeypatch.setattr(ds, "_harden_secret_file", lambda *a, **k: None)

    assert ds.load_lb_settings() == "legacy-lb-key"

    if _dpapi_available():
        assert f.read_text(encoding="utf-8").startswith(ds._DPAPI_PREFIX)


def test_legacy_webhook_urls_migrated_on_read(tmp_path, monkeypatch):
    f = tmp_path / ".webhooks.json"
    wh._reset_for_tests(f)
    monkeypatch.setattr(wh, "_harden_secret_file", lambda *a, **k: None)
    try:
        url = "https://agent.example.com/hook?token=abc"
        f.write_text(json.dumps([{"id": "x", "url": url, "created_at": 1}]),
                     encoding="utf-8")

        assert wh._load()[0]["url"] == url

        if _dpapi_available():
            stored = json.loads(f.read_text(encoding="utf-8"))
            assert stored[0]["url"].startswith(ds._DPAPI_PREFIX)
            assert url not in f.read_text(encoding="utf-8")
    finally:
        wh._reset_for_tests(None)


# ── Windows ACL grant argument ──────────────────────────────────────────────

class _Proc:
    returncode = 0


@pytest.mark.parametrize("module", [ds, wh])
def test_icacls_grant_is_unquoted(module, tmp_path, monkeypatch):
    if module.os.name != "nt":
        pytest.skip("icacls is Windows-only")
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        return _Proc()

    monkeypatch.setattr(module.subprocess, "run", fake_run)
    secret = tmp_path / "secret"
    secret.write_text("x", encoding="utf-8")

    module._harden_secret_file(secret, protected=True)

    grant = seen["args"][seen["args"].index("/grant:r") + 1]
    assert not grant.startswith('"')
    assert grant.endswith(":(R,W)")
