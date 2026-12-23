"""Tests for backend/lm_studio/client.py — repetition detection, parsing, client lifecycle.

All network-free: repetition and parsing are pure in-memory; HTTP paths use
respx-style monkeypatched _get_client fakes. No LM Studio required.
"""
import asyncio
import json as _json
import threading
from unittest.mock import MagicMock

from backend.lm_studio.client import LMStudioClient


def _client_with_buffer(text: str, phase: str = "reasoning") -> LMStudioClient:
    c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    c._rep_buffers[phase] = text
    return c


class TestInit:
    def test_strips_trailing_slash(self):
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1/")
        assert c.base_url == "http://127.0.0.1:1234/v1"

    def test_api_key_header(self):
        c = LMStudioClient(base_url="http://x/v1", api_key="k123")
        assert c._headers["Authorization"] == "Bearer k123"

    def test_no_api_key_no_auth_header(self):
        c = LMStudioClient(base_url="http://x/v1")
        assert "Authorization" not in c._headers


class TestPinnedGenerationClient:
    def test_get_client_uses_dns_pinned_transport(self, monkeypatch):
        """Generation requests must not re-resolve the host after validation."""
        import asyncio
        import httpx
        import backend.ops.providers as prov

        calls = {}

        def fake_pinned(url, **kwargs):
            calls["url"] = url
            calls["kwargs"] = kwargs
            return httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(200)))

        monkeypatch.setattr(prov, "_pinned_async_client", fake_pinned)
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")

        c._get_client()   # sync factory; the request itself is awaited
        assert calls["url"] == "http://127.0.0.1:1234/v1"
        assert calls["kwargs"]["allow_loopback"] is True
        asyncio.run(c.aclose())


