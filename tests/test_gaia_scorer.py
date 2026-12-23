"""Tests for backend/benchmarks/gaia_scorer.py — the official GAIA scorer port."""
import asyncio

from backend.benchmarks.gaia_scorer import question_scorer, normalize_number_str, normalize_str, split_string


def _run_async(coro):
    return asyncio.run(coro)


class TestNormalize:
    def test_number_strips_units_and_commas(self):
        assert normalize_number_str("$1,000,000") == 1000000.0
        assert normalize_number_str("45%") == 45.0

    def test_non_number_is_inf(self):
        assert normalize_number_str("abc") == float("inf")

    def test_split_on_commas_and_semicolons(self):
        assert split_string("a, b; c") == ["a", " b", " c"]

    def test_normalize_str_removes_punct_and_spaces(self):
        assert normalize_str("The  Answer, Ltd.") == "theanswerltd"

    def test_normalize_str_keeps_punct_when_disabled(self):
        assert normalize_str("a, b.", remove_punct=False) == "a,b."


class TestQuestionScorer:
    def test_numeric_equal(self):
        assert question_scorer("519", "519") is True

    def test_numeric_with_unit_in_answer(self):
        assert question_scorer("$519", "519") is True
        assert question_scorer("519%", "519") is True

    def test_numeric_unequal(self):
        assert question_scorer("518", "519") is False

    def test_comma_list_quirk(self):
        # Official quirk: "3,676" is a two-element list, NOT the number 3676.
        assert question_scorer("3676", "3,676") is False
        assert question_scorer("3, 676", "3,676") is True

    def test_list_of_numbers(self):
        assert question_scorer("3.1.3.1; 1.11.1.7", "3.1.3.1; 1.11.1.7") is True
        assert question_scorer("1.11.1.7; 3.1.3.1", "3.1.3.1; 1.11.1.7") is False

    def test_list_length_mismatch_fails(self):
        assert question_scorer("1,2", "1,2,3") is False

    def test_string_exact(self):
        assert question_scorer("Rome", "Rome") is True

    def test_string_normalization_case_punct_space(self):
        # Official scorer does NOT strip articles — it removes whitespace,
        # punctuation and case-folds only.
        assert question_scorer("Eiffel Tower.", "eiffel tower") is True
        assert question_scorer("The Eiffel Tower", "Eiffel Tower") is False

    def test_string_unequal(self):
        assert question_scorer("Paris", "Rome") is False

    def test_none_model_answer(self):
        assert question_scorer(None, "Rome") is False


class TestExtraction:
    def test_final_answer_last_marker_wins(self):
        from backend.benchmarks.gaia import _extract_final_answer_official
        text = (
            "FINAL ANSWER: draft one\n"
            "let me reconsider\n"
            "FINAL ANSWER: the real one\n"
        )
        assert _extract_final_answer_official(text) == "the real one"

    def test_final_answer_case_insensitive(self):
        from backend.benchmarks.gaia import _extract_final_answer_official
        assert _extract_final_answer_official("final answer: 42") == "42"

    def test_no_marker_returns_empty(self):
        from backend.benchmarks.gaia import _extract_final_answer_official
        assert _extract_final_answer_official("no marker here") == ""


