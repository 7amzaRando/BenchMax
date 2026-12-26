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
        assert "top_p: 0.95" in text
        assert "top_k: 40" in text
        assert "min_p: 0.0" in text
        assert "presence_penalty: 0.0" in text
        assert "frequency_penalty: 0.0" in text
        assert "repeat_penalty: 1.0" in text
        assert "chat_template_kwargs:" in text
        assert "enable_thinking: true" in text

    def test_yaml_omits_absent_max_tokens_but_sends_target_sampling(self, tmp_path):
        p = tmp_path / "s.yml"
        R._write_model_settings(p, None, None)
        text = p.read_text()
        assert "max_tokens" not in text
        assert "temperature: 1.0" in text
        assert "top_p: 0.95" in text
        assert "top_k: 40" in text
        assert "min_p: 0.0" in text
        assert "presence_penalty: 0.0" in text
        assert "frequency_penalty: 0.0" in text
        assert "repeat_penalty: 1.0" in text
        assert "enable_thinking: true" in text

    def test_metadata_file_sets_max_input_tokens_for_aider_model(self, tmp_path):
        p = tmp_path / "meta.json"
        R._write_model_metadata(p, "minicpm5-15b-a2.5b", 131072)
        data = json.loads(p.read_text())
        assert data == {"openai/minicpm5-15b-a2.5b": {"max_input_tokens": 131072}}

    def test_parse_loaded_context(self):
        payload = {"data": [
            {"id": "other", "state": "loaded", "loaded_context_length": 4096},
            {"id": "m", "state": "not-loaded", "loaded_context_length": None},
            {"id": "m", "state": "loaded", "loaded_context_length": 165632},
        ]}
        assert R.parse_loaded_context(payload, "m") == 165632
        assert R.parse_loaded_context({"data": []}, "m") is None

    def test_parse_loaded_context_strips_openai_prefix_variants(self):
        payload = {"data": [{"id": "m", "loaded_context_length": 32768}]}
        assert R.parse_loaded_context(payload, "openai/m") == 32768
        assert R.parse_loaded_context(payload, "openai/other") is None

    def test_max_chat_history_tokens_matches_aider_formula(self):
        assert R.max_chat_history_tokens(0) == 1024
        assert R.max_chat_history_tokens(16384) == 1024
        assert R.max_chat_history_tokens(65536) == 4096
        assert R.max_chat_history_tokens(131072) == 8192
        assert R.max_chat_history_tokens(524288) == 8192

    def test_driver_registers_model_settings_before_run(self):
        # run_test_real() bypasses benchmark.main(), so the driver itself must
        # register the YAML or max_tokens/sampling never reach the model.
        driver = R._DRIVER
        register_at = driver.index("aider_models.register_models([settings])")
        run_at = driver.index("benchmark.run_test_real(")
        assert register_at < run_at

    def test_driver_registers_model_metadata_before_run(self):
        driver = R._DRIVER
        metadata_at = driver.index("aider_models.register_litellm_models([metadata])")
        run_at = driver.index("benchmark.run_test_real(")
        assert metadata_at < run_at
        # The driver installs the wrappers before running as well.
        assert driver.index("instrument.install(") < run_at
        assert driver.index("instrument.wait_for_summaries()") > run_at
        assert "from aider import commands as aider_commands" in driver
        assert "instrument.install(aider_models, base_coder, ChatSummary, aider_commands," in driver
        assert "history_budget=history_budget" in driver

    def test_driver_applies_request_timeout_before_run(self):
        driver = R._DRIVER
        settime_at = driver.index("aider_models.request_timeout = request_timeout")
        run_at = driver.index("benchmark.run_test_real(")
        assert settime_at < run_at


