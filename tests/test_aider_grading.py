"""Aider Polyglot grading-path regressions.

Pins the fixes for: stderr-carrying error messages (no more bare "Exit 1"),
Java no-tests failing loudly (never a silent pass), Java package-qualified
--select-class, Docker availability probes degrading on OSError, extraction
preferring the LAST fenced block, and the mini dataset shipping no pinned
JS toolchain configs (the @exercism/babel-preset-javascript that can never
load in the sandbox image).
"""

import json
import sys
from pathlib import Path

import pytest

from backend.benchmarks.aider_polyglot import AiderPolyglotBenchmark
from backend.sandbox import container_runner, docker_executor, safe_executor

REPO = Path(__file__).resolve().parents[1]
_extract = AiderPolyglotBenchmark._extract_edited_code


class TestSubprocessRunError:
    def test_stderr_tail_in_error(self, tmp_path):
        r = container_runner._subprocess_run(
            [sys.executable, "-c",
             "import sys; sys.stderr.write('boom-xyz-marker'); sys.exit(3)"],
            cwd=str(tmp_path),
        )
        assert r["success"] is False
        assert "Exit 3" in r["error"]
        assert "boom-xyz-marker" in r["error"]

    def test_success_error_is_none(self, tmp_path):
        r = container_runner._subprocess_run(
            [sys.executable, "-c", "print('ok')"], cwd=str(tmp_path),
        )
        assert r["success"] is True
        assert r["error"] is None


class TestJavaNoTestsFails:
    def test_no_test_files_is_failure(self, tmp_path):
        src = tmp_path / "src" / "main" / "java"
        src.mkdir(parents=True)
        (src / "Foo.java").write_text("public class Foo {}", encoding="utf-8")
        sample = {"source_path": "src/main/java/Foo.java",
                  "test_path": "src/test/java/FooTest.java"}
        r = container_runner._run_java_test(sample, str(tmp_path))
        assert r["success"] is False
        assert "No test files" in r["error"]

    def test_no_source_files_is_failure(self, tmp_path):
        sample = {"source_path": "src/main/java/Foo.java",
                  "test_path": "src/test/java/FooTest.java"}
        r = container_runner._run_java_test(sample, str(tmp_path))
        assert r["success"] is False
        assert "No Java source files" in r["error"]


class TestJavaFqn:
    def test_package_qualified(self, tmp_path):
        f = tmp_path / "FooTest.java"
        f.write_text(
            "package com.example;\n\nimport org.junit.jupiter.api.Test;\npublic class FooTest {}\n",
            encoding="utf-8",
        )
        assert container_runner._java_test_fqn(str(f), "FooTest") == "com.example.FooTest"

    def test_flat_layout(self, tmp_path):
        f = tmp_path / "FooTest.java"
        f.write_text("public class FooTest {}\n", encoding="utf-8")
        assert container_runner._java_test_fqn(str(f), "FooTest") == "FooTest"


class TestDockerProbe:
    def test_oserror_returns_false(self, monkeypatch):
        def boom(*args, **kwargs):
            raise OSError(1455, "pagefile too small")

        monkeypatch.setattr(docker_executor.subprocess, "run", boom)
        assert docker_executor._docker_available() is False
        assert docker_executor._image_exists() is False

    def test_aider_check_raises_runtimeerror_when_daemon_down(self, monkeypatch):
        monkeypatch.setattr(safe_executor, "docker_daemon_running", lambda: False)
        with pytest.raises(RuntimeError, match="daemon is not running"):
            safe_executor.check_correctness_aider(
                {"language": "python", "task_id": "t", "source_path": "x.py",
                 "test_path": "x_test.py"},
                "print('x')",
            )


class TestExtractionLastBlock:
    def test_last_fenced_block_wins(self):
        raw = (
            "Here is a partial fix:\n"
            "```python\nFIRST_PARTIAL\n```\n"
            "And the complete file:\n"
            "```python\nSECOND_COMPLETE_FILE_CONTENT\n```\n"
        )
        assert _extract(raw) == "SECOND_COMPLETE_FILE_CONTENT"

    def test_single_block_still_works(self):
        raw = "Answer:\n```cpp\n#include <vector>\nint main() { return 0; }\n```\n"
        assert "#include <vector>" in _extract(raw)

    def test_trailing_empty_block_does_not_shadow_real_code(self):
        raw = "```python\nREAL_CODE_BLOCK_CONTENT\n```\n```\n```\n"
        assert _extract(raw) == "REAL_CODE_BLOCK_CONTENT"

    def test_untagged_code_then_prose_prefers_code(self):
        # A plain-fenced summary after the code must never be graded as code.
        raw = "```\nCODE_BLOCK_LONGER_CONTENT\n```\nSummary:\n```\nPROSE\n```\n"
        assert _extract(raw) == "CODE_BLOCK_LONGER_CONTENT"


class TestRetryPrompt:
    def test_retry_shows_the_models_own_first_attempt(self):
        p = AiderPolyglotBenchmark._build_retry_prompt(
            {"source_path": "x.py", "language": "python", "instruction": "do it"},
            "UNIQUE_ATTEMPT_ONE_CODE",
            "FAIL: boom",
        )
        assert "UNIQUE_ATTEMPT_ONE_CODE" in p
        assert "FAIL: boom" in p


