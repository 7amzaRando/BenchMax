"""Custom benchmark builder tests (backend/ops/custom.py + benchmarks/custom.py + API).

Never touches the real records/ directory: CUSTOM_DIR is monkeypatched to a
tmp_path for every test, and the 2s directory cache is cleared around each one.
"""
import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def custom_root(tmp_path, monkeypatch):
    """Redirect CUSTOM_DIR to a tmp dir; reset the 2s directory cache."""
    from backend.ops import custom as cmod
    d = tmp_path / "custom_benchmarks"
    monkeypatch.setattr(cmod, "CUSTOM_DIR", d)
    cmod._dir_cache["ts"] = 0.0
    cmod._dir_cache["items"] = []
    yield d
    cmod._dir_cache["ts"] = 0.0
    cmod._dir_cache["items"] = []


def _samples():
    return [
        {"task_id": "q1",
         "prompt": "Which SQL clause filters rows?\nA) WHERE\nB) GROUP BY",
         "type": "mcq", "answer": "A", "valid_letters": ["A", "B"],
         "category": "SQL"},
        {"prompt": "Return only the number: 17 * 3",
         "type": "exact", "answer": "51", "match": "numeric"},
        {"prompt": "Describe bytes in 3 words. No commas. Mention 'silicon'.",
         "type": "constraint",
         "constraints": [{"rule": "word_count", "max": 5},
                         {"rule": "forbidden", "words": [","]},
                         {"rule": "contains", "text": "silicon"}]},
        {"prompt": "Explain caching in one sentence using the word 'latency'.",
         "type": "free_form", "answer": "latency"},
    ]


def _doc(name="My Company Eval", slug=None, samples=None, **kw):
    doc = {"schema_version": 1, "name": name, "description": "internal product questions",
           "category": "Custom", "samples": _samples() if samples is None else samples}
    if slug:
        doc["slug"] = slug
    doc.update(kw)
    return doc


def _save(name="My Company Eval", slug=None, samples=None, **kw):
    from backend.ops.custom import save_custom_benchmark
    return save_custom_benchmark(_doc(name=name, slug=slug, samples=samples, **kw))


class TestValidation:
    def _errors(self, doc):
        from backend.ops.custom import validate_definition
        _, errors = validate_definition(doc)
        return errors

    def test_valid_doc(self):
        errors = self._errors(_doc())
        assert errors == []

    def test_missing_prompt(self):
        errors = self._errors(_doc(samples=[{"type": "mcq", "answer": "A"}]))
        assert any("'prompt' is required" in e for e in errors)

    def test_unknown_type(self):
        errors = self._errors(_doc(samples=[{"type": "poetry", "prompt": "x"}]))
        assert any("unknown type 'poetry'" in e for e in errors)

    def test_mcq_without_answer(self):
        errors = self._errors(_doc(samples=[{"type": "mcq", "prompt": "pick one"}]))
        assert any("requires a non-empty string 'answer'" in e for e in errors)

    def test_mcq_multi_string_answers(self):
        errors = self._errors(_doc(samples=[
            {"type": "mcq_multi", "prompt": "pick all", "answers": "AB"}]))
        assert any("'answers' as a non-empty list" in e for e in errors)

    def test_exact_bad_match(self):
        errors = self._errors(_doc(samples=[
            {"type": "exact", "prompt": "x", "answer": "5", "match": "fuzzy"}]))
        assert any("'match' must be 'strict' or 'numeric'" in e for e in errors)

    def test_constraint_unknown_rule(self):
        errors = self._errors(_doc(samples=[
            {"type": "constraint", "prompt": "x",
             "constraints": [{"rule": "max_lines", "value": 3}]}]))
        assert any("unknown rule 'max_lines'" in e for e in errors)

    def test_too_many_samples(self):
        errors = self._errors(_doc(samples=[
            {"prompt": "p", "type": "free_form", "answer": "kw"}] * 20_001))
        assert any("maximum is 20,000" in e for e in errors)

    def test_reserved_name_case_insensitive(self):
        for name in ("HumanEval", "humaneval", "Human Eval", "human-eval", "benchmax lite"):
            errors = self._errors(_doc(name=name))
            assert any("collides with a built-in benchmark" in e for e in errors), name

    def test_reserved_slug(self):
        errors = self._errors(_doc(name="Totally Original", slug="mmlu-pro"))
        assert any("collides with a built-in" in e for e in errors)

    def test_duplicate_task_ids(self):
        dup = {"prompt": "x", "type": "mcq", "answer": "A"}
        errors = self._errors(_doc(samples=[
            {**dup, "task_id": "q1"}, {**dup, "task_id": "q1"}]))
        assert any("duplicate task_id 'q1'" in e for e in errors)

    def test_path_traversal_slugs_rejected(self):
        for slug in ("../x", "a/b", "Uppercase", "-lead", "has space", "a" * 65):
            errors = self._errors(_doc(name="Some Eval", slug=slug))
            assert any("is invalid" in e for e in errors), slug

    def test_bad_schema_version(self):
        errors = self._errors(_doc(schema_version=2))
        assert any("schema_version must be 1" in e for e in errors)

    def test_empty_samples(self):
        errors = self._errors(_doc(samples=[]))
        assert any("non-empty list" in e for e in errors)

    def test_auto_task_ids_in_normalized_doc(self):
        from backend.ops.custom import validate_definition
        normalized, errors = validate_definition(_doc(slug="my-eval"))
        assert errors == []
        tids = [s["task_id"] for s in normalized["samples"]]
        assert tids == ["q1", "my-eval/1", "my-eval/2", "my-eval/3"]

    def test_valid_letters_list_normalized(self):
        from backend.ops.custom import validate_definition
        normalized, errors = validate_definition(_doc())
        assert errors == []
        assert normalized["samples"][0]["valid_letters"] == "AB"