class TestCallAccounting:
    def _install(self):
        ns = {}
        exec(compile(R._AIDER_NATIVE_INSTRUMENT, "instrument.py", "exec"), ns)
        return ns

    def test_counts_coding_and_summarizer_calls_separately(self):
        from types import SimpleNamespace

        ns = self._install()

        class FakeModel:
            def send_completion(self, *args, **kwargs):
                return "hash", "response"

        class FakeCoder:
            def calculate_and_show_tokens_and_cost(self, messages, completion=None):
                return "calc"

        class FakeChatSummary:
            def __init__(self, model):
                self.model = model

            def summarize_all(self, messages):
                # Two sends stand in for a retry loop inside summarize_all.
                self.model.send_completion(messages=messages)
                self.model.send_completion(messages=messages)
                return []

        ns["install"](SimpleNamespace(Model=FakeModel),
                      SimpleNamespace(Coder=FakeCoder), FakeChatSummary)
        model = FakeModel()
        model.send_completion(messages=[{"role": "user", "content": "code"}])
        FakeChatSummary(model).summarize_all([{"role": "user", "content": "hist"}])
        model.send_completion(messages=[{"role": "user", "content": "code2"}])
        completion = SimpleNamespace(
            usage=SimpleNamespace(completion_tokens_details={"reasoning_tokens": 7}))
        FakeCoder().calculate_and_show_tokens_and_cost([], completion)

        assert ns["snapshot"]() == {
            "coding_calls": 2,
            "summarizer_calls": 2,
            "total_calls": 4,
            "reasoning_tokens": 7,
            "reflections_lint": 0,
            "reflections_malformed": 0,
            "reflections_other": 0,
            "reflection_other_samples": [],
            "lint_enabled": True,
        }

    def test_summarizer_flag_resets_after_error(self):
        from types import SimpleNamespace

        ns = self._install()

        class FakeModel:
            def send_completion(self, *args, **kwargs):
                return "hash", "response"

        class FakeCoder:
            def calculate_and_show_tokens_and_cost(self, messages, completion=None):
                return "calc"

        class FailingChatSummary:
            def __init__(self, model):
                self.model = model

            def summarize_all(self, messages):
                raise ValueError("summarization failed")

        ns["install"](SimpleNamespace(Model=FakeModel),
                      SimpleNamespace(Coder=FakeCoder), FailingChatSummary)
        model = FakeModel()
        try:
            FailingChatSummary(model).summarize_all([])
        except ValueError:
            pass
        model.send_completion(messages=[{"role": "user", "content": "code"}])
        assert ns["snapshot"]()["coding_calls"] == 1
        assert ns["snapshot"]()["summarizer_calls"] == 0


class TestCommandOutputCap:
    def _install(self):
        ns = {}
        exec(compile(R._AIDER_NATIVE_INSTRUMENT, "instrument.py", "exec"), ns)
        return ns

    def _fakes(self):
        from types import SimpleNamespace

        class FakeModel:
            def send_completion(self, *args, **kwargs):
                return None

        class FakeCoder:
            def calculate_and_show_tokens_and_cost(self, messages, completion=None):
                return None

        class FakeChatSummary:
            def summarize_all(self, messages):
                return []

        return (SimpleNamespace(Model=FakeModel), SimpleNamespace(Coder=FakeCoder),
                FakeChatSummary)

    def test_trims_runaway_output_and_keeps_head_and_tail(self):
        ns = self._install()
        output = "HEAD" + ("x" * 50000) + "TAIL"
        fake_commands = type("C", (), {"run_cmd": staticmethod(lambda *a, **k: (1, output))})
        ns["install"](*self._fakes(), fake_commands)
        status, trimmed = fake_commands.run_cmd("pytest")
        assert status == 1
        assert ns["COMMAND_OUTPUT_LIMIT"] < len(output)
        assert 0 < len(trimmed) <= ns["COMMAND_OUTPUT_LIMIT"] + 80
        assert trimmed.startswith("HEAD")
        assert trimmed.endswith("TAIL")
        assert "chars omitted" in trimmed

    def test_short_output_unchanged(self):
        ns = self._install()
        fake_commands = type("C", (), {"run_cmd": staticmethod(lambda *a, **k: (0, "small output"))})
        ns["install"](*self._fakes(), fake_commands)
        assert fake_commands.run_cmd("pytest") == (0, "small output")