class TestAttachmentSupport:
    def test_attachment_kind_classification(self):
        from backend.benchmarks.gaia import _attachment_kind
        assert _attachment_kind("x.png") == "image"
        assert _attachment_kind("x.xlsx") == "spreadsheet"
        assert _attachment_kind("x.csv") == "table"
        assert _attachment_kind("x.pdf") == "pdf"
        assert _attachment_kind("x.mp3") == "audio"
        assert _attachment_kind("x.zip") == "archive"
        assert _attachment_kind("x.docx") == "office"
        assert _attachment_kind("x.txt") == "text"

    def test_missing_attachment_skips(self):
        import asyncio
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark

        bench = GAIABenchmark(MagicMock(), MagicMock())
        sample = {
            "task_id": "gaia/x",
            "turns": [{"role": "user", "content": "look at the file"}],
            "ground_truth": "42",
            "file_name": "missing.png",
            "attachment": None,
            "category": "level_level2",
        }
        out = asyncio.run(bench.evaluate_sample(sample, {}, "m"))
        assert out["scoring_details"]["skip_reason"] == "attachment_required"

    def test_audio_attachment_skips(self):
        import asyncio
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark

        bench = GAIABenchmark(MagicMock(), MagicMock())
        sample = {
            "task_id": "gaia/x",
            "turns": [{"role": "user", "content": "listen"}],
            "ground_truth": "42",
            "file_name": "clip.mp3",
            "attachment": {"path": "data/gaia_attachments/2023/validation/clip.mp3",
                           "name": "clip.mp3", "kind": "audio"},
            "category": "level_level2",
        }
        out = asyncio.run(bench.evaluate_sample(sample, {}, "m"))
        assert out["scoring_details"]["skip_reason"] == "audio_attachment"

    def test_text_attachment_injected_into_turn_zero(self, tmp_path):
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark

        att = tmp_path / "notes.txt"
        att.write_text("the secret word is banana", encoding="utf-8")
        sample = {
            "task_id": "gaia/x",
            "turns": [{"role": "user", "content": "what is the secret word?"}],
            "ground_truth": "banana",
            "tools": [],
            "max_turns": 1,
            "file_name": "notes.txt",
            "attachment": {"path": str(att), "name": "notes.txt", "kind": "text"},
            "category": "level_level1",
        }
        bench = GAIABenchmark(MagicMock(), MagicMock())
        seen = {}

        async def _gen(messages, params, model, tools=None, images=None, **kw):
            seen["messages"] = messages
            return {"answer_content": "FINAL ANSWER: banana",
                    "raw_response": "FINAL ANSWER: banana",
                    "thinking_content": "", "elapsed_time": 0.1, "tps": 10.0,
                    "ttft": 0.1, "prompt_tokens": 10, "response_tokens": 5,
                    "thinking_tokens": 0, "stop_reason": "stop"}

        bench._generate_chat = _gen
        _run_async(bench.evaluate_turn(
            0, list(sample["turns"]), sample, {}, "test"))
        user_msg = next(m for m in seen["messages"] if m["role"] == "user")
        assert "the secret word is banana" in user_msg["content"]
        assert "notes.txt" in user_msg["content"]

    def test_image_attachment_passed_as_images(self, tmp_path):
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark, _image_b64

        png = tmp_path / "img.png"
        png.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        sample = {
            "task_id": "gaia/x",
            "turns": [{"role": "user", "content": "what does the image show?"}],
            "ground_truth": "42",
            "tools": [],
            "max_turns": 1,
            "file_name": "img.png",
            "attachment": {"path": str(png), "name": "img.png", "kind": "image"},
            "category": "level_level1",
        }
        bench = GAIABenchmark(MagicMock(), MagicMock())
        seen = {}

        async def _gen(messages, params, model, tools=None, images=None, **kw):
            seen["images"] = images
            return {"answer_content": "FINAL ANSWER: 42",
                    "raw_response": "FINAL ANSWER: 42",
                    "thinking_content": "", "elapsed_time": 0.1, "tps": 10.0,
                    "ttft": 0.1, "prompt_tokens": 10, "response_tokens": 5,
                    "thinking_tokens": 0, "stop_reason": "stop"}

        bench._generate_chat = _gen
        _run_async(bench.evaluate_turn(
            0, list(sample["turns"]), sample, {}, "test"))
        assert seen["images"] and seen["images"][0] == _image_b64(str(png))

    def test_zip_text_members_extracted(self, tmp_path):
        import zipfile
        from backend.benchmarks.gaia import _extract_zip

        z = tmp_path / "bundle.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("a.txt", "first file content")
            zf.writestr("b.py", "print('hello')")
            zf.writestr("image.png", b"\x89PNG fake")
        out = _extract_zip(z)
        assert "first file content" in out
        assert "print('hello')" in out
        assert "image.png" not in out or None  # binary members are skipped silently


class TestAttachmentSkip:
    def test_file_question_is_skipped(self):
        import asyncio
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark

        bench = GAIABenchmark(MagicMock(), MagicMock())
        sample = {
            "task_id": "gaia/x",
            "turns": [{"role": "user", "content": "see the image"}],
            "ground_truth": "42",
            "file_name": "x.png",
            "category": "level_level2",
        }
        out = asyncio.run(bench.evaluate_sample(sample, {}, "m"))
        assert out["correct"] is False
        sd = out["scoring_details"]
        assert sd["skipped"] is True
        assert sd["skip_reason"] == "attachment_required"
        assert sd["attachment"] == "x.png"

class TestToolCallParser:
    def _bench(self):
        from unittest.mock import MagicMock
        from backend.benchmarks.gaia import GAIABenchmark
        return GAIABenchmark(MagicMock(), MagicMock())

    def test_bare_object_with_nested_arguments(self):
        calls = self._bench()._parse_tool_calls(
            '{"name": "search", "arguments": {"query": "x", "opts": {"k": [1, 2]}}}')
        assert calls == [
            {"name": "search", "arguments": {"query": "x", "opts": {"k": [1, 2]}}}]

    def test_fence_closing_without_newline(self):
        calls = self._bench()._parse_tool_calls(
            '```tool\n{"name": "calculator", "arguments": {"expression": "2+2"}}```')
        assert calls == [
            {"name": "calculator", "arguments": {"expression": "2+2"}}]

    def test_fence_array_of_calls(self):
        calls = self._bench()._parse_tool_calls(
            '```tool\n[{"name": "a", "arguments": {}}, {"name": "b", "arguments": {}}]\n```')
        assert [c["name"] for c in calls] == ["a", "b"]