class TestMiniDataset:
    def test_javascript_sample_has_no_pinned_toolchain(self):
        mini = json.loads((REPO / "data" / "aider_polyglot_mini.json").read_text(encoding="utf-8"))
        js = [s for s in mini if s.get("language") == "javascript"]
        assert js, "mini dataset lost its javascript sample"
        for s in js:
            extra = s.get("extra_files") or {}
            assert "babel.config.js" not in extra
            assert "package.json" not in extra


class TestAiderNetworkGate:
    """Only samples whose own manifest requires crates.io at grade time get the
    filtered egress proxy; everything else runs --network none."""

    def _sample(self, task_id, extra_files):
        return {"task_id": task_id, "extra_files": extra_files}

    def test_cargo_with_external_crate_needs_network(self):
        sample = self._sample("polyglot_rust_gigasecond", {
            "Cargo.toml": '[package]\nname = "gigasecond"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\ntime = "0.3"\n',
        })
        assert docker_executor.aider_sample_needs_network(sample) is True

    def test_cargo_dev_dependencies_count(self):
        sample = self._sample("polyglot_rust_grep", {
            "Cargo.toml": '[package]\nname = "grep"\nversion = "0.1.0"\n\n[dev-dependencies]\nanyhow = "1"\nrand = "0.8"\n',
        })
        assert docker_executor.aider_sample_needs_network(sample) is True

    def test_cargo_stdlib_only_does_not(self):
        sample = self._sample("polyglot_rust_stdlib", {
            "Cargo.toml": '[package]\nname = "stdlib"\nversion = "0.1.0"\n\n[dependencies]\n',
        })
        assert docker_executor.aider_sample_needs_network(sample) is False

    def test_cargo_metadata_keys_are_not_crates(self):
        sample = self._sample("polyglot_rust_meta", {
            "Cargo.toml": '[package]\nname = "meta"\nversion = "0.1.0"\n\n[dependencies]\npath = "src/lib.rs"\nversion = "0.1.0"\ndefault-features = true\n',
        })
        assert docker_executor.aider_sample_needs_network(sample) is False

    def test_go_stdlib_only_does_not(self):
        sample = self._sample("polyglot_go_isogram", {
            "go.mod": "module isogram\n\ngo 1.22\n",
        })
        assert docker_executor.aider_sample_needs_network(sample) is False

    def test_js_sample_does_not(self):
        sample = self._sample("polyglot_js_space-age", {})
        assert docker_executor.aider_sample_needs_network(sample) is False

    def test_full_dataset_gates_exactly_three_samples(self):
        """Pins the known-network set: gigasecond, grep, simple-cipher."""
        data = json.loads((REPO / "data" / "aider_polyglot_full.json").read_text(encoding="utf-8"))
        samples = data if isinstance(data, list) else data.get("samples", [])
        network = {s.get("task_id") for s in samples if docker_executor.aider_sample_needs_network(s)}
        assert network == {"polyglot_rust_gigasecond", "polyglot_rust_grep", "polyglot_rust_simple-cipher"}

    def test_network_sample_without_permission_still_skips_cleanly(self):
        """Other callers of check_correctness_aider keep the old safe default."""
        from backend.sandbox.safe_executor import check_correctness_aider

        sample = {"task_id": "polyglot_rust_gigasecond", "extra_files": {
            "Cargo.toml": '[dependencies]\ntime = "0.3"\n'}}
        result = check_correctness_aider(sample, "// code")
        assert result["skipped"] is True
        assert result["skip_reason"] == "network_dependency"


class TestFilteredEgressWiring:
    """The 3 crates.io samples grade through the proxy, never a bridge."""

    def _run(self, monkeypatch, tmp_path, allow_network):
        from contextlib import contextmanager

        from backend.sandbox import docker_executor as de

        seen = {}

        class _Side:
            network = "benchmax_test_net"
            name = "benchmax_test_sidecar"

        @contextmanager
        def fake_egress(prefix, *, image, sidecar_args, env=None):
            seen["sidecar_args"] = sidecar_args
            yield _Side()

        class _Done:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            return _Done()

        monkeypatch.setattr(de, "ensure_image", lambda: True)
        monkeypatch.setattr(de, "egress_sidecar", fake_egress)
        monkeypatch.setattr(de.subprocess, "run", fake_run)
        (tmp_path / "_docker_result.json").write_text(json.dumps(
            {"success": True, "stdout": "ok", "stderr": "", "error": None}))
        meta = {}
        de.run_aider_in_container({"extra_files": {}}, "code", str(tmp_path),
                                  allow_network=allow_network, meta_out=meta)
        return seen, meta

    def test_network_sample_gets_internal_network_and_proxy(self, monkeypatch, tmp_path):
        seen, meta = self._run(monkeypatch, tmp_path, allow_network=True)
        joined = " ".join(seen["cmd"])
        assert "--network benchmax_test_net" in joined
        assert "HTTPS_PROXY=http://benchmax_test_sidecar:8888" in joined
        assert seen["sidecar_args"] == ["http-proxy", "--port", "8888"]
        assert meta["network_mode"] == "filtered-egress"

    def test_other_samples_stay_network_none(self, monkeypatch, tmp_path):
        seen, meta = self._run(monkeypatch, tmp_path, allow_network=False)
        assert "--network none" in " ".join(seen["cmd"])
        assert "HTTP_PROXY" not in " ".join(seen["cmd"])
        assert meta["network_mode"] == "none"
