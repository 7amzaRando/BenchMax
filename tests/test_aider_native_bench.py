"""Unit tests for the integrated Aider-native benchmark (no Docker needed)."""

import json
from pathlib import Path

import pytest

from backend.benchmarks.aider_native import AiderNativeBenchmark
from backend.sandbox import aider_native_runner as R
from backend.sandbox.safe_executor import SandboxUnavailableError


class TestHelpers:
    def test_container_base_url_maps_loopback(self):
        assert R.container_base_url("http://127.0.0.1:1234/v1") == "http://host.docker.internal:1234/v1"
        assert R.container_base_url("http://localhost:1234/v1") == "http://host.docker.internal:1234/v1"

    def test_container_base_url_leaves_other_hosts(self):
        assert R.container_base_url("http://10.0.0.5:1234/v1") == "http://10.0.0.5:1234/v1"

    def test_model_endpoint_maps_loopback_to_the_host_gateway(self):
        assert R.model_endpoint("http://127.0.0.1:1234/v1") == ("host.docker.internal", 1234)
        assert R.model_endpoint("http://localhost:8080/v1") == ("host.docker.internal", 8080)
        assert R.model_endpoint("http://10.0.0.5:1234/v1") == ("10.0.0.5", 1234)

    def test_sidecar_base_url_keeps_scheme_path_and_port(self):
        assert R.sidecar_base_url("http://127.0.0.1:1234/v1", "sc") == "http://sc:1234/v1"
        assert R.sidecar_base_url("https://10.0.0.5/v1", "sc") == "https://sc:443/v1"

    def test_aider_model_name(self):
        assert R.aider_model_name("ornith-1.5-9b") == "openai/ornith-1.5-9b"
        assert R.aider_model_name("google/gemma-4") == "openai/google/gemma-4"
        assert R.aider_model_name("openai/x") == "openai/x"


class TestExercises:
    def _tree(self, tmp_path):
        for lang, names in (("python", ["b", "a"]), ("rust", ["c"])):
            for n in names:
                (tmp_path / lang / "exercises" / "practice" / n).mkdir(parents=True)
        return tmp_path

    def test_full_enumeration(self, tmp_path, monkeypatch):
        monkeypatch.setattr(R, "POLYGLOT_DIR", self._tree(tmp_path))
        ids = [s["task_id"] for s in R.list_exercises()]
        assert ids == ["python/a", "python/b", "rust/c"]

    def test_quick_test_takes_one_per_language(self, tmp_path, monkeypatch):
        monkeypatch.setattr(R, "POLYGLOT_DIR", self._tree(tmp_path))
        ids = [s["task_id"] for s in R.list_exercises(quick_test=True)]
        assert ids == ["python/a", "rust/c"]

    def test_missing_checkout_is_a_clear_error(self, tmp_path, monkeypatch):
        monkeypatch.setattr(R, "POLYGLOT_DIR", tmp_path / "nope")
        with pytest.raises(RuntimeError, match="aider_native.py setup"):
            R.list_exercises()

    def test_benchmark_load_dataset_uses_runner(self, tmp_path, monkeypatch):
        monkeypatch.setattr(R, "POLYGLOT_DIR", self._tree(tmp_path))
        bench = AiderNativeBenchmark(db=None, client=None, quick_test=True)
        assert [s["task_id"] for s in bench.load_dataset()] == ["python/a", "rust/c"]


class TestSettings:
    def test_yaml_contains_cap_and_temperature(self, tmp_path):
        p = tmp_path / "s.yml"
        R._write_model_settings(p, 16384, 0.2)
        text = p.read_text()
        assert "name: aider/extra_params" in text
        assert "max_tokens: 16384" in text
        assert "temperature: 0.2" in text

    def test_yaml_omits_absent_values(self, tmp_path):
        p = tmp_path / "s.yml"
        R._write_model_settings(p, None, None)
        text = p.read_text()
        assert "max_tokens" not in text
        assert "extra_params: {}" in text


def test_registered_fetch_script_exists():
    from backend.config import DATASETS
    path, script = DATASETS["Aider Polyglot (Native)"]
    assert path == ".aider-bench/polyglot-benchmark"
    assert script and (Path(__file__).resolve().parents[1] / script).exists()


class TestNativeReadiness:
    def test_missing_native_image_is_blocking(self, monkeypatch):
        from backend.ops import datasets
        from backend.sandbox import aider_native_runner
        monkeypatch.setattr(datasets, "_docker_daemon_running", lambda: True)
        monkeypatch.setattr(aider_native_runner, "image_available", lambda: False)
        issues = datasets.check_benchmark_readiness("Aider Polyglot (Native)", quick_test=True)
        assert issues and issues[0]["severity"] == "blocking"
        assert "aider_native.py build" in issues[0]["message"]

    def test_native_image_present_is_ready(self, monkeypatch):
        from backend.ops import datasets
        from backend.sandbox import aider_native_runner
        monkeypatch.setattr(datasets, "_docker_daemon_running", lambda: True)
        monkeypatch.setattr(aider_native_runner, "image_available", lambda: True)
        assert datasets.check_benchmark_readiness("Aider Polyglot (Native)", quick_test=True) == []


class TestResultReading:
    def test_final_code_reads_solution_files(self, tmp_path):
        (tmp_path / ".meta").mkdir()
        (tmp_path / ".meta" / "config.json").write_text(
            json.dumps({"files": {"solution": ["a.py"]}}))
        (tmp_path / "a.py").write_text("print(1)\n")
        assert "print(1)" in R._final_code(tmp_path)

    def test_read_results_handles_bad_json(self, tmp_path):
        (tmp_path / ".aider.results.json").write_text("{bad")
        assert R._read_results(tmp_path) == {}


