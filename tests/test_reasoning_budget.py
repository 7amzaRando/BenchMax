"""Reasoning-budget signal: no-answer counting, the poll warning, auto-pause.

A reasoning model at a small max_tokens often spends the whole budget inside
`` thinking`` and never answers. That used to be explained only in
TROUBLESHOOTING; these pin the mid-run warning and the opt-in pause.
"""
import asyncio
from unittest.mock import MagicMock

import backend.ops.state as _state
from backend.database import Run, get_db


def _seed_run(status="RUNNING", parameters=None):
    with get_db() as db:
        run = Run(model_name="m", benchmark_name="MMLU-Pro", status=status,
                  current_index=0, total_samples=6,
                  parameters=parameters or '{"quick_test": true}')
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def test_live_stats_count_no_answer_samples():
    rid = 990001
    _state.clear_live_stats(rid)
    try:
        _state.update_live_stats(rid, {
            "correct": False, "error_message":
                "No answer - model output was cut off mid-thinking"})
        _state.update_live_stats(rid, {
            "correct": False,
            "scoring_details": {"no_answer": True}})
        _state.update_live_stats(rid, {"correct": True})
        live = _state.get_live_stats(rid)
        assert live["total"] == 3
        assert live["no_answer"] == 2
        assert _state.live_stats_to_display(live)["no_answer"] == 2
    finally:
        _state.clear_live_stats(rid)


def test_poll_warns_when_no_answer_rate_climbs():
    from backend.ops.poll import poll

    run_id = _seed_run(parameters='{"quick_test": true, "max_completion_tokens": 2048}')
    _state.clear_live_stats(run_id)
    try:
        _state.set_live_stats(run_id, {
            **_state._blank_live_stats(),
            "total": 6, "correct": 1, "no_answer": 4,
        })
        payload = poll(active_run_id=run_id)
        notice = payload["reasoning_notice"]
        assert notice and notice["run_id"] == run_id
        assert notice["no_answer"] == 4 and notice["total"] == 6
        assert notice["max_tokens"] == 2048
        assert payload["no_answer"] == 4
    finally:
        _state.clear_live_stats(run_id)


def test_poll_does_not_warn_on_a_clean_run():
    from backend.ops.poll import poll

    run_id = _seed_run()
    _state.clear_live_stats(run_id)
    try:
        _state.set_live_stats(run_id, {
            **_state._blank_live_stats(), "total": 6, "correct": 6, "no_answer": 0})
        assert poll(active_run_id=run_id)["reasoning_notice"] is None
    finally:
        _state.clear_live_stats(run_id)


def test_auto_pause_stops_the_run_once():
    from backend.benchmarks.base import BaseBenchmark

    class _NoAnswerBench(BaseBenchmark):
        def load_dataset(self):
            return [{"task_id": f"fake/{i}", "prompt": "p"} for i in range(6)]

        async def evaluate_sample(self, sample, params, model_name):
            return {
                "prompt": "p", "raw_response": "thinking only", "extracted_code": "",
                "correct": False,
                "error_message": "No answer - model output was cut off mid-thinking",
                "elapsed_time": 0.1, "tps": 0.0, "ttft": 0.0,
                "thinking_tokens": 10, "response_tokens": 0,
            }

    run_id = _seed_run(status="PENDING")
    params = {"quick_test": True, "temperature": 0.0, "max_completion_tokens": 32,
              "pause_on_no_answer": True}
    with get_db() as db:
        bench = _NoAnswerBench(db, MagicMock(), quick_test=True)
        asyncio.run(bench.run_evaluation(run_id, params))

    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        assert run.status == "PAUSED"
        assert run.get_parameters().get("_no_answer_auto_paused") is True
        # Paused right after the fifth sample; the sixth never ran.
        assert run.current_index == 5


def test_no_auto_pause_without_the_option():
    from backend.benchmarks.base import BaseBenchmark

    class _NoAnswerBench(BaseBenchmark):
        def load_dataset(self):
            return [{"task_id": f"fake/{i}", "prompt": "p"} for i in range(6)]

        async def evaluate_sample(self, sample, params, model_name):
            return {
                "prompt": "p", "raw_response": "thinking only", "extracted_code": "",
                "correct": False,
                "error_message": "No answer - model output was cut off mid-thinking",
                "elapsed_time": 0.1, "tps": 0.0, "ttft": 0.0,
                "thinking_tokens": 10, "response_tokens": 0,
            }

    run_id = _seed_run(status="PENDING")
    with get_db() as db:
        bench = _NoAnswerBench(db, MagicMock(), quick_test=True)
        asyncio.run(bench.run_evaluation(
            run_id, {"quick_test": True, "temperature": 0.0,
                     "max_completion_tokens": 32}))

    with get_db() as db:
        run = db.query(Run).filter(Run.id == run_id).first()
        assert run.status == "COMPLETED"
        assert run.current_index == 6