class TestRepetition:
    def test_short_buffer_never_flags(self):
        c = _client_with_buffer("abc " * 50)  # 200 chars < 400 minimum
        assert c._check_repetition() is False
        assert c._rep_consecutive["reasoning"] == 0

    def test_verbatim_loop_confirms_after_two(self):
        tail = "x" * 200
        buf = ("y" * 200 + tail) + tail  # tail appears earlier in body
        c = _client_with_buffer(buf + " " * 100)  # ensure len >= 400
        # Rebuild so tail-in-body holds: last 200 chars must appear earlier
        frag = "LOOP-FRAGMENT-" * 14  # 210 chars
        frag = frag[:200]
        c._rep_buffers["reasoning"] = ("prefix " + frag + " middle ") * 4 + frag
        assert c._check_repetition() is False  # 1st event (below threshold)
        assert c._check_repetition() is True   # 2nd consecutive confirms

    def test_cooldown_resets_on_clean_chunk(self):
        frag = ("Q" * 200)
        c = _client_with_buffer(("p " + frag + " m ") * 4 + frag)
        assert c._check_repetition() is False   # 1st (below threshold)
        assert c._check_repetition() is True    # 2nd confirms (required=2)
        # Genuinely varied buffer (unique numbered sentences) breaks the streak.
        # NOTE: must not repeat a 150+ char fragment 3x, or strategy C fires.
        c._rep_buffers["reasoning"] = " ".join(
            f"Sentence {i}: the river bends past willow {i * 7} under cloud {i * 13}."
            for i in range(40))
        assert c._check_repetition() is False
        assert c._rep_consecutive["reasoning"] == 0

    def test_normal_prose_does_not_flag(self):
        prose = ("The quick brown fox jumps over the lazy dog. " * 40)[:1200]
        c = _client_with_buffer(prose)
        assert c._check_repetition() is False

    def test_none_response_guard_documented(self):
        # Empty buffer is the degenerate case and must never flag.
        c = _client_with_buffer("")
        assert c._check_repetition() is False

    def test_strategy_b_adjacent_similarity_reasoning_phase(self):
        # Near-identical adjacent 200-char blocks (2 chars drifted): A can't
        # fire (tail not an exact substring), only B can. Strategy B is now
        # disabled in the reasoning phase (enumeration false positives), so the
        # current code must not flag it; the pre-fix behaviour is preserved
        # behind _rep_adjacent_reasoning for replay.
        block = " ".join(f"token{i}word{i % 7}" for i in range(45))[:200]
        drifted = block[:50] + "ZZ" + block[52:]
        assert drifted != block
        filler = " ".join(f"filler{i}word{i}" for i in range(60))
        buf = filler + " " + block + drifted
        c = _client_with_buffer(buf, phase="reasoning")
        assert c._check_repetition() is False   # 1st (disabled)
        assert c._check_repetition() is False   # 2nd
        assert c._check_repetition() is False   # 3rd
        c2 = _client_with_buffer(buf, phase="reasoning")
        c2._rep_adjacent_reasoning = True
        assert c2._check_repetition() is False   # 1st (below threshold)
        assert c2._check_repetition() is True    # 2nd confirms (reasoning threshold = 2)
        assert c2._rep_trigger["strategy"] == "B"
        assert c2._rep_trigger["phase"] == "reasoning"

    def test_strategy_b_disabled_in_content_phase(self):
        # Same near-identical adjacent blocks must NOT flag in content phase
        # (boilerplate false-positive guard): falls through with no trigger.
        block = " ".join(f"token{i}word{i % 7}" for i in range(45))[:200]
        drifted = block[:50] + "ZZ" + block[52:]
        filler = " ".join(f"filler{i}word{i}" for i in range(60))
        c = _client_with_buffer(filler + " " + block + drifted, phase="content")
        for _ in range(4):
            assert c._check_repetition("content") is False

    def test_content_phase_requires_two_consecutive(self):
        frag = "LOOP-FRAGMENT-" * 14
        frag = frag[:200]
        c = _client_with_buffer(("prefix " + frag + " middle ") * 4 + frag, phase="content")
        assert c._check_repetition("content") is False   # 1st (below threshold)
        assert c._check_repetition("content") is True    # 2nd confirms (required=2)

    def test_strategy_c_fragment_count(self):
        frag = ("alpha bravo charlie delta echo foxtrot golf hotel india juliet "
                "kilo lima mike november oscar papa quebec romeo sierra tango uniform "
                "victor whiskey xray yankee zulu")[:160]
        assert len(frag) == 160
        body = frag + " SEP-ALPHA " + frag + " SEP-BRAVO " + frag
        tail = "X" * 40 + frag          # tail[-150:] == last 150 chars of frag
        c = _client_with_buffer(body + tail, phase="reasoning")
        assert c._check_repetition() is False   # 1st (below threshold)
        assert c._check_repetition() is True    # 2nd confirms (required=2)
        assert c._rep_trigger["strategy"] == "C"

    def test_strategy_d_shingle_frequency(self):
        phrase = "the meticulous auditor examines every single ledger entry before approval"
        # Five occurrences separated by unique filler — tail won't be a substring,
        # no 150-char fragment hits 3x, adjacent blocks are dissimilar.
        parts = [phrase, "zebra quixotic mango turbine",
                 "platypus walnut copper", phrase, "platinum orchard basil",
                 "falcon granite trumpet", phrase, "cobalt lantern velvet",
                 "quarry ember harpoon", phrase, "juniper cascade cinder",
                 "saffron megabit tallow", phrase]
        buf = (" ".join(parts) + " ") * 1 + " closing unique words: " + " ".join(
            f"unique{i}payload{i}" for i in range(60))
        assert len(buf) >= 400
        c = _client_with_buffer(buf, phase="content")  # D is off in reasoning
        c._rep_shingle_enabled = True  # f24 disables D globally; this test pins D itself
        for _ in range(1):
            assert c._check_repetition("content") is False
        assert c._check_repetition("content") is True
        assert c._rep_trigger["strategy"] == "D"

    def test_strategy_p_period_repeat(self):
        def block(tag: str) -> str:
            words = [f"item{i:02d}alpha{i}" for i in range(32)]
            words[27] = f"midpayload{tag}"  # drift inside the repeated tail region
            return " ".join(words)
        buf = block("a") + " " + block("b") + " " + block("c")
        assert len(buf) >= 900
        c = _client_with_buffer(buf, phase="content")  # content phase: B disabled
        c._rep_p_enabled = True  # f24 disables P globally; this test pins P itself
        for _ in range(1):
            assert c._check_repetition("content") is False
        assert c._check_repetition("content") is True
        assert c._rep_trigger["strategy"] == "P"

    def test_shingle_helper_near_miss_never_fires(self):
        words = [f"word{i}" for i in range(200)]
        assert LMStudioClient._shingle_repeat(words) is False

    def test_noise_lines_stripped(self):
        text = ('{\n'
                '  "key": {\n'
                '  real payload content stays here\n'
                '  },\n'
                '  import os\n'
                '  another real payload line\n'
                '}')
        stripped = LMStudioClient._strip_noise_lines(text)
        assert "real payload content stays here" in stripped
        assert "another real payload line" in stripped
        assert "import os" not in stripped
        assert "\"key\"" not in stripped

    def test_content_grace_window_suppresses_check(self):
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_check_chars = 1
        c._rep_defer_enabled = False  # this test pins the detector, not the guard
        c._rep_grace_content = 10000  # grace never elapses during this test
        frag = "LOOP-FRAGMENT-" * 14
        frag = frag[:200]
        loop_text = (("prefix " + frag + " middle ") * 4 + frag)
        for _ in range(3):
            c._ingest_rep_text(loop_text, "content")
        assert c._repetition_detected is False
        # Grace lifted: the buffered verbatim loop now confirms.
        c._rep_grace_content = 0
        for _ in range(4):
            c._ingest_rep_text(frag, "content")
        assert c._repetition_detected is True

    def test_reasoning_and_content_buffers_are_independent(self):
        frag = "LOOP-FRAGMENT-" * 14
        frag = frag[:200]
        loop_text = ("prefix " + frag + " middle ") * 4 + frag
        c = _client_with_buffer(loop_text, phase="content")
        # Content buffer flags on its own; reasoning buffer untouched.
        for _ in range(4):
            c._check_repetition("content")
        assert c._rep_consecutive["content"] >= 4
        assert c._rep_buffers["reasoning"] == ""
        assert c._rep_consecutive["reasoning"] == 0


class TestRepetitionCadence:
    def test_check_cadence_is_character_based(self):
        """The same stream must be checked as often in coarse chunks as in
        fine ones — a chunk-based cadence made detection depend on the server."""
        loop = "The quick brown fox jumps over the lazy dog. " * 40

        def chars_until_abort(size):
            c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
            c._rep_grace_content = 0
            c._rep_defer_enabled = False  # this test pins cadence, not the guard
            fed = 0
            for i in range(0, len(loop), size):
                chunk = loop[i:i + size]
                _got, aborted = c._accumulate_delta_text({"content": chunk}, [], [])
                fed += len(chunk)
                if aborted:
                    return fed
            return None

        fine, coarse = chars_until_abort(1), chars_until_abort(200)
        assert fine is not None and coarse is not None
        # Under the old chunk-based cadence the 200-char-chunk stream was only
        # checked every 3,000 chars and aborted near the end of the text.
        assert coarse - fine <= 600, (fine, coarse)


