"""Progress + stage webhook subscriptions and delivery (no real network)."""
from urllib.parse import parse_qs, urlsplit

import pytest

import backend.ops.webhooks as wh

_REAL_DELIVER = wh._deliver


class _FakeTime:
    """Deterministic monotonic clock (monkeypatched onto the webhook module)."""

    def __init__(self, start=1000.0):
        self.t = start

    def monotonic(self):
        return self.t

    def time(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


class _InlineThread:
    """Run the delivery target synchronously so assertions are deterministic."""

    def __init__(self, target, args=(), daemon=None):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture
def deliveries(tmp_path, monkeypatch):
    """Isolated webhook store + captured (url, payload) deliveries."""
    hook_file = tmp_path / ".webhooks.json"
    wh._reset_for_tests(hook_file)
    seen = []

    def fake_deliver(url, payload):
        seen.append((url, dict(payload)))

    monkeypatch.setattr(wh, "_deliver", fake_deliver)
    monkeypatch.setattr(wh.threading, "Thread", _InlineThread)
    yield seen, hook_file
    wh._reset_for_tests(None)


@pytest.fixture
def clock(monkeypatch):
    fake = _FakeTime()
    monkeypatch.setattr(wh, "time", fake)
    return fake


URL = "https://agent.example.com/hook"


def test_webhook_events_constant():
    assert wh.WEBHOOK_EVENTS == frozenset({
        "run.completed", "run.progress", "run.started", "run.paused",
        "run.resumed", "run.halted", "run.cancelled", "run.queued",
    })


def _last(seen):
    return seen[-1][1]


def test_progress_status_fires_matching_stage_once(deliveries):
    """Lifecycle statuses flowing through _fire_progress also emit their
    advertised stage event; "halted" is excluded because halt_run fires it
    explicitly (the terminal progress fire would otherwise double-deliver)."""
    seen, _ = deliveries
    wh.register_webhook(URL, events=[
        "run.started", "run.paused", "run.resumed", "run.queued", "run.halted"])
    from backend.ops.lifecycle_common import _fire_progress
    for status in ("running", "paused", "resumed", "queued", "halted"):
        _fire_progress(7, status, model_name="m", benchmark_name="b")
    assert [p["event"] for _url, p in seen] == [
        "run.started", "run.paused", "run.resumed", "run.queued"]


# ── subscription compatibility ────────────────────────────────────────

def test_legacy_hook_gets_completion_only(deliveries):
    seen, _ = deliveries
    hook = wh.register_webhook(URL)
    assert "events" not in hook or hook["events"] == ["run.completed"]
    assert wh.list_webhooks()[0]["events"] == ["run.completed"]

    wh.fire_run_webhook(1, "COMPLETED", "m", "b", 5, 5)
    assert len(seen) == 1 and _last(seen)["event"] == "run.completed"

    seen.clear()
    wh.fire_run_progress(1, "RUNNING", "m", "b", 1, 5)
    wh.fire_run_stage(1, "started", "m", "b")
    assert seen == []


def test_events_defaults_and_helpers(deliveries):
    assert wh.get_hook_events({}) == ["run.completed"]
    assert wh.get_hook_events({"events": []}) == ["run.completed"]
    assert wh.get_hook_events({"events": ["run.progress", "run.progress"]}) == ["run.progress"]
    assert wh.get_hook_events({"events": ["run.progress", "bogus"]}) == ["run.progress"]

    hook = wh.register_webhook(URL, "run.progress, run.completed")
    assert hook["events"] == ["run.progress", "run.completed"]
    assert wh.set_webhook_events(hook["id"], ["run.progress"]) is True
    assert wh.list_webhooks()[0]["events"] == ["run.progress"]
    assert wh.set_webhook_events("unknown", ["run.progress"]) is False
    assert wh.get_hook_events({"events": ["bogus"]}) == ["run.completed"]


def test_progress_only_hook(deliveries):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.progress"])

    wh.fire_run_progress(2, "RUNNING", "m", "b", 2, 4)
    assert len(seen) == 1 and _last(seen)["event"] == "run.progress"

    seen.clear()
    wh.fire_run_webhook(2, "COMPLETED", "m", "b", 4, 4)
    wh.fire_run_stage(2, "halted", "m", "b")
    assert seen == []


def test_hook_with_both_events(deliveries):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.completed", "run.progress"])

    wh.fire_run_progress(3, "RUNNING", samples_done=1, total_samples=2)
    wh.fire_run_stage(3, "started")
    wh.fire_run_webhook(3, "COMPLETED", samples_done=2, total_samples=2)
    assert [p["event"] for _, p in seen] == ["run.progress", "run.completed"]


def test_stage_events_reach_subscribers(deliveries):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.started", "run.halted"])

    wh.fire_run_stage(4, "started", "m", "b", batch_id="batch-1", note="go")
    wh.fire_run_stage(4, "paused")  # not subscribed
    wh.fire_run_stage(4, "halted", reason="user")
    wh.fire_run_stage(4, "nonsense")  # unknown -> ignored, never raises

    assert [p["event"] for _, p in seen] == ["run.started", "run.halted"]
    assert _last(seen)["detail"] == {"reason": "user"}
    assert seen[0][1]["detail"] == {"batch_id": "batch-1", "note": "go"}


def test_invalid_event_names_rejected(deliveries):
    seen, hook_file = deliveries
    with pytest.raises(ValueError):
        wh.register_webhook(URL, ["run.progress", "run.exploded"])
    with pytest.raises(ValueError):
        wh.register_webhook(URL, "run.progress,bogus")
    with pytest.raises(ValueError):
        wh.set_webhook_events("any", ["bogus"])
    assert wh.list_webhooks() == [] and seen == [] and not hook_file.exists()


# ── payload shape ─────────────────────────────────────────────────────

def test_progress_payload_shape(deliveries):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.progress"])

    wh.fire_run_progress(9, "RUNNING", "model-x", "HumanEval", 1, 4,
                         batch_id="batch-9", detail={"turn": 3, "note": "ok"})
    payload = _last(seen)
    assert payload["event"] == "run.progress"
    assert payload["run_id"] == 9 and payload["status"] == "RUNNING"
    assert payload["model_name"] == "model-x"
    assert payload["benchmark_name"] == "HumanEval"
    assert payload["samples_done"] == 1 and payload["total_samples"] == 4
    assert payload["pct"] == 25.0
    assert payload["batch_id"] == "batch-9"
    assert payload["detail"] == {"turn": 3, "note": "ok"}
    assert payload["ts"].endswith("+00:00")

    seen.clear()
    wh.reset_progress_throttle(9)
    wh.fire_run_progress(9, "RUNNING", total_samples=0)
    payload = _last(seen)
    assert payload["pct"] == 0
    assert "batch_id" not in payload and "detail" not in payload


# ── throttle ──────────────────────────────────────────────────────────

def test_throttle_dedupes_keys_and_interval(deliveries, clock):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.progress"])

    wh.fire_run_progress(11, "RUNNING", samples_done=1, total_samples=5)
    assert len(seen) == 1
    wh.fire_run_progress(11, "RUNNING", samples_done=1, total_samples=5)  # same key
    wh.fire_run_progress(11, "RUNNING", samples_done=2, total_samples=5)  # too soon
    assert len(seen) == 1

    clock.advance(11)
    wh.fire_run_progress(11, "RUNNING", samples_done=2, total_samples=5)
    assert len(seen) == 2

    # Non-RUNNING transitions bypass the 10s interval; identical keys dedupe.
    wh.fire_run_progress(11, "PAUSED", samples_done=2, total_samples=5)
    assert [p["status"] for _, p in seen][-1] == "PAUSED"
    wh.fire_run_progress(11, "PAUSED", samples_done=2, total_samples=5)
    wh.fire_run_stage(11, "resumed")
    assert len(seen) == 3

    # Different run is throttled independently.
    wh.fire_run_progress(12, "RUNNING", samples_done=1, total_samples=5)
    assert len(seen) == 4

    # Explicit reset clears both the key cache and the per-run interval.
    wh.reset_progress_throttle(11)
    wh.fire_run_progress(11, "RUNNING", samples_done=3, total_samples=5)
    assert len(seen) == 5

    wh.reset_progress_throttle()
    wh.fire_run_progress(11, "RUNNING", samples_done=1, total_samples=5)
    assert len(seen) == 6


# ── failure isolation / masking ───────────────────────────────────────

def test_delivery_failure_never_raises(deliveries, monkeypatch):
    seen, _ = deliveries
    wh.register_webhook(URL, ["run.progress", "run.started", "run.completed"])
    monkeypatch.setattr(wh, "_is_public_hostname", lambda host: True)
    monkeypatch.setattr(wh, "_pinned_transport_for", lambda url: (None, True))
    monkeypatch.setattr(wh, "_deliver", _REAL_DELIVER)

    class BoomClient:
        def __init__(self, *a, **k):
            raise RuntimeError("network down")

    monkeypatch.setattr(wh.httpx, "Client", BoomClient)
    assert wh.fire_run_progress(20, "RUNNING", samples_done=1, total_samples=2) is None
    assert wh.fire_run_stage(20, "started") is None
    assert wh.fire_run_webhook(20, "COMPLETED", samples_done=2, total_samples=2) is None
    assert seen == []  # the real _deliver swallowed every delivery error


def test_url_masking_still_applied(deliveries, monkeypatch):
    _, _ = deliveries
    monkeypatch.setattr(wh, "_is_public_hostname", lambda host: True)
    secret_url = URL + "?token=supersecret&x=1"
    hook = wh.register_webhook(secret_url, ["run.progress"])
    assert "supersecret" not in hook["url"]
    assert parse_qs(urlsplit(hook["url"]).query)["token"] == ["****"]
    listed = wh.list_webhooks()[0]
    assert "supersecret" not in listed["url"] and listed["events"] == ["run.progress"]
