"""Regression tests for the 2026-12-27 full-project audit fixes.

Each test pins one confirmed (or previously latent) bug so it cannot
silently return: login-limiter overflow, MAST-SCT indexing, GAIA scorer
empty/inf equivalence, docker result-shape gap, workspace size accounting,
secret temp-file naming, and cold-mirror queue moves.
"""
import base64
import hashlib
import hmac
import json

import pytest


def test_login_limiter_no_overflow_after_many_failures():
    from backend import auth

    auth._login_limiter.clear()
    try:
        # Pre-fix this raised OverflowError at failure 1029 (2**over).
        for _ in range(2000):
            auth.record_login_failure("203.0.113.9")
        remaining = auth.login_lock_remaining("203.0.113.9")
        assert 0 < remaining <= auth._LOCKOUT_MAX_SEC
    finally:
        auth._login_limiter.clear()


def test_mast_sct_short_distribution_scores_zero_not_indexerror():
    from backend.benchmarks.mast_sct import score_single_response

    assert score_single_response([], 0)["in_expert_set"] is False
    assert score_single_response([0.5, 0.5], 2)["in_expert_set"] is False
    assert score_single_response([0.5] * 5, 99)["in_expert_set"] is False


def test_gaia_scorer_empty_and_unparseable_never_match():
    from backend.benchmarks.gaia_scorer import question_scorer

    assert question_scorer("", "") is False
    assert question_scorer("abc", "inf") is False
    assert question_scorer("abc", "519") is False
    assert question_scorer("inf", "inf") is True
    assert question_scorer("$519", "519") is True


def test_trusted_result_rejects_dict_payload(tmp_path):
    from backend.sandbox.docker_executor import (
        _ENVELOPE_VERSION, new_result_nonce, trusted_result)

    nonce = new_result_nonce()
    payload = {"v": _ENVELOPE_VERSION, "func": "humaneval",
               "child_exit": 0, "result": {"result": "passed"}}
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    envelope = {
        "v": _ENVELOPE_VERSION,
        "body": base64.b64encode(body).decode("ascii"),
        "mac": hmac.new(nonce.encode(), body, hashlib.sha256).hexdigest(),
    }
    path = tmp_path / "_docker_result.json"
    path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected shape"):
        trusted_result(str(path), nonce, "humaneval", 0)


def test_workspace_size_helper(tmp_path):
    from backend.sandbox.docker_executor import _workspace_size_bytes

    (tmp_path / "a.bin").write_bytes(b"x" * 100)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.bin").write_bytes(b"y" * 23)
    assert _workspace_size_bytes(str(tmp_path)) == 123


def test_write_secret_text_leaves_no_temp_and_roundtrips(tmp_path):
    from backend.ops.secrets import write_secret_text

    target = tmp_path / "secret.txt"
    write_secret_text(target, "first")
    write_secret_text(target, "second")
    assert target.read_text(encoding="utf-8") == "second"
    leftovers = [p.name for p in tmp_path.iterdir() if p.name != "secret.txt"]
    assert leftovers == []


def test_move_queued_resume_with_cold_mirror():
    from backend.database import Run, get_db
    from backend.ops import queue_store
    from backend.ops import state as _state
    from backend.ops.lifecycle_queue import move_queued_resume

    queue_store.clear_all()
    with _state._resume_queue_lock:
        del _state._resume_queue[:]
    ids = []
    try:
        with get_db() as db:
            for _ in range(2):
                run = Run(model_name="m", benchmark_name="MMLU-Pro",
                          status="PENDING", parameters="{}",
                          current_index=0, total_samples=5)
                db.add(run)
                db.flush()
                ids.append(run.id)
            db.commit()
        for rid in ids:
            queue_store.enqueue({"run_id": rid}, kind="test")
        # Mirror stays cold: the DB queue is authoritative.
        assert move_queued_resume(ids[1], "up")
        order = [e["run_id"] for e in queue_store.peek_all()]
        assert order == [ids[1], ids[0]]
    finally:
        queue_store.clear_all()
        with _state._resume_queue_lock:
            del _state._resume_queue[:]
        with get_db() as db:
            db.query(Run).filter(Run.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
