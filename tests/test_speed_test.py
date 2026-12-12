"""Tests for WritingSpeedTestBenchmark and CodingSpeedTestBenchmark."""
from unittest.mock import AsyncMock, MagicMock

# Test imports work without LM Studio running
def test_imports():
    """Both benchmark classes can be imported without errors."""
    from backend.benchmarks.speed_test import (
        WritingSpeedTestBenchmark,
        CodingSpeedTestBenchmark,
    )
    assert WritingSpeedTestBenchmark is not None
    assert CodingSpeedTestBenchmark is not None
    # Import-only is weak: prove both classes actually load their datasets.
    assert len(WritingSpeedTestBenchmark(MagicMock(), MagicMock()).load_dataset()) > 0
    assert len(CodingSpeedTestBenchmark(MagicMock(), MagicMock()).load_dataset()) > 0


def test_dataset_structure_writing():
    """Writing speed test dataset has correct structure and 5 samples."""
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark

    # Create mock objects (no DB/client needed for load_dataset)
    db = MagicMock()
    client = MagicMock()

    bench = WritingSpeedTestBenchmark(db, client, quick_test=True)
    dataset = bench.load_dataset()

    assert len(dataset) == 5, f"Expected 5 samples, got {len(dataset)}"
    for sample in dataset:
        assert "prompt" in sample, "Missing 'prompt' field"
        assert "task_id" in sample, "Missing 'task_id' field"
        assert "category" in sample, "Missing 'category' field"
        assert isinstance(sample["prompt"], str) and len(sample["prompt"]) > 0


def test_dataset_structure_coding():
    """Coding speed test dataset has correct structure and 5 samples."""
    from backend.benchmarks.speed_test import CodingSpeedTestBenchmark

    db = MagicMock()
    client = MagicMock()

    bench = CodingSpeedTestBenchmark(db, client, quick_test=True)
    dataset = bench.load_dataset()

    assert len(dataset) == 5, f"Expected 5 samples, got {len(dataset)}"
    for sample in dataset:
        assert "prompt" in sample, "Missing 'prompt' field"
        assert "task_id" in sample, "Missing 'task_id' field"
        assert "category" in sample, "Missing 'category' field"
        assert isinstance(sample["prompt"], str) and len(sample["prompt"]) > 0


def test_writing_speed_test_evaluate_sample():
    """evaluate_sample returns correct structure with mocked client."""
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark

    db = MagicMock()
    mock_client = MagicMock()
    mock_client.generate_completion = AsyncMock(return_value={
        "raw_response": "test creative writing response",
        "answer_content": "test creative writing response",
        "thinking_tokens": 10,
        "response_tokens": 280,
        "elapsed_time": 3.5,
        "tps": 79.0,
        "ttft": 1.2,
    })

    bench = WritingSpeedTestBenchmark(db, mock_client)

    # Load a sample manually for testing
    dataset = bench.load_dataset()
    assert len(dataset) == 5
    sample = dataset[0]

    import asyncio
    result = asyncio.run(bench.evaluate_sample(sample, {}, "test-model"))

    # Verify return structure
    assert "prompt" in result
    assert "raw_response" in result
    assert "extracted_code" in result
    assert "correct" in result
    assert "error_message" in result
    assert "elapsed_time" in result
    assert "tps" in result
    assert "ttft" in result
    assert "thinking_tokens" in result
    assert "response_tokens" in result

    # Correctness comes from the answer text, not from the benchmark name.
    assert result["correct"] is True
    assert result["error_message"] is None
    assert result["extracted_code"] == ""  # No code extraction for writing


def test_coding_speed_test_evaluate_sample():
    """evaluate_sample returns correct structure with mocked client."""
    from backend.benchmarks.speed_test import CodingSpeedTestBenchmark

    db = MagicMock()
    mock_client = MagicMock()
    mock_client.generate_completion = AsyncMock(return_value={
        "raw_response": "def fibonacci(n):\n    a, b = 0, 1\n    for _ in range(n):",
        "answer_content": "def fibonacci(n):\n    a, b = 0, 1\n    for _ in range(n):",
        "thinking_tokens": 5,
        "response_tokens": 290,
        "elapsed_time": 4.1,
        "tps": 70.0,
        "ttft": 0.8,
    })

    bench = CodingSpeedTestBenchmark(db, mock_client)

    dataset = bench.load_dataset()
    assert len(dataset) == 5
    sample = dataset[0]

    import asyncio
    result = asyncio.run(bench.evaluate_sample(sample, {}, "test-model"))

    # Verify return structure
    assert "prompt" in result
    assert "raw_response" in result
    assert "extracted_code" in result
    assert "correct" in result
    assert "error_message" in result
    assert "elapsed_time" in result
    assert "tps" in result
    assert "ttft" in result
    assert "thinking_tokens" in result
    assert "response_tokens" in result

    assert result["correct"] is True


def test_thinking_only_response_scores_no_answer():
    """A reasoning model that spends the whole cap thinking is NOT correct."""
    from backend.benchmarks.scoring import NO_ANSWER_ERROR
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark

    mock_client = MagicMock()
    mock_client.generate_completion = AsyncMock(return_value={
        "raw_response": "<think>\nlong reasoning that never concludes\n</think>",
        "thinking_content": "long reasoning that never concludes",
        "answer_content": "",
        "thinking_tokens": 280,
        "response_tokens": 0,
        "elapsed_time": 3.0,
        "tps": 80.0,
        "ttft": 1.0,
    })

    bench = WritingSpeedTestBenchmark(MagicMock(), mock_client)
    sample = bench.load_dataset()[0]

    import asyncio
    result = asyncio.run(bench.evaluate_sample(sample, {}, "test-model"))

    assert result["correct"] is False
    assert result["error_message"] == NO_ANSWER_ERROR