class TestDockerPreflight:
    def test_unavailable_docker_raises(self, monkeypatch):
        from backend.sandbox import docker_executor
        monkeypatch.setattr(docker_executor, "is_docker_available_cached", lambda: False)
        with pytest.raises(SandboxUnavailableError, match="Docker daemon"):
            R.run_exercise({"language": "python", "exercise": "x"}, {}, "m")

    def test_missing_image_raises_with_build_hint(self, monkeypatch):
        from backend.sandbox import docker_executor
        monkeypatch.setattr(docker_executor, "is_docker_available_cached", lambda: True)
        monkeypatch.setattr(R, "image_available", lambda: False)
        with pytest.raises(SandboxUnavailableError, match="aider_native.py build"):
            R.run_exercise({"language": "python", "exercise": "x"}, {}, "m")


class TestRunExercise:
    def test_parses_upstream_results(self, tmp_path, monkeypatch):
        from backend.sandbox import docker_executor

        poly = tmp_path / "poly"
        ex = poly / "python" / "exercises" / "practice" / "x"
        (ex / ".meta").mkdir(parents=True)
        (ex / ".meta" / "config.json").write_text(
            json.dumps({"files": {"solution": ["x.py"]}}))
        (ex / "x.py").write_text("stub")
        monkeypatch.setattr(R, "POLYGLOT_DIR", poly)
        monkeypatch.setattr(R, "AIDER_DIR", tmp_path / "aider")
        monkeypatch.setattr(docker_executor, "is_docker_available_cached", lambda: True)
        monkeypatch.setattr(R, "image_available", lambda: True)

        seen = {}

        class _Side:
            network = "benchmax_test_net"
            name = "benchmax_test_sidecar"

        from contextlib import contextmanager

        @contextmanager
        def fake_egress(prefix, *, image, sidecar_args, env=None):
            seen["sidecar_args"] = sidecar_args
            yield _Side()

        monkeypatch.setattr(docker_executor, "egress_sidecar", fake_egress)

        class Done:
            returncode = 0
            stdout = "NATIVE_RESULT {}"
            stderr = ""

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            work = next(Path(cmd[i + 1].split(":/work")[0]) for i, a in enumerate(cmd)
                        if a == "-v" and str(cmd[i + 1]).endswith(":/work"))
            seen["settings"] = (work / "_model_settings.yml").read_text()
            testdir = work / "python" / "exercises" / "practice" / "x"
            (testdir / "x.py").write_text("final code")
            (testdir / ".aider.results.json").write_text(json.dumps({
                "tests_outcomes": [False, True], "duration": 2.0,
                "completion_tokens": 10, "prompt_tokens": 5, "cost": 0.0,
                "reasoning_tokens": 4,
            }))
            return Done()

        monkeypatch.setattr(R.subprocess, "run", fake_run)
        r = R.run_exercise({"language": "python", "exercise": "x"},
                           {"max_completion_tokens": 1000, "temperature": 0.0}, "m")

        assert r["correct"] is True
        assert r["tests_outcomes"] == [False, True]
        assert "final code" in r["final_code"]
        assert r["tps"] == 5.0
        assert r["reasoning_tokens"] == 4
        assert "max_tokens: 1000" in seen["settings"]
        joined = " ".join(seen["cmd"])
        # The harness itself gets no route to the host: internal network only,
        # and the model URL points at the forwarding sidecar.
        assert "--network benchmax_test_net" in joined
        assert "--add-host" not in joined
        assert "OPENAI_API_BASE=http://benchmax_test_sidecar:1234/v1" in joined
        assert "--user 0:0" in joined
        # One sidecar: public-only proxy for dependency downloads plus a
        # forwarder for the configured model endpoint. Parse the args with the
        # sidecar's own parser so a flag rename cannot silently regress (the
        # sidecar then dies at startup and every sample fails 20s later).
        from backend.sandbox import net_sidecar
        parsed = net_sidecar._build_parser().parse_args(seen["sidecar_args"])
        assert parsed.mode == "http-proxy"
        assert parsed.port == 8888
        assert parsed.forward_listen == 1234
        assert parsed.forward_target_host == "host.docker.internal"
        assert parsed.forward_target_port == 1234
        assert "HTTP_PROXY=http://benchmax_test_sidecar:8888" in joined
        assert "CARGO_HTTP_PROXY=http://benchmax_test_sidecar:8888" in joined
        assert "-Dhttps.proxyPort=8888" in joined


class TestReasoningSplit:
    """The native path must split reasoning out of Aider's completion total."""

    def _run(self, monkeypatch, reasoning):
        from backend.ops.bench import _run_async

        bench = AiderNativeBenchmark(db=None, client=None)
        monkeypatch.setattr(R, "run_exercise", lambda *a, **k: {
            "tests_outcomes": [True], "correct": True, "error": None,
            "duration": 1.0, "prompt_tokens": 100, "completion_tokens": 50,
            "reasoning_tokens": reasoning, "cost": 0.0, "tps": 50.0,
            "final_code": "code",
        })
        return _run_async(bench.evaluate_sample(
            {"task_id": "python/x", "language": "python", "exercise": "x"}, {}, "m"))

    def test_thinking_split_from_completion_total(self, monkeypatch):
        res = self._run(monkeypatch, reasoning=30)
        assert res["thinking_tokens"] == 30
        assert res["response_tokens"] == 20
        # Totals are unchanged by the split.
        assert res["thinking_tokens"] + res["response_tokens"] == 50

    def test_reasoning_clamped_to_completion(self, monkeypatch):
        res = self._run(monkeypatch, reasoning=80)  # broken backend over-report
        assert res["thinking_tokens"] == 50
        assert res["response_tokens"] == 0