class TestModelSettingsAppliedDocker:
    """Regression: the vendored Aider registration path applies the YAML.

    Runs inside the real benchmax-aider-bench image so the actual aider
    package, Model.MODEL_SETTINGS merge and send_completion kwargs are
    exercised (a host-only mock cannot see the unregistered settings bug).
    """

    _PROBE = r"""
import json, os, sys
from types import SimpleNamespace
sys.path.insert(0, "/work")
sys.path.insert(0, "/aider/benchmark")
os.chdir("/aider/benchmark")
import benchmark  # noqa: F401
import _aider_native_instrument as instrument
from aider import models as aider_models
from aider.coders import base_coder
from aider.history import ChatSummary

settings = sys.argv[1]
metadata = sys.argv[2]
assert aider_models.register_models([settings]) == [settings]
assert aider_models.register_litellm_models([metadata]) == [metadata]
aider_models.request_timeout = 3600
m = aider_models.Model("openai/minicpm5-15b-a2.5b")
seen = {}
def fake_completion(**kwargs):
    seen.update(kwargs)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="summary text"))],
        usage=SimpleNamespace(completion_tokens_details=None),
    )
aider_models.litellm.completion = fake_completion
instrument.install(aider_models, base_coder, ChatSummary)
m.send_completion(messages=[{"role": "user", "content": "hi"}],
                  functions=None, stream=False, temperature=None)
ChatSummary([m], max_tokens=1024).summarize_all(
    [{"role": "user", "content": "history"}])
print("MAXCHAT=" + json.dumps(m.max_chat_history_tokens))
print("INFO=" + json.dumps(m.info, default=str, sort_keys=True))
print("EXTRA=" + json.dumps(m.extra_params, sort_keys=True))
wire_keys = ("max_tokens", "temperature", "top_p", "top_k", "min_p",
             "presence_penalty", "frequency_penalty", "repeat_penalty",
             "chat_template_kwargs", "timeout")
print("SENT=" + json.dumps({k: seen.get(k) for k in wire_keys}, sort_keys=True))
print("STATS=" + json.dumps(instrument.snapshot(), sort_keys=True))
"""

    def _aider_image_available(self):
        import subprocess
        try:
            return subprocess.run(
                ["docker", "image", "inspect", "benchmax-aider-bench:latest"],
                capture_output=True, timeout=10).returncode == 0
        except Exception:
            return False

    @pytest.mark.docker
    def test_registered_settings_reach_request_kwargs(self, tmp_path):
        import subprocess
        if not self._aider_image_available():
            pytest.skip("benchmax-aider-bench Docker image not built")
        R._write_model_settings(tmp_path / "settings.yml", 20480, 0.2)
        R._write_model_metadata(tmp_path / "meta.json", "minicpm5-15b-a2.5b", 131072)
        (tmp_path / "_aider_native_instrument.py").write_text(
            R._AIDER_NATIVE_INSTRUMENT, encoding="utf-8")
        probe = tmp_path / "probe.py"
        probe.write_text(self._PROBE, encoding="utf-8")
        r = subprocess.run(
            ["docker", "run", "--rm", "--user", "0:0", "--cap-drop", "ALL",
             "--security-opt", "no-new-privileges",
             "-v", f"{tmp_path}:/work:ro", R.AIDER_NATIVE_IMAGE,
             "python", "/work/probe.py", "/work/settings.yml", "/work/meta.json"],
            capture_output=True, text=True, timeout=180, encoding="utf-8",
            errors="replace")
        assert r.returncode == 0, r.stderr[-1000:]
        lines = {ln.split("=", 1)[0]: json.loads(ln.split("=", 1)[1])
                 for ln in r.stdout.splitlines() if "=" in ln}
        expected = {
            "max_tokens": 20480,
            "temperature": 0.2,
            "top_p": 0.95,
            "top_k": 40,
            "min_p": 0.0,
            "presence_penalty": 0.0,
            "frequency_penalty": 0.0,
            "repeat_penalty": 1.0,
            "chat_template_kwargs": {"enable_thinking": True},
        }
        assert lines["MAXCHAT"] == 8192
        assert lines["INFO"]["max_input_tokens"] == 131072
        assert lines["EXTRA"] == expected
        assert lines["SENT"] == {**expected, "timeout": 3600}
        assert lines["STATS"] == {
            "coding_calls": 1,
            "summarizer_calls": 1,
            "total_calls": 2,
            "reasoning_tokens": 0,
        }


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
    def _run(self, tmp_path, monkeypatch, params, timeout=None, loaded_context=165632):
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
        monkeypatch.setattr(R, "fetch_loaded_context", lambda *a, **k: loaded_context)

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
            seen["timeout"] = kw.get("timeout")
            work = next(Path(cmd[i + 1].split(":/work")[0]) for i, a in enumerate(cmd)
                        if a == "-v" and str(cmd[i + 1]).endswith(":/work"))
            seen["settings"] = (work / "_model_settings.yml").read_text()
            meta_path = work / "_model_metadata.json"
            if meta_path.exists():
                seen["metadata"] = meta_path.read_text()
            seen["instrument"] = (work / "_aider_native_instrument.py").read_text()
            testdir = work / "python" / "exercises" / "practice" / "x"
            (testdir / "x.py").write_text("final code")
            (testdir / ".aider.results.json").write_text(json.dumps({
                "tests_outcomes": [False, True], "duration": 2.0,
                "completion_tokens": 10, "prompt_tokens": 5, "cost": 0.0,
                "reasoning_tokens": 4,
                "coding_calls": 3, "summarizer_calls": 1,
            }))
            return Done()

        monkeypatch.setattr(R.subprocess, "run", fake_run)
        kwargs = {"timeout": timeout} if timeout is not None else {}
        r = R.run_exercise({"language": "python", "exercise": "x"},
                           params, "m", **kwargs)
        return r, seen

    def test_parses_upstream_results(self, tmp_path, monkeypatch):
        r, seen = self._run(
            tmp_path, monkeypatch,
            {"max_completion_tokens": 1000, "temperature": 0.0})

        assert r["correct"] is True
        assert r["tests_outcomes"] == [False, True]
        assert "final code" in r["final_code"]
        assert r["tps"] == 5.0
        assert r["reasoning_tokens"] == 4
        assert r["coding_calls"] == 3
        assert r["summarizer_calls"] == 1
        assert r["total_calls"] == 4
        assert r["model_max_input_tokens"] == 165632
        assert r["max_chat_history_tokens"] == R.DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS
        assert r["sampling"]["temperature"] == 0.0
        assert json.loads(seen["metadata"]) == {
            "openai/m": {"max_input_tokens": 165632},
        }
        assert "class Fake" not in seen["instrument"]
        assert "max_tokens: 1000" in seen["settings"]
        assert "/work/_model_metadata.json" in seen["cmd"][-1]
        assert "def install(" in seen["instrument"]
        assert seen["timeout"] == 1200.0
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

    def test_stream_timeout_wired_to_request_and_container_timeout(
            self, tmp_path, monkeypatch):
        r, seen = self._run(
            tmp_path, monkeypatch,
            {"max_completion_tokens": 1000, "stream_timeout": 3600})

        assert r["correct"] is True
        # Aider gets the Run-tab timeout as its per-request cap, and the outer
        # container timeout scales with the number of tries so it cannot kill
        # the exercise first.
        assert "/work/_model_settings.yml 0 3600.0" in seen["cmd"][-1]
        assert seen["timeout"] == 10800.0

    def test_stream_timeout_clamped_and_explicit_timeout_honored(
            self, tmp_path, monkeypatch):
        _, seen = self._run(
            tmp_path, monkeypatch,
            {"stream_timeout": 99999}, timeout=50.0)

        assert "/work/_model_settings.yml 0 3600.0" in seen["cmd"][-1]
        assert seen["timeout"] == 50.0

    def test_context_length_fallback_when_lm_studio_lookup_fails(
            self, tmp_path, monkeypatch):
        r, seen = self._run(
            tmp_path, monkeypatch,
            {"context_length": 65536}, loaded_context=None)

        assert json.loads(seen["metadata"]) == {
            "openai/m": {"max_input_tokens": 65536},
        }
        assert r["model_max_input_tokens"] == 65536
        assert r["max_chat_history_tokens"] == R.DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS
        assert "/work/_model_metadata.json" in seen["cmd"][-1]

    def test_no_metadata_arg_when_no_context_known(self, tmp_path, monkeypatch):
        r, seen = self._run(tmp_path, monkeypatch, {}, loaded_context=None)

        assert "metadata" not in seen
        assert r["model_max_input_tokens"] == 0
        assert r["max_chat_history_tokens"] == R.DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS


