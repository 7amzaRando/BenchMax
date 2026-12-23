"""Tests for backend/benchmarks/multi_turn_base.py — pure helpers + scripted loop.

No LLM calls: a scripted FakeMultiTurn subclass drives evaluate_sample with
_get_model_context_limit mocked. No network, no Docker.
"""
import asyncio
from unittest.mock import MagicMock, AsyncMock


class FakeMultiTurn:
    """Factory for scripted MultiTurnBenchmark subclasses."""
    @staticmethod
    def make(script, score_result=None, tools_impl=None):
        from backend.benchmarks.multi_turn_base import MultiTurnBenchmark

        class _Fake(MultiTurnBenchmark):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                self.calls = list(script)

            def load_dataset(self):
                return [{"task_id": "mt/0",
                         "turns": [{"role": "user", "content": "do the thing"}],
                         "ground_truth": "42"}]

            async def evaluate_turn(self, turn_idx, conversation, sample, params, model_name):
                if not self.calls:
                    return {"response": "", "tool_calls": None, "done": True}
                return self.calls.pop(0)

            def score(self, sample, conversation, final_response):
                return score_result or {"correct": True, "score": 1.0, "details": {}}

            if tools_impl is not None:
                async def execute_tools(self, tool_calls, sample):
                    return await tools_impl(tool_calls, sample)

        return _Fake


def _gen(t=2, r=3, p=5):
    return {"thinking_tokens": t, "response_tokens": r, "prompt_tokens": p,
            "elapsed_time": 0.5, "tps": 10.0, "ttft": 0.1}


class TestLiveTurnHelpers:
    def test_set_get_clear(self):
        from backend.benchmarks.multi_turn_base import (
            get_live_turn_state, _set_live_turn, _clear_live_turn)
        _clear_live_turn()
        assert get_live_turn_state() == {}
        _set_live_turn(7, 2, 5, 1.5)
        state = get_live_turn_state()
        assert state["run_id"] == 7 and state["turn"] == 2 and state["max_turns"] == 5
        _clear_live_turn()
        assert get_live_turn_state() == {}

    def test_snapshot_is_copy(self):
        from backend.benchmarks.multi_turn_base import (
            get_live_turn_state, _set_live_turn, _clear_live_turn)
        _set_live_turn(1, 1, 3, 0.1)
        get_live_turn_state()["turn"] = 999
        assert get_live_turn_state()["turn"] == 1
        _clear_live_turn()


class TestExecuteToolsDefault:
    def test_unknown_tool_error(self):
        bench = FakeMultiTurn.make([])(MagicMock(), MagicMock())
        out = asyncio.run(bench.execute_tools([{"name": "nope"}], {}))
        assert out[0]["role"] == "tool"
        assert "nope" in out[0]["content"]