class TestSaveListGetDelete:
    def test_save_list_get_roundtrip(self, custom_root):
        saved = _save()
        assert (custom_root / "my-company-eval.json").exists()
        assert saved["slug"] == "my-company-eval"
        assert saved["created_at"] and saved["updated_at"]

        from backend.ops.custom import list_custom_benchmarks, get_custom_benchmark
        metas = list_custom_benchmarks()
        assert len(metas) == 1
        assert metas[0]["name"] == "My Company Eval"
        assert metas[0]["samples"] == 4
        assert metas[0]["slug"] == "my-company-eval"

        doc = get_custom_benchmark("my-company-eval")
        assert doc is not None
        assert len(doc["samples"]) == 4
        assert doc["samples"][0]["task_id"] == "q1"
        assert get_custom_benchmark("nope") is None

    def test_save_preserves_created_at(self, custom_root):
        saved = _save()
        saved2 = _save()
        assert saved2["created_at"] == saved["created_at"]

    def test_invalid_save_raises_and_writes_nothing(self, custom_root):
        from backend.ops.custom import ValidationError
        with pytest.raises(ValidationError) as exc:
            _save(samples=[{"type": "mcq", "prompt": "x"}])
        assert exc.value.errors
        assert list(custom_root.glob("*.json")) == []

    def test_save_failure_leaves_no_temp_file(self, custom_root, monkeypatch):
        from backend.ops import custom as cmod

        def broken_replace(_src, _dst):
            raise OSError("disk full")

        monkeypatch.setattr(cmod.os, "replace", broken_replace)
        with pytest.raises(OSError, match="disk full"):
            _save()
        # Neither the definition nor its hidden .tmp scratch may survive.
        assert list(custom_root.iterdir()) == []

    def test_delete(self, custom_root):
        _save()
        from backend.ops.custom import delete_custom_benchmark, get_custom_benchmark
        assert delete_custom_benchmark("my-company-eval") is True
        assert get_custom_benchmark("my-company-eval") is None
        assert delete_custom_benchmark("my-company-eval") is False

    def test_slug_for_name_and_is_custom(self, custom_root):
        from backend.ops.custom import slug_for_name, is_custom_benchmark
        _save()
        assert slug_for_name("My Company Eval") == "my-company-eval"
        assert slug_for_name("Unknown Benchmark") is None
        assert is_custom_benchmark("My Company Eval") is True
        assert is_custom_benchmark("Unknown Benchmark") is False

    def test_load_custom_samples_fills_task_ids(self, custom_root):
        _save()
        from backend.ops.custom import load_custom_samples
        samples = load_custom_samples("my-company-eval")
        assert samples[1]["task_id"] == "my-company-eval/1"
        with pytest.raises(FileNotFoundError):
            load_custom_samples("gone")


class TestCorruptFileSkipped:
    def test_corrupt_file_skipped_and_logged(self, custom_root, caplog):
        _save()
        (custom_root / "broken.json").write_text("{not json", encoding="utf-8")
        from backend.ops.custom import list_custom_benchmarks
        with caplog.at_level(logging.WARNING, logger="backend.ops.custom"):
            metas = list_custom_benchmarks()
        assert len(metas) == 1  # the valid one still shows
        assert any("Skipping unreadable custom benchmark file" in r.message for r in caplog.records)

    def test_invalid_file_skipped_and_logged(self, custom_root, caplog):
        custom_root.mkdir(parents=True, exist_ok=True)
        bad = _doc(name="Broken Bench")
        bad["samples"] = [{"type": "mcq", "prompt": "x"}]  # missing answer
        (custom_root / "broken-bench.json").write_text(json.dumps(bad), encoding="utf-8")
        from backend.ops.custom import list_custom_benchmarks
        with caplog.at_level(logging.WARNING, logger="backend.ops.custom"):
            metas = list_custom_benchmarks()
        assert metas == []
        assert any("Skipping invalid custom benchmark file" in r.message for r in caplog.records)