class TestReasoningSplit:
    """The native path must split reasoning out of Aider's completion total."""

    def _run(self, monkeypatch, reasoning, **extra):
        from backend.ops.bench import _run_async

        bench = AiderNativeBenchmark(db=None, client=None)
        payload = {
            "tests_outcomes": [True], "correct": True, "error": None,
            "duration": 1.0, "prompt_tokens": 100, "completion_tokens": 50,
            "reasoning_tokens": reasoning, "cost": 0.0, "tps": 50.0,
            "final_code": "code",
        }
        payload.update(extra)
        monkeypatch.setattr(R, "run_exercise", lambda *a, **k: payload)
        return _run_async(bench.evaluate_sample(
            {"task_id": "python/x", "language": "python", "exercise": "x"}, {}, "m"))

    def test_thinking_split_from_completion_total(self, monkeypatch):
        res = self._run(monkeypatch, reasoning=30)
        assert res["thinking_tokens"] == 30
        assert res["response_tokens"] == 20
        # Totals are unchanged by the split.
        assert res["thinking_tokens"] + res["response_tokens"] == 50
        # Missing call-accounting keys default to zero (old result shapes).
        assert res["scoring_details"]["coding_calls"] == 0
        assert res["scoring_details"]["summarizer_calls"] == 0
        assert res["scoring_details"]["total_calls"] == 0
        assert res["_sample_meta"]["aider_native"]["total_calls"] == 0

    def test_reasoning_clamped_to_completion(self, monkeypatch):
        res = self._run(monkeypatch, reasoning=80)  # broken backend over-report
        assert res["thinking_tokens"] == 50
        assert res["response_tokens"] == 0

    def test_call_accounting_surfaced_in_scoring_details_and_sample_meta(
            self, monkeypatch):
        res = self._run(
            monkeypatch, reasoning=10,
            coding_calls=5, summarizer_calls=2, total_calls=7,
            reflections_lint=2, reflections_malformed=1, reflections_other=0,
            reflection_other_samples=["x"],
            model_max_input_tokens=165632, max_chat_history_tokens=32768,
            sampling={"temperature": 1.0, "top_p": 0.95})
        sd = res["scoring_details"]
        assert sd["coding_calls"] == 5
        assert sd["summarizer_calls"] == 2
        assert sd["total_calls"] == 7
        assert sd["reflections_lint"] == 2
        assert sd["reflections_malformed"] == 1
        assert sd["reflections_other"] == 0
        meta = res["_sample_meta"]["aider_native"]
        assert meta == {
            "coding_calls": 5,
            "summarizer_calls": 2,
            "total_calls": 7,
            "reflections_lint": 2,
            "reflections_malformed": 1,
            "reflections_other": 0,
            "reflection_other_samples": ["x"],
            "model_max_input_tokens": 165632,
            "max_chat_history_tokens": 32768,
            "aider_auto_lint": True,
            "sampling": {"temperature": 1.0, "top_p": 0.95},
        }