def _capture_generation_kwargs(bench, params):
    """Run one sample and return the kwargs _generate() handed to the client."""
    captured = {}

    async def _fake_generate(**kwargs):
        captured.update(kwargs)
        return {
            "raw_response": "answer", "answer_content": "answer",
            "thinking_tokens": 0, "response_tokens": 1,
            "elapsed_time": 1.0, "tps": 1.0, "ttft": 0.1,
        }

    bench.client.generate_completion = _fake_generate
    sample = bench.load_dataset()[0]

    import asyncio
    asyncio.run(bench.evaluate_sample(sample, params, "test-model"))
    return captured


def test_speed_test_budget_adds_thinking_headroom():
    """The answer target survives on top of the run's thinking budget."""
    from backend.benchmarks.speed_test import (
        DEFAULT_THINKING_HEADROOM,
        WritingSpeedTestBenchmark,
        CodingSpeedTestBenchmark,
    )

    for cls in (WritingSpeedTestBenchmark, CodingSpeedTestBenchmark):
        bench = cls(MagicMock(), MagicMock())
        target = bench.load_dataset()[0].get("target_tokens", 300)

        kwargs = _capture_generation_kwargs(bench, {"max_completion_tokens": 8192})
        assert kwargs["max_completion_tokens"] == target + 8192

        # No configured run budget -> the documented default headroom.
        kwargs = _capture_generation_kwargs(bench, {})
        assert kwargs["max_completion_tokens"] == target + DEFAULT_THINKING_HEADROOM


def test_sample_config_records_effective_per_sample_params():
    """sample_meta records what was really sent, not the run-level defaults."""
    import json
    from backend.benchmarks.base import BaseBenchmark
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark

    bench = WritingSpeedTestBenchmark(MagicMock(), MagicMock())
    gen = {
        "raw_response": "answer", "answer_content": "answer",
        "elapsed_time": 1.0, "tps": 1.0, "ttft": 0.1,
        "request_params": {"temperature": 0.7, "max_completion_tokens": 8492},
    }
    result = bench._result("p", gen, correct=True)
    record = BaseBenchmark._result_to_record(
        1, {"task_id": "t/0"}, 0, result,
        {"temperature": 0.0, "max_completion_tokens": 8192, "quick_test": False},
    )

    cfg = json.loads(record.sample_meta_json)["sample_config"]
    assert cfg["temperature"] == 0.7            # effective, not the run default
    assert cfg["max_completion_tokens"] == 8492  # effective, not 8192
    assert cfg["quick_test"] is False           # run-level keys still filled


def test_quick_test_uses_mini_dataset():
    """quick_test=True loads mini dataset (5 samples)."""
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark, CodingSpeedTestBenchmark

    db = MagicMock()
    client = MagicMock()

    writing_bench = WritingSpeedTestBenchmark(db, client, quick_test=True)
    assert len(writing_bench.load_dataset()) == 5

    coding_bench = CodingSpeedTestBenchmark(db, client, quick_test=True)
    assert len(coding_bench.load_dataset()) == 5


def test_scoring_details_included():
    """scoring_details dict is included in evaluate_sample output."""
    from backend.benchmarks.speed_test import WritingSpeedTestBenchmark

    db = MagicMock()
    mock_client = MagicMock()
    mock_client.generate_completion = AsyncMock(return_value={
        "raw_response": "test response",
        "answer_content": "",
        "thinking_tokens": 0,
        "response_tokens": 300,
        "elapsed_time": 2.0,
        "tps": 150.0,
        "ttft": 0.5,
    })

    bench = WritingSpeedTestBenchmark(db, mock_client)
    dataset = bench.load_dataset()
    sample = dataset[0]

    import asyncio
    result = asyncio.run(bench.evaluate_sample(sample, {}, "test-model"))

    # scoring_details should be a dict with category and token info (not a JSON string)
    assert "scoring_details" in result
    details = result["scoring_details"]
    assert isinstance(details, dict)
    assert "category" in details
    assert "target_tokens" in details
    assert "max_completion_tokens" in details
    assert "generated_tokens" in details


if __name__ == "__main__":
    print("Running speed_test.py benchmark tests...")
    print()

    # Run all tests manually (no pytest needed)
    tests = [
        ("test_imports", test_imports),
        ("test_dataset_structure_writing", test_dataset_structure_writing),
        ("test_dataset_structure_coding", test_dataset_structure_coding),
        ("test_writing_speed_test_evaluate_sample", test_writing_speed_test_evaluate_sample),
        ("test_coding_speed_test_evaluate_sample", test_coding_speed_test_evaluate_sample),
        ("test_quick_test_uses_mini_dataset", test_quick_test_uses_mini_dataset),
        ("test_scoring_details_included", test_scoring_details_included),
        ("test_thinking_only_response_scores_no_answer", test_thinking_only_response_scores_no_answer),
        ("test_speed_test_budget_adds_thinking_headroom", test_speed_test_budget_adds_thinking_headroom),
        ("test_sample_config_records_effective_per_sample_params", test_sample_config_records_effective_per_sample_params),
    ]

    passed = 0
    failed = 0
    for name, test_func in tests:
        try:
            test_func()
            print(f"✓ {name}")
            passed += 1
        except Exception as e:
            print(f"✗ {name}: {e}")
            import traceback
            traceback.print_exc()
            failed += 1

    print()
    print(f"Results: {passed} passed, {failed} failed out of {len(tests)} tests")
    if failed == 0:
        print("All tests passed!")
    else:
        print("Some tests FAILED!")
        exit(1)