class TestDispatch:
    def test_instantiate_custom(self, custom_root):
        _save()
        from backend.ops.bench import _instantiate_benchmark
        from backend.benchmarks.custom import CustomBenchmark
        bench = _instantiate_benchmark("My Company Eval", MagicMock(), MagicMock())
        assert isinstance(bench, CustomBenchmark)
        assert bench.slug == "my-company-eval"

    def test_instantiate_quick_test(self, custom_root):
        _save()
        from backend.ops.bench import _instantiate_benchmark
        bench = _instantiate_benchmark("My Company Eval", MagicMock(), MagicMock(), quick_test=True)
        assert bench.quick_test is True

    def test_unknown_still_raises(self, custom_root):
        from backend.ops.bench import _instantiate_benchmark
        with pytest.raises(ValueError, match="Unknown benchmark"):
            _instantiate_benchmark("Never Heard Of It", MagicMock(), MagicMock())

    def test_builtin_not_shadowed(self, custom_root):
        from backend.ops.custom import ValidationError
        with pytest.raises(ValidationError):
            _save(name="HumanEval")

    def test_load_dataset_auto_ids_and_quick_test(self, custom_root):
        _save()
        from backend.benchmarks.custom import CustomBenchmark
        full = CustomBenchmark(MagicMock(), MagicMock(), quick_test=False, slug="my-company-eval")
        ds = full.load_dataset()
        assert len(ds) == 4
        assert ds[0]["task_id"] == "q1"  # provided task_id kept
        assert ds[1]["task_id"] == "my-company-eval/1"  # missing ones auto-assigned
        quick = CustomBenchmark(MagicMock(), MagicMock(), quick_test=True, slug="my-company-eval")
        assert len(quick.load_dataset()) == 4  # 4 samples — quick_test caps at min(5, n)

    def test_quick_test_caps_at_five(self, custom_root):
        _save(samples=[{"prompt": f"q{i}", "type": "exact", "answer": str(i)}
                       for i in range(7)])
        from backend.benchmarks.custom import CustomBenchmark
        quick = CustomBenchmark(MagicMock(), MagicMock(), quick_test=True, slug="my-company-eval")
        assert len(quick.load_dataset()) == 5

    def test_load_dataset_requires_slug(self, custom_root):
        from backend.benchmarks.custom import CustomBenchmark
        with pytest.raises(ValueError):
            CustomBenchmark(MagicMock(), MagicMock()).load_dataset()

    def test_load_dataset_missing_slug_raises_filenotfound(self, custom_root):
        from backend.benchmarks.custom import CustomBenchmark
        with pytest.raises(FileNotFoundError):
            CustomBenchmark(MagicMock(), MagicMock(), slug="gone-bench").load_dataset()


class TestScoringPassthrough:
    async def _evaluate(self, sample, response_text):
        from backend.benchmarks.custom import CustomBenchmark
        client = MagicMock()
        client.generate_completion = AsyncMock(return_value={
            "raw_response": response_text,
            "answer_content": response_text,
            "elapsed_time": 1.0, "ttft": 0.2, "tps": 10.0,
            "prompt_tokens": 10, "response_tokens": 5, "thinking_tokens": 0,
        })
        bench = CustomBenchmark(MagicMock(), client, slug="my-company-eval")
        return await bench.evaluate_sample(sample, {"max_completion_tokens": 64}, "test-model")

    async def test_correct_mcq_passes(self):
        result = await self._evaluate(
            {"task_id": "q1", "prompt": "pick", "type": "mcq", "answer": "B",
             "valid_letters": ["A", "B"]},
            "The answer is B.")
        assert result["correct"] is True
        assert result["scoring_details"]["category"] == "Custom"

    async def test_hedged_mcq_fails(self):
        result = await self._evaluate(
            {"task_id": "q1", "prompt": "pick", "type": "mcq", "answer": "B",
             "valid_letters": ["A", "B"]},
            "Mostly B, but honestly A could work too.")
        assert result["correct"] is False
        assert "hedging" in (result["error_message"] or "")

    async def test_empty_response_fails(self):
        result = await self._evaluate(
            {"prompt": "pick", "type": "mcq", "answer": "B", "valid_letters": ["A", "B"]},
            "")
        assert result["correct"] is False
        assert result["error_message"] == "Empty response"

    async def test_sample_category_preserved(self):
        result = await self._evaluate(
            {"prompt": "17*3", "type": "exact", "answer": "51", "match": "numeric",
             "category": "Math"},
            "The result is 51")
        assert result["correct"] is True
        assert result["scoring_details"]["category"] == "Math"
        assert result["scoring_details"]["type"] == "exact"

    async def test_constraint_failure(self):
        result = await self._evaluate(
            {"prompt": "haiku", "type": "constraint",
             "constraints": [{"rule": "contains", "text": "silicon"}]},
            "chips of light, dancing in the dark")
        assert result["correct"] is False

    async def test_free_form_keyword(self):
        result = await self._evaluate(
            {"prompt": "explain", "type": "free_form", "answer": "latency, cache"},
            "Cache misses raise latency.")
        assert result["correct"] is True


