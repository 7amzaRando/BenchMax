"""Expanded run/sample observability: schema, helpers, and result metadata."""

from __future__ import annotations

import json

from backend.benchmarks.base import BaseBenchmark
from backend.database import Result, Run
from backend.observability import (answer_shape, classify_error,
                                       dataset_meta, itl_stats, model_meta,
                                       net_delta, sanitize_messages)
from backend.ops.reads import _meta_itl_p95, _meta_kb


class _Bench(BaseBenchmark):
    def load_dataset(self):
        return []

    async def evaluate_sample(self, sample, params, model_name):
        return {}


class _Client:
    _repetition_detected = False
    _rep_trigger = {}


def test_schema_has_observability_columns():
    run_cols = {c.name for c in Run.__table__.columns}
    result_cols = {c.name for c in Result.__table__.columns}
    assert {"detection_off", "queued_at", "started_at", "ended_at",
            "termination_reason", "failed_at_index", "error_class",
            "run_meta_json"} <= run_cols
    assert {"finish_reason", "error_category", "attempt_index",
            "retried_task_ids", "sample_meta_json"} <= result_cols


def test_model_meta_captures_quantization_and_both_contexts():
    client = _Client()
    client._loaded_instance_id = "inst-1"
    meta = {
        "m": {
            "quantization": "Q5_K_M",
            "max_context_length": 262144,
            "loaded_context_length": 65536,
            "loaded_instances": [{"id": "inst-1", "config": {"context_length": 65536}}],
        }
    }
    out = model_meta(client, "m", metadata=meta)
    assert out["model_instance_id"] == "inst-1"
    assert out["model_quantization"] == "Q5_K_M"
    assert out["context_length_actual"] == 262144
    assert out["context_length_loaded"] == 65536
    assert model_meta(client, "m")["model_quantization"] is None


def test_run_and_result_meta_round_trip():
    run = Run(model_name="m", benchmark_name="b", parameters="{}")
    run.set_meta({"app_version": "3.0.0"})
    assert run.get_meta()["app_version"] == "3.0.0"
    row = Result(run_id=1, task_id="t")
    row.set_meta({"itl": {"itl_p50_ms": 12}})
    assert row.get_meta()["itl"]["itl_p50_ms"] == 12


def test_json_safe_replaces_non_finite_floats():
    from backend.observability import json_safe
    assert json_safe({"a": float("nan"), "b": [float("inf"), 1.5],
                      "c": "x", "d": {"e": float("-inf")}}) == {
        "a": None, "b": [None, 1.5], "c": "x", "d": {"e": None}}


def test_result_stamps_no_answer_centrally():
    # Every benchmark gets the same no-answer annotation, regardless of its
    # own error wording (the reasoning-budget notice depends on it).
    bench = _Bench.__new__(_Bench)
    bench.client = _Client()
    out = BaseBenchmark._result(
        bench, "p",
        {"raw_response": "thinking only", "answer_content": "",
         "thinking_content": "why", "thinking_tokens": 5, "response_tokens": 0})
    assert out["scoring_details"]["no_answer"] is True
    ok = BaseBenchmark._result(
        bench, "p",
        {"raw_response": "the answer", "answer_content": "the answer"})
    assert not (ok.get("scoring_details") or {}).get("no_answer")


def test_result_to_record_never_writes_nan_json():
    rec = BaseBenchmark._result_to_record(
        1, {"task_id": "t"}, 0,
        {"scoring_details": {"x": float("nan"), "y": 1.0}}, {})
    assert "NaN" not in rec.scoring_details
    stored = json.loads(rec.scoring_details)
    assert stored["x"] is None and stored["y"] == 1.0


def test_error_classification():
    assert classify_error("Repetition detected — model output is looping") == "repetition"
    assert classify_error("LM Studio stream ConnectError after 3 attempts") == "transport"
    assert classify_error("Grid mismatch (4/6 cells)") == "wrong_answer"
    assert classify_error("No JSON object found in response") == "extraction"
    assert classify_error("assertion failed in check()") == "execution"
    assert classify_error(None) is None


def test_answer_shape_and_itl():
    shape = answer_shape("```json\n{\"answer\": 1}\n```", "```json\n{\"answer\": 1}\n```")
    assert shape["fenced"] and shape["fence_languages"] == ["json"]
    assert not answer_shape("")["answer_chars"]
    stats = itl_stats([0.01, 0.02, 0.03, 0.10])
    assert stats["itl_p50_ms"] is not None and stats["itl_max_ms"] == 100.0
    assert itl_stats([])["itl_p95_ms"] is None