class TestSamplingThreading:
    def test_vendor_best_values_thread_from_params(self):
        s = R.sampling_from_params({
            "temperature": 0.6, "top_p": 0.95, "top_k": 20,
            "presence_penalty": 0.0, "repeat_penalty": 1.0,
        })
        assert s == {
            "temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0,
            "presence_penalty": 0.0, "frequency_penalty": 0.0,
            "repeat_penalty": 1.0,
        }

    def test_absent_params_fall_back_to_harness_defaults(self):
        s = R.sampling_from_params({})
        assert s["temperature"] == R.DEFAULT_TEMPERATURE
        assert s["top_p"] == R.DEFAULT_TOP_P
        assert s["top_k"] == R.DEFAULT_TOP_K

    def test_bad_param_values_fall_back(self):
        s = R.sampling_from_params({"top_k": "nope", "temperature": None})
        assert s["top_k"] == R.DEFAULT_TOP_K
        assert s["temperature"] == R.DEFAULT_TEMPERATURE


class TestHistoryBudgetOverride:
    def test_param_override_reaches_driver_and_result(self, tmp_path, monkeypatch):
        r, seen = TestRunExercise()._run(
            tmp_path, monkeypatch,
            {"aider_max_chat_history_tokens": 16384})
        assert r["max_chat_history_tokens"] == 16384
        assert "16384" in seen["cmd"][-1]

    def test_bad_override_falls_back_to_default(self, tmp_path, monkeypatch):
        r, _ = TestRunExercise()._run(
            tmp_path, monkeypatch, {"aider_max_chat_history_tokens": "junk"})
        assert r["max_chat_history_tokens"] == (
            R.DEFAULT_AIDER_MAX_CHAT_HISTORY_TOKENS)