@pytest.fixture
async def client():
    from httpx import AsyncClient, ASGITransport
    from backend.main import app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
        yield c


class TestAPI:
    async def test_create_list_validate_delete_lifecycle(self, custom_root, client):
        from backend.ops.custom import list_custom_benchmarks

        resp = await client.post("/api/custom-benchmarks", json=_doc())
        assert resp.status_code == 201
        assert resp.json()["status"] == "created"

        # Visible in the dedicated listing ...
        listing = await client.get("/api/custom-benchmarks")
        assert listing.status_code == 200
        assert any(m["slug"] == "my-company-eval" for m in listing.json()["benchmarks"])

        # ... and merged into /api/benchmarks with the additive custom flag.
        benches = await client.get("/api/benchmarks")
        custom_entries = [b for b in benches.json()["benchmarks"] if b.get("custom")]
        assert len(custom_entries) == 1
        entry = custom_entries[0]
        for key in ("label", "name", "category", "docker", "docker_partial", "samples", "short"):
            assert key in entry
        assert entry["name"] == "My Company Eval"
        assert entry["docker"] is False

        # Full document endpoint
        got = await client.get("/api/custom-benchmarks/my-company-eval")
        assert got.status_code == 200
        assert got.json()["slug"] == "my-company-eval"

        # PUT update keeps the URL slug
        upd = await client.put("/api/custom-benchmarks/my-company-eval",
                               json=_doc(name="My Company Eval", description="updated"))
        assert upd.status_code == 200
        assert upd.json()["status"] == "updated"
        assert upd.json()["benchmark"]["description"] == "updated"
        assert len(list_custom_benchmarks()) == 1  # no stray second file

        # DELETE then gone
        deleted = await client.delete("/api/custom-benchmarks/my-company-eval")
        assert deleted.status_code == 200
        assert (await client.get("/api/custom-benchmarks/my-company-eval")).status_code == 404
        assert (await client.delete("/api/custom-benchmarks/my-company-eval")).status_code == 404

    async def test_validate_writes_nothing(self, custom_root, client):
        resp = await client.post("/api/custom-benchmarks/validate", json=_doc())
        assert resp.status_code == 200
        body = resp.json()
        assert body == {"ok": True, "errors": [], "samples": 4}
        assert list(custom_root.glob("*.json")) == []

    async def test_create_invalid_400_with_all_errors(self, custom_root, client):
        bad = _doc(name="Broken Bench", samples=[
            {"type": "mcq", "answer": "A"},                        # missing prompt
            {"type": "poetry", "prompt": "x"},                     # unknown type
        ])
        resp = await client.post("/api/custom-benchmarks", json=bad)
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        errors = detail.get("errors")
        assert isinstance(errors, list) and len(errors) >= 2
        assert any("sample 0" in e and "'prompt' is required" in e for e in errors)
        assert any("sample 1" in e and "unknown type 'poetry'" in e for e in errors)
        assert list(custom_root.glob("*.json")) == []

    async def test_create_reserved_name_400(self, custom_root, client):
        resp = await client.post("/api/custom-benchmarks", json=_doc(name="HellaSWAG"))
        assert resp.status_code == 400
        assert any("collides" in e for e in resp.json()["detail"]["errors"])

    async def test_unknown_slug_404(self, custom_root, client):
        assert (await client.get("/api/custom-benchmarks/missing-slug")).status_code == 404
        assert (await client.put("/api/custom-benchmarks/missing-slug",
                                 json=_doc(name="x"))).status_code == 404
        assert (await client.delete("/api/custom-benchmarks/missing-slug")).status_code == 404

    async def test_readiness_empty_for_custom(self, custom_root, client):
        _save()
        from backend.ops.datasets import check_benchmark_readiness
        assert check_benchmark_readiness("My Company Eval") == []