def test_dataset_hash_and_network_delta(tmp_path):
    p = tmp_path / "data.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    meta = dataset_meta(p, 7)
    assert len(meta["dataset_sha256"]) == 64 and meta["dataset_samples"] == 7
    assert net_delta({"bytes_sent": 10, "bytes_recv": 20},
                     {"bytes_sent": 30, "bytes_recv": 25}) == {
        "bytes_sent": 20, "bytes_recv": 5}


def test_malformed_metadata_never_breaks_reads():
    run = Run(run_meta_json="[1,2,3]")
    assert run.get_meta() == {}
    row = Result(run_id=1, task_id="t", sample_meta_json='"oops"')
    assert row.get_meta() == {}
    assert _meta_itl_p95({"itl": None}) is None
    assert _meta_itl_p95({"itl": {"itl_p95_ms": "bad"}}) is None
    assert _meta_kb({"bytes_received": "500"}) == 0.5  # numeric strings tolerated
    assert _meta_kb({"bytes_received": 2048}) == 2.0


def test_run_details_reads_sample_meta_for_visible_page_only():
    """The run-details query no longer eager-loads sample_meta_json; the two
    derived table columns must still be filled for the rows actually shown."""
    import json as _json
    from backend.database import Result, Run, get_db
    from backend.ops.reads import load_run_details

    with get_db() as db:
        run = Run(model_name="m", benchmark_name="MMLU-Pro", status="COMPLETED",
                  current_index=3, total_samples=3, parameters="{}")
        db.add(run)
        db.commit()
        db.refresh(run)
        rid = run.id
        for i in range(3):
            db.add(Result(
                run_id=rid, task_id=f"t/{i}", prompt="p", correct=True,
                scoring_details="{}",
                sample_meta_json=_json.dumps({
                    "itl": {"itl_p95_ms": 10.0 + i},
                    "bytes_received": 1024 * (i + 1),
                }),
            ))
        db.commit()

    _, samples, *_ = load_run_details(str(rid), offset=1, limit=1)
    assert samples.iloc[0]["Task"] == "t/1"
    assert samples.iloc[0]["ITL p95 (ms)"] == 11.0
    assert samples.iloc[0]["Transport KB"] == 2.0


def test_request_messages_are_sanitized_before_persistence():
    messages = [
        {"role": "user", "content": [
            {"type": "text", "text": "look"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 5000}},
        ]},
        {"role": "user", "content": "inline data:image/png;base64," + "B" * 4000},
    ]
    clean, truncated = sanitize_messages(messages)
    blob = json.dumps(clean)
    assert "AAAA" not in blob and "BBBB" not in blob
    assert "<base64 image omitted" in blob
    assert not truncated
    small, truncated = sanitize_messages(messages, max_chars=50)
    assert truncated and len(small) < len(messages)


def test_result_carries_full_sample_metadata():
    bench = _Bench(db=None, client=_Client())
    gen = {
        "raw_response": "<think>why</think>\n```json\n{\"answer\": 1}\n```",
        "answer_content": "```json\n{\"answer\": 1}\n```",
        "elapsed_time": 1.0, "tps": 20.0, "ttft": 0.1,
        "thinking_tokens": 3, "response_tokens": 10, "prompt_tokens": 50,
        "stop_reason": "stop", "stop_reason_raw": "stop",
        "usage_raw": {"completion_tokens": 13, "prompt_tokens": 50},
        "response_id": "chatcmpl-1", "response_model": "m", "response_created": 123,
        "itl_samples": [0.01, 0.02], "http_requests": 1, "stream_reconnects": 0,
        "sse_lines": 22, "bytes_received": 900, "raw_sse_sha256": "abc",
        "tool_calls": [{"function": {"name": "calc", "arguments": {"x": 1}}}],
        "request_messages": [
            {"role": "user", "content": "solve"},
            {"role": "user", "content": "data:image/png;base64," + "A" * 5000},
        ],
    }
    result = bench._result("prompt", gen, correct=True)
    meta = result["_sample_meta"]
    assert meta["usage"]["completion_tokens"] == 13
    assert meta["response_id"] == "chatcmpl-1"
    assert meta["itl"]["itl_max_ms"] == 20.0
    assert meta["raw_sse_sha256"] == "abc"
    assert meta["tool_calls"][0]["name"] == "calc"
    assert meta["answer_shape"]["fenced"]
    assert meta["request_messages"][0]["role"] == "user"
    assert "AAAA" not in json.dumps(meta["request_messages"])

    row = bench._result_to_record(1, {"task_id": "t/0"}, 0, result,
                                  {"temperature": 0.0, "retry_count": 2,
                                   "retry_task_ids": ["t/0"]})
    assert row.finish_reason == "stop"
    assert row.attempt_index == 2
    assert row.retried_task_ids == json.dumps(["t/0"])
    stored = json.loads(row.sample_meta_json)
    assert stored["sample_config"]["temperature"] == 0.0
    assert stored["response_id"] == "chatcmpl-1"