class TestReasoningBDisabled:
    def _load_b_row(self):
        """Committed fixture replacing the gitignored DB row 37361 dependency.

        Step-by-step enumeration text whose adjacent 200-char blocks are
        >=95% similar (Strategy B) but whose state advances, so A/C/D/P stay
        silent. Small and offline: works in a fresh checkout.
        """
        import json
        from pathlib import Path
        fixture = Path(__file__).parent / "fixtures" / "reasoning_b_enumeration.json"
        data = json.loads(fixture.read_text(encoding="utf-8"))
        return data["reasoning_enumeration"]

    def test_enumeration_not_flagged(self):
        """Step-by-step enumeration must not be read as a loop in reasoning."""
        text = self._load_b_row()
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_buffers["reasoning"] = text[-c._rep_max_len:]
        c._rep_a_reasoning_min = 10  # disable A for this test
        assert not any(c._check_repetition("reasoning") for _ in range(6))

    def test_pre_fix_replay_still_flags(self):
        text = self._load_b_row()
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_buffers["reasoning"] = text[-c._rep_max_len:]
        c._rep_adjacent_reasoning = True
        c._rep_a_reasoning_min = 10
        assert any(c._check_repetition("reasoning") for _ in range(6))
    def test_looping_tool_arguments_detected(self):
        """Streamed tool-call arguments go through the detector in their own
        buffer, so a repeating tool call is caught and cannot contaminate the
        answer-phase check."""
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_check_chars = 1
        c._rep_defer_enabled = False  # this test pins tool-buffer routing, not the guard
        chunk = '{"city": "Paris", "date": "2026-11-26", "passengers": 2}, '
        delta = {"tool_calls": [{"index": 0, "function": {"arguments": chunk}}]}
        aborted = False
        for _ in range(15):
            _got, aborted = c._accumulate_delta_text(delta, [], [])
            if aborted:
                break
        assert aborted
        assert c._rep_trigger["phase"] == "tool"
        assert c._rep_buffers["content"] == ""


class TestDeferredAbort:
    """f24 guard: a detected loop is not cut until the post-detection tail is read.

    The abort is cancelled when the model completes a fenced answer or says a
    done marker and punctuates; it is confirmed once the lookahead is spent.
    """

    @staticmethod
    def _pending_client():
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_check_chars = 1
        c._rep_grace_content = 0
        frag = ("LOOP-FRAGMENT-" * 14)[:200]
        loop_text = ("prefix " + frag + " middle ") * 4 + frag
        for _ in range(3):
            c._ingest_rep_text(loop_text, "content")
        assert c._rep_defer_pending and not c._repetition_detected
        return c, frag

    def test_completed_fence_cancels_abort(self):
        c, _frag = self._pending_client()
        answer = "```json\n{\"rows\": [\"1\"]}\n" + "x" * 80 + "\n```"
        _got, aborted = c._accumulate_delta_text({"content": answer}, [], [])
        assert aborted is False
        assert c._repetition_detected is False
        assert c._rep_defer_muted is True
        # Muted for the rest of the generation: no re-detection.
        _got, aborted = c._accumulate_delta_text({"content": "plain text"}, [], [])
        assert aborted is False

    def test_done_marker_with_punctuated_answer_cancels_abort(self):
        c, _frag = self._pending_client()
        c._accumulate_delta_text(
            {"reasoning_content": "All steps verified. Final answer:"}, [], [])
        _got, aborted = c._accumulate_delta_text(
            {"content": "The answer is 42."}, [], [])
        assert aborted is False
        assert c._rep_defer_muted is True

    def test_unfinished_answer_stays_aborted(self):
        c, frag = self._pending_client()
        aborted = False
        for _ in range(15):  # 15 x 200 chars = 3,000 > 2,000 lookahead
            _got, aborted = c._accumulate_delta_text(
                {"tool_calls": [{"index": 0, "function": {"arguments": frag}}]}, [], [])
            if aborted:
                break
        assert aborted is True
        assert c._rep_trigger is not None

    def test_reset_clears_deferral_state(self):
        c, _frag = self._pending_client()
        c._reset_rep_state()
        assert c._rep_defer_pending is False
        assert c._rep_defer_muted is False
        assert c._rep_defer_seen == 0
        assert c._rep_defer_answer == []

    def test_guard_input_independent_of_chunk_size(self):
        """A loop detected mid-delta must feed the same tail to the guard as
        the same text delivered in 20-char slices (Loop Lab replay shape)."""
        c1 = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c2 = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        for c in (c1, c2):
            c._rep_check_chars = 1
            c._rep_grace_content = 0
        frag = ("LOOP-FRAGMENT-" * 14)[:200]
        text = ("prefix " + frag + " middle ") * 4 + frag + " after the loop " * 40

        c1._accumulate_delta_text({"content": text}, [], [])
        for i in range(0, len(text), 20):
            c2._accumulate_delta_text({"content": text[i:i + 20]}, [], [])

        assert c1._rep_defer_pending == c2._rep_defer_pending
        assert c1._repetition_detected == c2._repetition_detected
        assert "".join(c1._rep_defer_answer) == "".join(c2._rep_defer_answer)


class TestRepetitionSampleAggregate:
    def test_aggregate_survives_generation_reset(self):
        """A loop in an earlier generation call of the same sample must not be
        lost by the next call's reset, and must not leak into the next sample."""
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        c._rep_check_chars = 1
        c._rep_grace_content = 0
        c._rep_defer_enabled = False
        frag = ("LOOP-FRAGMENT-" * 14)[:200]
        c._ingest_rep_text(("prefix " + frag + " middle ") * 4 + frag, "content")
        assert c._repetition_detected is True
        assert c._rep_hit_in_sample is True

        c._reset_rep_state()      # next generation call, same sample
        assert c._repetition_detected is False
        assert c._rep_hit_in_sample is True

        c._begin_rep_sample()     # next sample
        assert c._rep_hit_in_sample is False
        assert c._rep_trigger_sample is None