class TestInstrumentUnit:
    """Exec the container instrument source against fake Aider classes."""

    def _load(self):
        ns = {}
        exec(R._AIDER_NATIVE_INSTRUMENT, ns)
        return ns

    def test_classify_reflection(self):
        ns = self._load()
        classify = ns["classify_reflection"]
        assert classify("# Fix any errors below, if possible.\n...") == "lint"
        # Verbatim probe strings: upstream Aider lint reflections can be
        # preceded by a leading newline; classifier must still return "lint".
        assert (
            classify(
                "\n# Fix any errors below, if possible.\n\n"
                "## See relevant lines below marked with \u2588.\n\n"
                "circular_buffer.h:\n...\xee...\n  7\u2502names"
            )
            == "lint"
        )
        assert (
            classify(
                "\n# Fix any errors below, if possible.\n\n"
                "## See relevant line below marked with \u2588.\n\n"
                "circular_buffer.cpp:\n  1\u2588g++ -std=c++"
            )
            == "lint"
        )
        assert classify("No filename provided before ``` in file listing") == "malformed"
        assert classify("... SEARCH/REPLACE blocks failed to match!") == "malformed"
        assert classify("some other reflection text") == "other"

    def test_install_counts_reflections_and_applies_history_budget(self):
        ns = self._load()

        class FakeSummary:
            def __init__(self):
                self.max_tokens = 8192

            def summarize_all(self, messages):
                return messages

        class FakeCoder:
            def __init__(self):
                self.summarizer = FakeSummary()
                self.reflected_message = None

            def send_message(self, inp):
                self.reflected_message = None  # run_one() resets before each send
                yield "chunk"
                if inp == "lint":
                    self.reflected_message = "# Fix any errors below...\nbad.cpp:1"
                elif inp == "malformed":
                    self.reflected_message = "No filename provided before ```"
                elif inp == "other":
                    self.reflected_message = "unexpected thing happened"

            def calculate_and_show_tokens_and_cost(self, messages, completion=None):
                return None

        class FakeModel:
            def send_completion(self, *a, **k):
                return None

        import types
        models_mod = types.SimpleNamespace(Model=FakeModel)
        coder_mod = types.SimpleNamespace(Coder=FakeCoder)
        ns["install"](models_mod, coder_mod, FakeSummary, None,
                      history_budget=32768)

        coder = FakeCoder()
        assert coder.summarizer.max_tokens == 32768
        for inp in ("lint", "malformed", "other", "clean"):
            list(coder.send_message(inp))
        snap = ns["snapshot"]()
        assert snap["reflections_lint"] == 1
        assert snap["reflections_malformed"] == 1
        assert snap["reflections_other"] == 1
        assert snap["reflection_other_samples"] == ["unexpected thing happened"]
