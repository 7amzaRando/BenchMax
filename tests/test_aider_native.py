"""Unit tests for the Aider-native harness wrapper (no Docker needed).

Pins result parsing (upstream summarize semantics) and the container command
shape (mounts, host-gateway, model endpoint, LM Studio env).
"""

import json
from pathlib import Path

from scripts.aider_native import (
    MODEL_SETTINGS_CONTAINER_PATH,
    RunConfig,
    container_base_url,
    docker_run_command,
    format_report,
    inner_benchmark_command,
    model_settings_yaml,
    summarize_results,
)


def _write_results(run_dir: Path, lang: str, exercise: str, payload) -> None:
    d = run_dir / lang / "exercises" / "practice" / exercise
    d.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    (d / ".aider.results.json").write_text(text, encoding="utf-8")


class TestSummarize:
    def test_upstream_pass_rate_semantics(self, tmp_path):
        _write_results(tmp_path, "python", "a", {"tests_outcomes": [True]})
        _write_results(tmp_path, "go", "b", {"tests_outcomes": [False, True]})
        _write_results(tmp_path, "rust", "c", {"tests_outcomes": [False, False]})
        _write_results(tmp_path, "java", "d", "{not json")
        # an exercise dir with no results file still counts in the total
        (tmp_path / "java" / "exercises" / "practice" / "empty").mkdir(parents=True)

        s = summarize_results(tmp_path)
        assert s["total"] == 5
        assert s["completed"] == 3
        assert s["malformed"] == 1
        assert s["tries"] == 2
        assert s["passed"] == [1, 2]           # solved-on-2nd only counts for try 2
        assert s["pass_rate"] == [33.3, 66.7]
        assert s["per_language"]["python"] == {"completed": 1, "passed": 1}
        assert s["per_language"]["rust"] == {"completed": 1, "passed": 0}
        assert "java" not in s["per_language"]

    def test_exception_rows_are_failures(self, tmp_path):
        _write_results(tmp_path, "go", "x", {"exception": "boom", "tests_outcomes": []})
        s = summarize_results(tmp_path)
        assert s["completed"] == 1
        assert s["passed"] == []
        assert s["exercises"][0]["error"] == "boom"

    def test_empty_dir(self, tmp_path):
        s = summarize_results(tmp_path)
        assert s["completed"] == 0 and s["pass_rate"] == []

    def test_report_renders(self, tmp_path):
        _write_results(tmp_path, "python", "a", {"tests_outcomes": [True]})
        text = format_report(summarize_results(tmp_path))
        assert "pass_rate_1: 100.0%" in text
        assert "python" in text


class TestCommands:
    def _cfg(self, tmp_path, **kw):
        return RunConfig(model="qwen/qwen3-8b",
                         aider_dir=tmp_path / "aider",
                         polyglot_dir=tmp_path / "poly",
                         runs_dir=tmp_path / "runs", **kw)

    def test_inner_command(self, tmp_path):
        cmd = inner_benchmark_command(self._cfg(tmp_path, languages="python,rust",
                                               num_tests=3, num_ctx=32768))
        assert "benchmark.py" in cmd
        assert "--model openai/qwen/qwen3-8b" in cmd
        assert "--exercises-dir /polyglot-benchmark" in cmd
        assert "--edit-format whole" in cmd
        assert "--languages python,rust" in cmd
        assert "--num-tests 3" in cmd
        assert "--num-ctx 32768" in cmd
        assert f"--read-model-settings {MODEL_SETTINGS_CONTAINER_PATH}" in cmd
        assert "--new" in cmd

    def test_max_tokens_can_be_disabled(self, tmp_path):
        assert "--read-model-settings" not in inner_benchmark_command(
            self._cfg(tmp_path, max_tokens=0))

    def test_model_settings_yaml(self):
        assert model_settings_yaml(16384) == (
            "- name: aider/extra_params\n"
            "  extra_params:\n"
            "    max_tokens: 16384\n")

    def test_num_tests_omitted_when_negative(self, tmp_path):
        assert "--num-tests" not in inner_benchmark_command(self._cfg(tmp_path, num_tests=-1))

    def test_docker_command(self, tmp_path):
        cmd = docker_run_command(
            self._cfg(tmp_path), network="benchmax_test_net",
            base_url="http://benchmax_test_sidecar:1234/v1")
        joined = " ".join(cmd)
        assert cmd[:3] == ["docker", "run", "--rm"]
        # No route to the host: internal network + sidecar only.
        assert "--network benchmax_test_net" in joined
        assert "--add-host" not in joined
        assert "--memory 12g" in joined
        assert "OPENAI_API_BASE=http://benchmax_test_sidecar:1234/v1" in joined
        assert "OPENAI_API_KEY=dummy" in joined
        assert "AIDER_DOCKER=1" in joined
        assert "AIDER_BENCHMARK_DIR=/benchmarks" in joined
        assert ":/polyglot-benchmark:ro" in joined
        assert ":/benchmarks" in joined
        assert ":/aider" in joined
        assert cmd[-3:-1] == ["bash", "-c"]

    def test_memory_override(self, tmp_path):
        cmd = docker_run_command(self._cfg(tmp_path, memory="8g"),
                                 network="n", base_url="http://sc:1234/v1")
        assert "--memory 8g" in " ".join(cmd)


class TestContainerBaseUrl:
    def test_loopback_is_mapped_to_host_gateway(self):
        assert container_base_url("http://127.0.0.1:1234/v1") == "http://host.docker.internal:1234/v1"
        assert container_base_url("http://localhost:1234/v1") == "http://host.docker.internal:1234/v1"

    def test_non_loopback_is_unchanged(self):
        assert container_base_url("http://10.0.0.5:1234/v1") == "http://10.0.0.5:1234/v1"


class TestAutoLintOverrideSemantics:
    """BenchMax's Coder.create monkeypatch uses explicit assignment so the
    per-run aider_auto_lint value wins even if upstream passes auto_lint."""

    def test_benchmax_false_wins_when_upstream_passes_true(self):
        captured = {}

        def orig_create(main_model, edit_format, io, from_coder, summarize_from_coder, **kwargs):
            captured.update(kwargs)
            return "coder"

        def patched_create(main_model=None, edit_format=None, io=None, from_coder=None,
                           summarize_from_coder=True, **kwargs):
            kwargs["auto_lint"] = False  # BenchMax per-run value
            return orig_create(main_model, edit_format, io, from_coder, summarize_from_coder, **kwargs)

        patched_create(auto_lint=True, other_kwarg=1)
        assert captured["auto_lint"] is False
        assert captured["other_kwarg"] == 1

    def test_benchmax_true_wins_when_upstream_passes_false(self):
        captured = {}

        def orig_create(main_model, edit_format, io, from_coder, summarize_from_coder, **kwargs):
            captured.update(kwargs)
            return "coder"

        def patched_create(main_model=None, edit_format=None, io=None, from_coder=None,
                           summarize_from_coder=True, **kwargs):
            kwargs["auto_lint"] = True  # BenchMax per-run value
            return orig_create(main_model, edit_format, io, from_coder, summarize_from_coder, **kwargs)

        patched_create(auto_lint=False)
        assert captured["auto_lint"] is True
