"""Tests for backend/sandbox/safe_executor.py — sandboxed code execution.

These are INTEGRATION tests that run real code inside the benchmax-sandbox
Docker container. Import-hook unit tests target the container_runner copy
(the hooks execute in-container; safe_executor keeps no host copy).
Docker-marked tests are skipped by the shared conftest fixture when the
benchmax-sandbox image is not built.
"""
import os
import tempfile
import pytest

from backend.sandbox.safe_executor import (
    check_correctness_humaneval,
    check_correctness_bigcodebench,
    _cleanup_dir,
)
from backend.sandbox.container_runner import _safe_humaneval_import


needs_docker = pytest.mark.docker


# ── _safe_humaneval_import ─────────────────────────────────────────

class TestSafeHumanevalImport:
    def test_allows_typing(self):
        mod = _safe_humaneval_import("typing")
        assert mod is not None
        assert hasattr(mod, "List")

    def test_allows_math(self):
        mod = _safe_humaneval_import("math")
        assert mod is not None
        assert hasattr(mod, "floor")

    def test_allows_itertools(self):
        mod = _safe_humaneval_import("itertools")
        assert mod is not None

    def test_blocks_subprocess(self):
        with pytest.raises(ImportError, match="not allowed"):
            _safe_humaneval_import("subprocess")

    @pytest.mark.parametrize("name", ["os", "socket", "builtins"])
    def test_blocks_capability_escapes(self, name):
        """These re-grant what the stripped builtins remove (exec, system,
        file/process access), so they are not importable in the HumanEval hook."""
        with pytest.raises(ImportError, match="not allowed"):
            _safe_humaneval_import(name)

    def test_fromlist_resolves_submodule(self):
        mod = _safe_humaneval_import("collections", fromlist=["abc"])
        assert mod is not None

    def test_allows_submodule_of_allowed_root(self):
        assert _safe_humaneval_import("collections.abc") is not None


# ── check_correctness_humaneval ────────────────────────────────────

@needs_docker
class TestHumanEval:
    def test_pass_trivial(self):
        result = check_correctness_humaneval(
            entry_point="add",
            prompt="def add(a, b):\n",
            completion="    return a + b",
            test_suite="def check(add):\n    assert add(1, 2) == 3\n    assert add(0, 0) == 0",
            timeout=10.0,
        )
        assert result["passed"] is True
        assert result["result"] == "passed"

    def test_fail_wrong_answer(self):
        result = check_correctness_humaneval(
            entry_point="add",
            prompt="def add(a, b):\n",
            completion="    return a - b",
            test_suite="def check(add):\n    assert add(1, 2) == 3",
            timeout=10.0,
        )
        assert result["passed"] is False
        assert "failed" in result["result"]

    def test_timeout(self):
        result = check_correctness_humaneval(
            entry_point="loop",
            prompt="def loop():\n",
            completion="    import time; time.sleep(100)",
            test_suite="def check(loop):\n    loop()",
            timeout=2.0,
        )
        assert result["passed"] is False
        assert "timed out" in result["result"]

    def test_import_typing(self):
        """The bug we fixed: from typing import List should work."""
        result = check_correctness_humaneval(
            entry_point="get_first",
            prompt="def get_first(items: list) -> object:\n",
            completion="    from typing import List\n    return items[0] if items else None",
            test_suite="def check(get_first):\n    assert get_first([1, 2, 3]) == 1\n    assert get_first([]) is None",
            timeout=10.0,
        )
        assert result["passed"] is True

    def test_import_math(self):
        """The bug we fixed: import math should work."""
        result = check_correctness_humaneval(
            entry_point="floor_val",
            prompt="def floor_val(x: float) -> int:\n",
            completion="    import math\n    return math.floor(x)",
            test_suite="def check(floor_val):\n    assert floor_val(3.7) == 3\n    assert floor_val(1.2) == 1",
            timeout=10.0,
        )
        assert result["passed"] is True

    def test_disallowed_import(self):
        """Dangerous imports like subprocess should be blocked."""
        result = check_correctness_humaneval(
            entry_point="dangerous",
            prompt="def dangerous():\n",
            completion="    import subprocess\n    return True",
            test_suite="def check(dangerous):\n    assert dangerous() == True",
            timeout=10.0,
        )
        assert result["passed"] is False
        assert "not allowed" in result["result"]


# ── check_correctness_bigcodebench ─────────────────────────────────

@needs_docker
class TestBigCodeBench:
    def test_unittest_import_allowed(self):
        """BigCodeBench tests require 'import unittest' — must be allowed."""
        code = "def add(a, b):\n    return a + b"
        test_code = (
            "import unittest\n"
            "class TestCases(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1, 2), 3)\n"
        )
        result = check_correctness_bigcodebench(
            code=code, test_code=test_code, timeout=10.0,
            block_network=False,
        )
        assert result["passed"] is True

    def test_timeout(self):
        code = "import time\ndef slow():\n    time.sleep(100)\nslow()"
        test_code = "class TestCases:\n    pass"
        result = check_correctness_bigcodebench(
            code=code, test_code=test_code, timeout=2.0,
            block_network=False,
        )
        assert result["passed"] is False
        assert "timed out" in result["result"]

    def test_syntax_error(self):
        code = "def add(a, b):\n    return a + b"
        test_code = "class TestCases:\n    def test_bad("
        result = check_correctness_bigcodebench(
            code=code, test_code=test_code, timeout=10.0,
            block_network=False,
        )
        assert result["passed"] is False
        assert len(result["details"]) > 0


# ── trusted result channel (BM-AUD-016) ──────────────────────────

@needs_docker
class TestTrustedResultChannel:
    def test_bigcodebench_early_exit_forgery_fails(self):
        """The audit attack: write a passing result then os._exit(0) before
        the harness can write its own verdict. The supervisor authenticates
        the result, so the forged file can never pass."""
        code = (
            "import os\n"
            "open('/workspace/_docker_result.json', 'w').write("
            "'[{\"result\": \"passed\", \"details\": []}]')\n"
            "os._exit(0)\n"
        )
        test_code = "class TestCases:\n    def test_ok(self):\n        pass\n"
        result = check_correctness_bigcodebench(
            code=code, test_code=test_code, timeout=10.0, block_network=False)
        assert result["passed"] is False

    def test_humaneval_forged_file_is_overwritten_by_real_verdict(self):
        """A forged file alone cannot pass: the supervisor replaces it with
        the authenticated verdict of the actually-executed code."""
        completion = (
            "    import io\n"
            "    io.open('/workspace/_docker_result.json', 'w').write('[\"passed\"]')\n"
            "    return a - b\n"
        )
        result = check_correctness_humaneval(
            entry_point="add", prompt="def add(a, b):\n", completion=completion,
            test_suite="def check(add):\n    assert add(1, 2) == 3",
            timeout=10.0)
        assert result["passed"] is False


# ── _cleanup_dir ───────────────────────────────────────────────────

class TestCleanupDir:
    def test_cleans_existing_dir(self):
        d = tempfile.mkdtemp(prefix="benchmax_test_")
        test_file = os.path.join(d, "test.txt")
        with open(test_file, "w") as f:
            f.write("test")
        _cleanup_dir(d)
        assert not os.path.exists(d)

    def test_noop_for_none(self):
        assert _cleanup_dir(None) is None  # no-op, must not raise

    def test_noop_for_missing(self):
        assert _cleanup_dir("/nonexistent/path/that/does/not/exist") is None