class TestReasoningParsing:
    def test_reasoning_content_field_split(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "ignored",
            {"choices": [{"message": {"reasoning_content": "plan here",
                                      "content": "Final answer"}}]})
        assert thinking == "plan here"
        assert answer == "Final answer"

    def test_plain_text_is_all_answer(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer("Just the answer")
        assert thinking == ""
        assert answer == "Just the answer"

    # ── Literal <think>…</think> tags streamed as raw content (marker-less
    # reasoning). Graders must never see the reasoning; the answer must
    # survive intact. Regression coverage for the empty-answer bug found in
    # audit: these returned ("", "") before the tag-aware fallback existed.
    def test_literal_think_tags_extract_answer(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>\n2+2=4, so the choice is B.\n</think>\nAnswer: B")
        assert thinking == "2+2=4, so the choice is B."
        assert answer == "Answer: B"

    def test_literal_think_tags_no_newlines(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>reasoning here</think>The answer is 42")
        assert thinking == "reasoning here"
        assert answer == "The answer is 42"

    def test_literal_think_tags_reasoning_never_in_answer(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>Options: A, B, C, D. All wrong except B.</think>\n\n**B**")
        assert answer == "**B**"
        assert "Options" not in answer

    def test_literal_think_tags_multiple_blocks(self):
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>\nfirst attempt\n</think>\n<think>\nwait, reconsider\n</think>\nThe answer is C")
        assert thinking == "first attempt\nwait, reconsider"
        assert answer == "The answer is C"

    def test_unclosed_think_tag_yields_empty_answer(self):
        # Cut off mid-thinking: no answer exists — must stay empty so the
        # scorer reports NO_ANSWER instead of grading the reasoning.
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>\nLet me reason through this forever")
        assert answer == ""

    def test_inline_line_markers_still_win(self):
        # LM Studio's inline format (LF-separated "thinking"/"response" lines)
        # predates tag extraction and must keep its exact behavior.
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(
            "<think>\nthinking\nblah blah reasoning\nresponse\nAnswer: 42")
        assert thinking == "blah blah reasoning"
        assert answer == "Answer: 42"

    def test_prose_mention_of_think_tag_is_not_a_block(self):
        # "<think>" in running prose (not leading the text) is a topic mention,
        # not a reasoning block — the full text remains the answer (untagged path).
        text = "Models like <think> tags separate reasoning. The answer is B."
        c = LMStudioClient()
        thinking, answer = c._parse_reasoning_and_answer(text)
        assert thinking == ""
        assert answer == text

    def test_untagged_markerless_output_is_all_answer(self):
        # Marker-less reasoning (no tags, no line markers) cannot be split —
        # the whole text is the answer, unchanged from legacy behavior.
        c = LMStudioClient()
        text = "Step 1: consider A. Step 2: consider B. The answer is B."
        thinking, answer = c._parse_reasoning_and_answer(text)
        assert thinking == ""
        assert answer == text


class TestClientLoopSwitch:
    def test_get_client_recreates_on_loop_switch(self):
        async def _use():
            c = LMStudioClient()
            c._get_client()
            await c.aclose()
            return c
        c = asyncio.run(_use())

        async def _reuse_same_client():
            # Same client object on a FRESH loop must not reuse the dead pool
            second = c._get_client()
            await c.aclose()
            return second
        second = asyncio.run(_reuse_same_client())
        assert second is not None


# ── generate_completion streaming (fake HTTP, no network) ──────────


def _sse_data(obj) -> str:
    return "data: " + _json.dumps(obj)


def _content_chunk(text, reasoning=None):
    delta = {}
    if text is not None:
        delta["content"] = text
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    return _sse_data({"choices": [{"delta": delta}]})


class _FakeStreamResp:
    def __init__(self, lines, status_code=200):
        self._lines = lines
        self.status_code = status_code
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aiter_raw(self):
        # Mirror httpx.Response.aiter_raw(): yields raw bytes, line-terminated.
        for line in self._lines:
            yield (line + "\n").encode("utf-8")

    async def aread(self):
        return b"fake error body"

    async def aclose(self):
        self.closed = True


class _FakeHTTP:
    """Stands in for httpx.AsyncClient: records payloads, replays SSE lines."""
    def __init__(self, lines, status_code=200):
        self._lines = lines
        self.status_code = status_code
        self.stream_payloads = []
        self.post_payloads = []

    def stream(self, method, url, json=None, timeout=None):
        self.stream_payloads.append({"method": method, "url": url, "json": json})
        return _FakeStreamResp(self._lines, self.status_code)

    async def post(self, url, json=None, timeout=None):
        self.post_payloads.append({"url": url, "json": json})
        resp = MagicMock()
        resp.status_code = 200
        return resp


def _run(coro):
    return asyncio.run(coro)


class TestGenerateCompletion:
    def _client(self, lines, status=200):
        from unittest.mock import MagicMock
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        fake = _FakeHTTP(lines, status)
        c._get_client = MagicMock(return_value=fake)
        return c, fake

    def test_content_assembles_answer(self):
        lines = [_content_chunk("Hello "), _content_chunk("world"),
                 _sse_data({"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 4}}),
                 "data: [DONE]"]
        c, _ = self._client(lines)
        out = _run(c.generate_completion("Say hi", model_name="m"))
        assert out["answer_content"] == "Hello world"
        assert out["thinking_content"] == ""
        assert out["prompt_tokens"] == 8
        assert out["response_tokens"] == 4
        assert out["elapsed_time"] >= 0.0

    def test_multiline_data_event_assembles(self):
        """One SSE event split over several data: lines is legal and must parse."""
        lines = ['data: {"choices": [{"delta":',
                 'data:  {"content": "hi"}}]}',
                 "data: [DONE]"]
        c, _ = self._client(lines)
        out = _run(c.generate_completion("Say hi", model_name="m"))
        assert out["answer_content"] == "hi"

    def test_data_prefix_without_space(self):
        lines = ['data:{"choices": [{"delta": {"content": "ok"}}]}', "data:[DONE]"]
        c, _ = self._client(lines)
        out = _run(c.generate_completion("Say hi", model_name="m"))
        assert out["answer_content"] == "ok"

    def test_halt_event_aborts_inflight_stream(self):
        lines = [_content_chunk("Hello "), _content_chunk("world"), "data: [DONE]"]
        c, _fake = self._client(lines)
        halt = threading.Event()
        halt.set()
        c._halt_event = halt
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["answer_content"] == ""  # aborted before any content
        assert out["stop_reason"] == "halted"

    def test_reasoning_content_split(self):
        lines = [_content_chunk(None, reasoning="plan "),
                 _content_chunk("Final"),
                 "data: [DONE]"]
        c, _ = self._client(lines)
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["thinking_content"] == "plan "
        assert out["answer_content"] == "Final"
        assert out["raw_response"].startswith("<think>")
        assert out["stop_reason"] == "stop"

    def test_usage_reasoning_tokens_split_is_exact(self):
        lines = [_content_chunk(None, reasoning="plan "),
                 _content_chunk("Final"),
                 _sse_data({"choices": [], "usage": {
                     "prompt_tokens": 8, "completion_tokens": 40,
                     "completion_tokens_details": {"reasoning_tokens": 30}}}),
                 "data: [DONE]"]
        c, fake = self._client(lines)
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["thinking_tokens"] == 30
        assert out["response_tokens"] == 10
        # OpenAI-compatible streaming only sends the usage chunk when asked.
        assert fake.stream_payloads[0]["json"]["stream_options"] == {"include_usage": True}

    def test_finish_reason_length_propagates(self):
        lines = [_content_chunk(None, reasoning="plan "),
                 _sse_data({"choices": [{"delta": {}, "finish_reason": "length"}]}),
                 "data: [DONE]"]
        c, _ = self._client(lines)
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["stop_reason"] == "length"
        assert out["answer_content"] == ""

    def test_max_completion_tokens_alias_wins(self):
        c, fake = self._client(["data: [DONE]"])
        _run(c.generate_completion("q", model_name="m",
                                   max_tokens=100, max_completion_tokens=77))
        assert fake.stream_payloads[0]["json"]["max_tokens"] == 77

    def test_temperature_none_omitted(self):
        c, fake = self._client(["data: [DONE]"])
        _run(c.generate_completion("q", model_name="m", temperature=None))
        assert "temperature" not in fake.stream_payloads[0]["json"]

    def test_stop_tokens_and_system_prompt(self):
        c, fake = self._client(["data: [DONE]"])
        _run(c.generate_completion("q", system_prompt="sys", stop_tokens=["STOP"],
                                   model_name="m"))
        payload = fake.stream_payloads[0]["json"]
        assert payload["stop"] == ["STOP"]
        assert payload["messages"][0] == {"role": "system", "content": "sys"}
        assert payload["messages"][-1] == {"role": "user", "content": "q"}

    def test_images_become_multipart(self):
        c, fake = self._client(["data: [DONE]"])
        _run(c.generate_completion("look", model_name="m", images=["QUJD"]))
        content = fake.stream_payloads[0]["json"]["messages"][-1]["content"]
        assert isinstance(content, list)
        assert content[0] == {"type": "text", "text": "look"}
        assert content[1]["image_url"]["url"].endswith("QUJD")

    def test_non_200_raises(self):
        import pytest as _pt
        c, _ = self._client([], status=500)
        with _pt.raises(RuntimeError, match="status 500"):
            _run(c.generate_completion("q", model_name="m"))

    def test_no_model_raises(self):
        import pytest as _pt
        from unittest.mock import AsyncMock
        c = LMStudioClient()
        c.get_active_model_name = AsyncMock(return_value=None)
        with _pt.raises(ValueError, match="No model is loaded"):
            _run(c.generate_completion("q"))

    def test_rep_disabled_never_flags(self):
        frag = "Z" * 200
        lines = [_content_chunk(frag) for _ in range(8)] + ["data: [DONE]"]
        c, _ = self._client(lines)
        c._rep_disabled = True
        c._rep_check_chars = 1
        out = _run(c.generate_completion("q", model_name="m"))
        assert c._repetition_detected is False
        assert out["answer_content"] == frag * 8

    def test_rep_loop_aborts_stream(self):
        frag = "W" * 200
        lines = [_content_chunk(frag) for _ in range(10)] + ["data: [DONE]"]
        c, _fake = self._client(lines)
        c._rep_check_chars = 1
        _run(c.generate_completion("q", model_name="m"))
        assert c._repetition_detected is True

    def test_chat_completion_forwards_messages(self):
        c, fake = self._client([_content_chunk("hi"), "data: [DONE]"])
        out = _run(c.generate_chat_completion(
            [{"role": "user", "content": "hello"}], model_name="m"))
        assert fake.stream_payloads[0]["json"]["messages"] == [
            {"role": "user", "content": "hello"}]
        assert out["answer_content"] == "hi"

    def test_tools_in_payload(self):
        c, fake = self._client(["data: [DONE]"])
        _run(c.generate_chat_completion(
            [{"role": "user", "content": "hello"}], model_name="m",
            tools=[{"type": "function", "function": {"name": "search",
                                                     "description": "d",
                                                     "parameters": {}}}]))
        payload = fake.stream_payloads[0]["json"]
        assert payload["tools"][0]["function"]["name"] == "search"
        assert payload["tool_choice"] == "auto"

    def test_native_tool_calls_assembled(self):
        def _tool_chunk(idx, id=None, type=None, function=None, finish=None):
            tc = {"index": idx}
            if id:
                tc["id"] = id
            if type:
                tc["type"] = type
            if function:
                tc["function"] = function
            chunk = {"choices": [{"delta": {"tool_calls": [tc]}}]}
            if finish:
                chunk["choices"][0]["finish_reason"] = finish
            return _sse_data(chunk)

        lines = [
            _tool_chunk(0, id="call_1", type="function",
                        function={"name": "sea", "arguments": ""}),
            _tool_chunk(0, function={"name": "rch"}),
            _tool_chunk(0, function={"arguments": '{"que'}),
            _tool_chunk(0, function={"arguments": 'ry": "x"}'}),
            _tool_chunk(0, finish="tool_calls"),
            "data: [DONE]",
        ]
        c, _ = self._client(lines)
        out = _run(c.generate_chat_completion(
            [{"role": "user", "content": "hello"}], model_name="m",
            tools=[{"type": "function", "function": {"name": "search"}}]))
        assert out["stop_reason"] == "tool_calls"
        calls = out["tool_calls"]
        assert len(calls) == 1
        assert calls[0]["id"] == "call_1"
        assert calls[0]["function"]["name"] == "search"
        assert calls[0]["function"]["arguments"] == {"query": "x"}
        assert calls[0]["function"]["raw_arguments"] == '{"query": "x"}'

    def test_malformed_tool_arguments_preserved(self):
        def _tool_chunk(idx, id=None, function=None, finish=None):
            tc = {"index": idx}
            if id:
                tc["id"] = id
            if function:
                tc["function"] = function
            chunk = {"choices": [{"delta": {"tool_calls": [tc]}}]}
            if finish:
                chunk["choices"][0]["finish_reason"] = finish
            return _sse_data(chunk)

        lines = [
            _tool_chunk(0, id="call_9", function={"name": "search",
                                                  "arguments": "not-json"}),
            _tool_chunk(0, finish="tool_calls"),
            "data: [DONE]",
        ]
        c, _ = self._client(lines)
        out = _run(c.generate_chat_completion(
            [{"role": "user", "content": "hello"}], model_name="m",
            tools=[{"type": "function", "function": {"name": "search"}}]))
        assert out["tool_calls"][0]["function"]["arguments"] == {
            "__raw_arguments__": "not-json"}


class _FakeHTTPSequence(_FakeHTTP):
    """Replays a different SSE line list on each stream() call (last repeats)."""

    def __init__(self, streams):
        super().__init__([])
        self._streams = list(streams)
        self.stream_calls = 0

    def stream(self, method, url, json=None, timeout=None):
        self.stream_payloads.append({"method": method, "url": url, "json": json})
        lines = self._streams[min(self.stream_calls, len(self._streams) - 1)]
        self.stream_calls += 1
        return _FakeStreamResp(lines)


class TestVisionEmptyRetries:
    """A crashed vision request (empty stream) is retried; text answers and
    thinking-only truncations are not."""

    def _client(self, streams):
        from unittest.mock import MagicMock
        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        fake = _FakeHTTPSequence(streams)
        c._get_client = MagicMock(return_value=fake)
        return c, fake

    def test_empty_vision_response_retried(self):
        c, fake = self._client([[], [_content_chunk("ok"), "data: [DONE]"]])
        out = _run(c.generate_completion("q", model_name="m", images=["QUJD"]))
        assert out["answer_content"] == "ok"
        assert out["vision_retries"] == 1
        assert fake.stream_calls == 2

    def test_empty_text_response_not_retried(self):
        c, fake = self._client([[]])
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["vision_retries"] == 0
        assert fake.stream_calls == 1

    def test_vision_retries_capped(self):
        c, fake = self._client([[], [], [], [_content_chunk("ok"), "data: [DONE]"]])
        out = _run(c.generate_completion("q", model_name="m", images=["QUJD"]))
        assert out["vision_retries"] == 2
        assert fake.stream_calls == 3
        assert out["answer_content"] == ""

    def test_thinking_only_not_retried(self):
        c, fake = self._client([[_content_chunk(None, reasoning="plan")]])
        out = _run(c.generate_completion("q", model_name="m", images=["QUJD"]))
        assert out["vision_retries"] == 0
        assert fake.stream_calls == 1

    def test_chat_completion_also_retries(self):
        c, fake = self._client([[], [_content_chunk("hi"), "data: [DONE]"]])
        out = _run(c.generate_chat_completion(
            [{"role": "user", "content": "hello"}], model_name="m",
            images=["QUJD"]))
        assert out["answer_content"] == "hi"
        assert out["vision_retries"] == 1
        assert fake.stream_calls == 2


class TestStreamResilience:
    """Stalled-stream retry: one transient failure recovers, repeat failure
    raises a descriptive (non-blank) error instead of bare httpx.ReadTimeout."""

    def _scripted_client(self, behaviors, monkeypatch):
        import httpx as _httpx
        from unittest.mock import MagicMock
        import backend.lm_studio.client as _lc
        monkeypatch.setattr(_lc, "_STREAM_RETRY_BACKOFF_SECS", 0.0)

        class _ScriptedHTTP:
            def __init__(self):
                self.stream_calls = 0

            def stream(self, method, url, json=None, timeout=None):
                self.stream_calls += 1
                mode = behaviors[min(self.stream_calls - 1, len(behaviors) - 1)]
                if mode == "timeout":
                    raise _httpx.ReadTimeout("timed out")
                return _FakeStreamResp([_content_chunk("hi"), "data: [DONE]"])

        c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
        fake = _ScriptedHTTP()
        c._get_client = MagicMock(return_value=fake)
        return c, fake

    def test_transient_timeout_retried_once(self, monkeypatch):
        c, fake = self._scripted_client(["timeout", "ok"], monkeypatch)
        out = _run(c.generate_completion("q", model_name="m"))
        assert out["answer_content"] == "hi"
        assert fake.stream_calls == 2

    def test_repeat_timeout_raises_descriptive_error(self, monkeypatch):
        import pytest as _pt
        c, fake = self._scripted_client(["timeout", "timeout"], monkeypatch)
        with _pt.raises(RuntimeError, match="ReadTimeout.*300s"):
            _run(c.generate_completion("q", model_name="m"))
        assert fake.stream_calls == 2


# ── Native model-management endpoints (load/unload/state, no network) ─────

class _FakeJSONResp:
    """Minimal httpx.Response stand-in: status_code, text, json()."""

    def __init__(self, status_code=200, body=None, text=None):
        self.status_code = status_code
        self._body = body
        self.text = text if text is not None else (
            "" if body is None else _json.dumps(body))

    def json(self):
        return self._body


class _FakeLifecycleHTTP:
    """Stands in for httpx.AsyncClient on the native admin endpoints."""

    def __init__(self, get_responses=None, post_responses=None):
        self._get_responses = list(get_responses or [])
        self._post_responses = list(post_responses or [])
        self.get_calls = []
        self.post_calls = []

    async def get(self, url, timeout=None):
        self.get_calls.append(url)
        resp = self._get_responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp

    async def post(self, url, json=None, timeout=None):
        self.post_calls.append({"url": url, "json": json})
        resp = self._post_responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _lifecycle_client(get_responses=None, post_responses=None):
    c = LMStudioClient(base_url="http://127.0.0.1:1234/v1")
    fake = _FakeLifecycleHTTP(get_responses, post_responses)
    from unittest.mock import MagicMock
    c._get_client = MagicMock(return_value=fake)
    return c, fake


class TestLoadModel:
    """load_model() captures instance_id from every documented body shape."""

    def _load(self, body, status=200):
        c, fake = _lifecycle_client(
            post_responses=[_FakeJSONResp(status, body)])
        out = _run(c.load_model("m1"))
        assert fake.post_calls[0]["url"] == "http://127.0.0.1:1234/api/v1/models/load"
        assert fake.post_calls[0]["json"] == {"model": "m1"}
        return c, out

    def test_instance_id_from_body(self):
        c, out = self._load({"instance_id": "inst-1"})
        assert out["instance_id"] == "inst-1"
        assert c._loaded_instance_id == "inst-1"

    def test_instance_id_from_data(self):
        c, out = self._load({"data": {"instance_id": "inst-2"}})
        assert out["instance_id"] == "inst-2"
        assert c._loaded_instance_id == "inst-2"

    def test_instance_id_falls_back_to_id(self):
        c, out = self._load({"id": "inst-3"})
        assert out["instance_id"] == "inst-3"

    def test_instance_id_falls_back_to_data_id(self):
        _c, out = self._load({"data": {"id": "inst-4"}})
        assert out["instance_id"] == "inst-4"

    def test_instance_id_falls_back_to_model_id(self):
        _c, out = self._load({"model_id": "inst-5"})
        assert out["instance_id"] == "inst-5"

    def test_no_instance_id_keeps_body(self):
        c, out = self._load({"status": "loaded"})
        assert "instance_id" not in out
        assert out["body"] == {"status": "loaded"}
        assert c._loaded_instance_id is None

    def test_http_error_status_is_returned_not_raised(self):
        _c, out = self._load({"error": "nope"}, status=500)
        assert out["status_code"] == 500
        assert out["body"] == {"error": "nope"}

    def test_empty_body_becomes_empty_dict(self):
        c, fake = _lifecycle_client(
            post_responses=[_FakeJSONResp(200, body=None, text="")])
        out = _run(c.load_model("m1"))
        assert out == {"status_code": 200, "body": {}}

    def test_exception_returns_error_dict(self):
        c, _fake = _lifecycle_client(post_responses=[RuntimeError("boom")])
        out = _run(c.load_model("m1"))
        assert out == {"error": "boom"}


class TestFetchInstanceIdFromModels:
    """/api/v1/models lookup: exact id first, then a loaded-entry fallback."""

    def _fetch(self, entries, status=200):
        c, fake = _lifecycle_client(
            get_responses=[_FakeJSONResp(status, {"data": entries})])
        out = _run(c._fetch_instance_id_from_models("m1"))
        assert fake.get_calls[0] == "http://127.0.0.1:1234/api/v1/models"
        return out

    def test_matches_model_and_prefers_instance_id(self):
        assert self._fetch([
            {"id": "other", "instance_id": "i-0"},
            {"id": "m1", "instance_id": "i-1"},
        ]) == "i-1"

    def test_falls_back_to_id_field(self):
        assert self._fetch([{"id": "m1"}]) == "m1"

    def test_loaded_entry_fallback_scans_id_like_keys(self):
        # No entry matches "m1"; the loaded entry has no plain "id" key, so the
        # first truthy id/instance-like key wins.
        assert self._fetch([
            {"state": "not-loaded", "model_key": "x"},
            {"state": "loaded", "model_instance": "mi-9"},
        ]) == "mi-9"

    def test_non_200_returns_none(self):
        assert self._fetch([], status=404) is None

    def test_exception_returns_none(self):
        c, _fake = _lifecycle_client(get_responses=[RuntimeError("boom")])
        assert _run(c._fetch_instance_id_from_models("m1")) is None


class TestUnloadModel:
    """unload_model() fallback ladder: stored id → models query → model_id → {}."""

    def test_uses_stored_instance_id_without_querying(self):
        c, fake = _lifecycle_client(post_responses=[_FakeJSONResp(200, {"ok": True})])
        c._loaded_instance_id = "i-1"
        out = _run(c.unload_model("m1"))
        assert fake.get_calls == []
        assert fake.post_calls[0]["json"] == {"instance_id": "i-1"}
        assert out == {"status_code": 200, "body": {"ok": True}}

    def test_queries_models_when_nothing_stored(self):
        c, fake = _lifecycle_client(
            get_responses=[_FakeJSONResp(200, {"data": [{"id": "m1", "instance_id": "i-2"}]})],
            post_responses=[_FakeJSONResp(200, {"ok": True})],
        )
        _run(c.unload_model("m1"))
        assert len(fake.get_calls) == 1
        assert fake.post_calls[0]["json"] == {"instance_id": "i-2"}

    def test_falls_back_to_model_id_as_instance_id(self):
        c, fake = _lifecycle_client(
            get_responses=[_FakeJSONResp(200, {"data": []})],
            post_responses=[_FakeJSONResp(200, {"ok": True})],
        )
        _run(c.unload_model("m1"))
        assert fake.post_calls[0]["json"] == {"instance_id": "m1"}

    def test_empty_payload_when_nothing_known(self):
        c, fake = _lifecycle_client(post_responses=[_FakeJSONResp(200, {})])
        _run(c.unload_model())
        assert fake.post_calls[0]["json"] == {}

    def test_retries_with_model_id_on_instance_id_error(self):
        c, fake = _lifecycle_client(
            get_responses=[_FakeJSONResp(200, {"data": [{"id": "m1", "instance_id": "i-2"}]})],
            post_responses=[
                _FakeJSONResp(400, {"error": {"message": "invalid instance_id"}}),
                _FakeJSONResp(200, {"ok": True}),
            ],
        )
        out = _run(c.unload_model("m1"))
        assert len(fake.post_calls) == 2
        assert fake.post_calls[1]["json"] == {"instance_id": "m1"}
        assert out == {"status_code": 200, "body": {"ok": True}}

    def test_non_200_returns_status_and_body(self):
        c, _fake = _lifecycle_client(
            post_responses=[_FakeJSONResp(500, {"error": "server down"})])
        out = _run(c.unload_model())
        assert out == {"status_code": 500, "body": {"error": "server down"}}

    def test_exception_returns_error_dict(self):
        c, _fake = _lifecycle_client(post_responses=[RuntimeError("boom")])
        assert _run(c.unload_model("m1")) == {"error": "boom"}


class TestGetModelState:
    def _state(self, entries, status=200, model_id="m1"):
        c, _fake = _lifecycle_client(
            get_responses=[_FakeJSONResp(status, {"data": entries})])
        return _run(c.get_model_state(model_id))

    def test_returns_state_for_matching_model(self):
        assert self._state([{"id": "other", "state": "loaded"},
                            {"id": "m1", "state": "not-loaded"}]) == "not-loaded"

    def test_missing_state_defaults_to_unknown(self):
        assert self._state([{"id": "m1"}]) == "unknown"

    def test_unknown_model_returns_none(self):
        assert self._state([{"id": "other", "state": "loaded"}]) is None

    def test_non_200_returns_none(self):
        assert self._state([], status=500) is None

    def test_exception_returns_none(self):
        c, _fake = _lifecycle_client(get_responses=[RuntimeError("boom")])
        assert _run(c.get_model_state("m1")) is None


class TestGetLoadedModels:
    def _models(self, payload, status=200):
        c, fake = _lifecycle_client(get_responses=[_FakeJSONResp(status, payload)])
        return _run(c.get_loaded_models()), fake

    def test_openai_data_list_normalized(self):
        models, fake = self._models({"data": [{"id": "m1"}, {"id": "m2"}]})
        assert [m["id"] for m in models] == ["m1", "m2"]
        assert fake.get_calls[0] == "http://127.0.0.1:1234/v1/models"

    def test_legacy_models_key_and_name_fallback(self):
        models, _ = self._models({"models": [{"name": "m1"}, {"model": "m2"}, "m3"]})
        assert [m["id"] for m in models] == ["m1", "m2", "m3"]

    # NOTE: the `isinstance(data, list)` normalization branch in
    # get_loaded_models() is unreachable today (data.get() raises first on a
    # bare list). backend/lm_studio/client.py is outside this task's file
    # ownership, so no test pins the buggy behavior here.

    def test_404_and_500_return_empty(self):
        for status in (404, 500):
            models, _ = self._models({}, status=status)
            assert models == []

    def test_connection_error_propagates(self):
        import pytest as _pt
        c, _fake = _lifecycle_client(get_responses=[RuntimeError("refused")])
        with _pt.raises(RuntimeError, match="refused"):
            _run(c.get_loaded_models())


class TestGetModelsMetadata:
    def test_maps_entries_by_id_and_filters_bad_ones(self):
        c, fake = _lifecycle_client(get_responses=[_FakeJSONResp(200, {"data": [
            {"id": "m1", "max_context_length": 4096},
            {"id": "m2", "state": "loaded"},
            {"state": "loaded"},          # no id → dropped
            "not-a-dict",                 # non-dict → dropped
        ]})])
        meta = _run(c.get_models_metadata())
        assert set(meta) == {"m1", "m2"}
        assert meta["m1"]["max_context_length"] == 4096
        # /v1 is stripped for the native API base
        assert fake.get_calls[0] == "http://127.0.0.1:1234/api/v0/models"

    def test_non_200_returns_empty(self):
        c, _fake = _lifecycle_client(get_responses=[_FakeJSONResp(404, {})])
        assert _run(c.get_models_metadata()) == {}

    def test_exception_returns_empty(self):
        c, _fake = _lifecycle_client(get_responses=[RuntimeError("boom")])
        assert _run(c.get_models_metadata()) == {}


class TestStopGeneration:
    def test_posts_stop_prompt(self):
        c, fake = _lifecycle_client(post_responses=[_FakeJSONResp(200, {})])
        out = _run(c.stop_generation("m1", temperature=0.2))
        payload = fake.post_calls[0]["json"]
        assert payload["model"] == "m1"
        assert payload["messages"] == [{"role": "user", "content": "[STOP]"}]
        assert payload["temperature"] == 0.2
        assert payload["stream"] is False
        assert "max_tokens" not in payload
        assert out == {"status_code": 200}

    def test_includes_max_tokens_when_given(self):
        c, fake = _lifecycle_client(post_responses=[_FakeJSONResp(200, {})])
        _run(c.stop_generation("m1", max_tokens=7))
        assert fake.post_calls[0]["json"]["max_tokens"] == 7

    def test_exception_returns_error_dict(self):
        c, _fake = _lifecycle_client(post_responses=[RuntimeError("boom")])
        assert _run(c.stop_generation("m1")) == {"error": "boom"}