class TestTruncate:
    def _bench(self):
        return FakeMultiTurn.make([])(MagicMock(), MagicMock())

    def test_under_budget_untouched(self):
        b = self._bench()
        conv = [{"role": "user", "content": "hi"}]
        assert b._truncate_conversation(conv, 1000) == [{"role": "user", "content": "hi"}]

    def test_preserves_system_drops_oldest(self):
        b = self._bench()
        big = "x" * 4000  # ~1000 tokens each
        conv = [{"role": "system", "content": "sys"},
                {"role": "user", "content": big},
                {"role": "assistant", "content": big},
                {"role": "user", "content": big},
                {"role": "assistant", "content": "fresh"}]
        out = b._truncate_conversation(conv, 1500)
        assert out[0]["role"] == "system"
        assert out[-1]["content"] == "fresh"
        assert sum(len(m["content"]) for m in out) // 4 <= 1500

    def test_keeps_task_question_gaia_style(self):
        """Single user message + assistant/tool pairs: the question survives."""
        b = self._bench()
        big = "x" * 4000  # ~1000 tokens
        conv = [{"role": "user", "content": "the task question"}]
        for _ in range(5):
            conv.append({"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]})
            conv.append({"role": "tool", "content": big})
        conv.append({"role": "assistant", "content": "final answer"})
        out = b._truncate_conversation(conv, 1200)
        assert out[0] == {"role": "user", "content": "the task question"}
        assert out[-1]["content"] == "final answer"
        assert sum(len(m.get("content") or "") for m in out) // 4 <= 1200
        # no orphan tool result directly after the pinned question
        assert len(out) == 1 or out[1]["role"] != "tool"

    def test_trims_pinned_task_when_it_alone_exceeds_budget(self):
        b = self._bench()
        conv = [{"role": "user", "content": "q " + "x" * 8000}]
        out = b._truncate_conversation(conv, 100)
        assert out[0]["role"] == "user"
        assert sum(len(m.get("content") or "") for m in out) // 4 <= 100
        assert "truncated to fit context" in out[0]["content"]

    def test_ensure_user_first_strips_greeting(self):
        from backend.benchmarks.multi_turn_base import MultiTurnBenchmark
        conv = [{"role": "assistant", "content": "hello!"},
                {"role": "user", "content": "q"}]
        out = MultiTurnBenchmark._ensure_user_first(conv)
        assert out[0]["role"] == "user"

    def test_ensure_user_first_keeps_system(self):
        from backend.benchmarks.multi_turn_base import MultiTurnBenchmark
        conv = [{"role": "system", "content": "s"},
                {"role": "assistant", "content": "hi"},
                {"role": "user", "content": "q"}]
        out = MultiTurnBenchmark._ensure_user_first(conv)
        assert out[0]["role"] == "system" and out[1]["role"] == "user"

    def test_ensure_user_first_empty(self):
        from backend.benchmarks.multi_turn_base import MultiTurnBenchmark
        assert MultiTurnBenchmark._ensure_user_first([]) == []


class TestContextLimit:
    def test_fallback_on_error(self):
        from backend.benchmarks.multi_turn_base import _DEFAULT_MAX_CONTEXT_TOKENS
        bench = FakeMultiTurn.make([])(MagicMock(), MagicMock())
        bench.client = MagicMock()
        bench.client.base_url = "http://127.0.0.1:1234/v1"
        fake_http = MagicMock()
        fake_http.get = AsyncMock(side_effect=RuntimeError("offline"))
        bench.client._get_client = MagicMock(return_value=fake_http)
        assert asyncio.run(bench._get_model_context_limit("m")) == _DEFAULT_MAX_CONTEXT_TOKENS

    def test_loaded_context_preferred(self):
        bench = FakeMultiTurn.make([])(MagicMock(), MagicMock())
        bench.client = MagicMock()
        bench.client.base_url = "http://127.0.0.1:1234/v1"
        resp = MagicMock()
        resp.status_code = 200
        resp.json = MagicMock(return_value={
            "data": [{"key": "m", "max_context_length": 99999,
                      "loaded_instances": [{"config": {"context_length": 12345}}]}]})
        fake_http = MagicMock()
        fake_http.get = AsyncMock(return_value=resp)
        bench.client._get_client = MagicMock(return_value=fake_http)
        assert asyncio.run(bench._get_model_context_limit("m")) == 12345


class TestEvaluateSampleLoop:
    def _run(self, bench, sample_extra=None):
        bench._get_model_context_limit = AsyncMock(return_value=32768)
        sample = {"task_id": "mt/0",
                  "turns": [{"role": "user", "content": "do the thing"}],
                  "ground_truth": "42", "max_turns": 5}
        if sample_extra:
            sample.update(sample_extra)
        return asyncio.run(bench.evaluate_sample(sample, {}, "m"))

    def test_done_first_turn_scores(self):
        bench = FakeMultiTurn.make(
            [{"response": "42", "tool_calls": None, "done": True, "gen": _gen()}]
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is True
        assert out["tps"] == 10.0
        assert out["response_tokens"] == 3
        details = out.get("scoring_details") or {}
        import json
        sd = details if isinstance(details, dict) else json.loads(details)
        assert sd["turns_used"] == 1

    def test_tools_execute_before_done(self):
        async def _tools(calls, sample):
            return [{"role": "tool", "content": "calc=42"}]

        bench = FakeMultiTurn.make(
            [{"response": "calling", "tool_calls": [{"name": "calc"}],
              "done": True, "gen": _gen()}],
            score_result={"correct": True, "score": 1.0, "details": {}},
            tools_impl=_tools,
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is True
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        roles = [t["role"] for t in sd["turns"]]
        assert "tool" in roles

    def test_empty_response_stops(self):
        bench = FakeMultiTurn.make(
            [{"response": "   ", "tool_calls": None, "done": False}]
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is True  # scripted score passes; loop stopped, not hung

    def test_empty_response_after_thinking_reports_no_answer(self):
        gen = {"thinking_tokens": 7000, "response_tokens": 8192, "prompt_tokens": 900,
               "elapsed_time": 42.0, "tps": 22.0, "ttft": 0.8,
               "answer_content": "", "raw_response": "<think>\nlong plan",
               "thinking_content": "long plan", "stop_reason": "length"}
        bench = FakeMultiTurn.make(
            [{"response": "", "tool_calls": None, "done": False, "gen": gen}],
            score_result={"correct": False, "score": 0.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is False
        assert "mid-thinking" in (out["error_message"] or "")
        assert "length" in (out["error_message"] or "")
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        assert sd["stop_reason"] == "length"
        empties = [t for t in sd["turns"] if t.get("content") == "[empty response]"]
        assert empties and empties[0]["stop_reason"] == "length"

    def test_empty_response_plain_reports_error(self):
        gen = {"thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 10,
               "elapsed_time": 1.0, "tps": 0.0, "ttft": 0.5,
               "answer_content": "", "raw_response": "", "thinking_content": "",
               "stop_reason": "stop"}
        bench = FakeMultiTurn.make(
            [{"response": "", "tool_calls": None, "done": False, "gen": gen}],
            score_result={"correct": False, "score": 0.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is False
        assert "empty response" in (out["error_message"] or "").lower()

    def test_turn_error_fails_sample(self):
        class _Boom(FakeMultiTurn.make([])):
            async def evaluate_turn(self, *a, **k):
                raise RuntimeError("turn boom")

        out = self._run(_Boom(MagicMock(), MagicMock()))
        assert out["correct"] is False
        assert "turn boom" in (out["error_message"] or "")

    def test_score_error_fails_sample(self):
        bench = FakeMultiTurn.make(
            [{"response": "x", "tool_calls": None, "done": True, "gen": _gen()}],
            score_result=None,
        )(MagicMock(), MagicMock())

        def _bad_score(sample, conv, final):
            raise RuntimeError("score boom")

        bench.score = _bad_score
        out = self._run(bench)
        assert out["correct"] is False
        assert "score boom" in (out["error_message"] or "").lower()

    def test_wall_clock_cap_removed(self):
        """GAIA/local multi-turn benchmarks deliberately have no wall-clock cap:
        slow models on low-end hardware are still evaluated, just slower.
        max_turns bounds runaway loops instead (verified by the tests above)."""
        bench = FakeMultiTurn.make(
            [{"response": "FINAL ANSWER: 42", "tool_calls": None, "done": True,
              "gen": _gen()}],
            score_result={"correct": True, "score": 1.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"max_turns": 3})
        assert out["correct"] is True

    def test_closing_turn_after_empty_reasoning_stop(self):
        """Empty-reasoning turn triggers ONE closing turn with the nudge text
        and no tools; the closing answer gets scored."""
        script = [
            {"response": "", "tool_calls": None, "done": False,
             "gen": {**_gen(), "answer_content": "", "raw_response": "<think>\ndeep thought"}},
            {"response": "FINAL ANSWER: 4", "tool_calls": None, "done": True,
             "gen": _gen()},
        ]
        bench = FakeMultiTurn.make(
            script, score_result={"correct": True, "score": 1.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"final_answer_nudge": True, "max_turns": 5})
        assert out["correct"] is True
        assert "4" in (out["raw_response"] or "") or out["correct"]
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        closing = [t for t in sd["turns"] if t.get("closing")]
        assert closing and closing[0]["closing_reason"] == "empty_turn"

    def test_closing_turn_after_turn_cap(self):
        """Loop exhausting max_turns triggers the turn_cap closing turn."""
        script = [
            {"response": "still working", "tool_calls": None, "done": False,
             "gen": _gen()},
            {"response": "FINAL ANSWER: 9", "tool_calls": None, "done": True,
             "gen": _gen()},
        ]
        bench = FakeMultiTurn.make(
            script, score_result={"correct": True, "score": 1.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"final_answer_nudge": True, "max_turns": 1})
        assert out["correct"] is True
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        closing = [t for t in sd["turns"] if t.get("closing")]
        assert closing and closing[0]["closing_reason"] == "turn_cap"

    def test_no_closing_turn_when_done(self):
        script = [
            {"response": "FINAL ANSWER: 4", "tool_calls": None, "done": True,
             "gen": _gen()},
        ]
        bench = FakeMultiTurn.make(
            script, score_result={"correct": True, "score": 1.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"final_answer_nudge": True, "max_turns": 5})
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        closing = [t for t in sd["turns"] if t.get("closing")]
        assert not closing

    def test_no_closing_turn_when_flag_absent(self):
        script = [
            {"response": "loop me forever", "tool_calls": None, "done": False,
             "gen": _gen()},
        ]
        bench = FakeMultiTurn.make(
            script, score_result={"correct": False, "score": 0.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"max_turns": 1})
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        assert not [t for t in sd["turns"] if t.get("closing")]

    def test_native_tool_call_empty_content_continues_loop(self):
        """A turn with empty content but native tool calls is NOT an empty-turn stop;
        the assistant tool_calls get echoed and the tool result enters history."""
        native_calls = [{"id": "call_1", "type": "function",
                         "function": {"name": "calculator",
                                      "arguments": '{"expression": "2+2"}'}}]
        script = [
            {"response": "", "tool_calls": [{"name": "calculator",
                                             "arguments": {"expression": "2+2"},
                                             "native": True, "id": "call_1"}],
             "assistant_tool_calls": native_calls,
             "done": False, "gen": _gen()},
            {"response": "FINAL ANSWER: 4", "tool_calls": None, "done": True,
             "gen": _gen()},
        ]

        async def _tools(calls, sample):
            return [{"role": "tool", "tool_call_id": calls[0].get("id"),
                     "content": "calculator(2+2) = 4"}]

        bench = FakeMultiTurn.make(
            script,
            score_result={"correct": True, "score": 1.0, "details": {}},
            tools_impl=_tools,
        )(MagicMock(), MagicMock())
        out = self._run(bench)
        assert out["correct"] is True
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        roles = [t["role"] for t in sd["turns"]]
        assert "tool" in roles
        assistant_turns = [t for t in sd["turns"] if t.get("role") == "assistant"]
        assert assistant_turns[0]["tool_calls"]

    def test_repetition_stops_conversation(self):
        """A repetition abort mid-conversation ends the sample instead of being
        reset by the next turn (base only sees the final generation's flag)."""
        script = [
            {"response": "working", "tool_calls": None, "done": False, "gen": _gen()},
            {"response": "stuck " * 50, "tool_calls": None, "done": False,
             "gen": {**_gen(), "stop_reason": "repetition"}},
            {"response": "FINAL ANSWER: 42", "tool_calls": None, "done": True,
             "gen": _gen()},
        ]
        bench = FakeMultiTurn.make(
            script, score_result={"correct": False, "score": 0.0, "details": {}},
        )(MagicMock(), MagicMock())
        out = self._run(bench, {"final_answer_nudge": True, "max_turns": 5})
        import json
        sd = out["scoring_details"] if isinstance(out["scoring_details"], dict) \
            else json.loads(out["scoring_details"])
        rep = [t for t in sd["turns"] if t.get("repetition")]
        assert len(rep) == 1 and rep[0]["stop_reason"] == "repetition"
        # The third scripted turn must never run, and the closing nudge is skipped.
        assert bench.calls == [script[2]]
        assert not [t for t in sd["turns"] if t.get("closing")]
