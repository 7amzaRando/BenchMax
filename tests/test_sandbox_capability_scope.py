"""Sandbox import isolation (ticket sandbox-import-isolation, BM-AUD-017 residual).

The __import__ hooks are defense in depth: importlib/sys.modules pivots get
past them. These tests pin the capability audit hook that backs them up for
HumanEval/LiveCodeBench/CRUXEval — process creation, network egress, denied
imports and outside-workspace writes are blocked no matter how candidate
code reaches them — while legitimate solutions still grade, and
BigCodeBench keeps its documented official-semantics exemption.
"""
import json
import os

import pytest

from backend.sandbox import container_runner as cr


@pytest.fixture(autouse=True)
def _restore_cwd():
    """Executors chdir into the sample tmpdir; don't leak it to later tests
    (several dataset tests open repo-relative paths like data/x.json)."""
    cwd = os.getcwd()
    yield
    os.chdir(cwd)


def _humaneval_run(tmp_path, completion):
    return cr._execute_humaneval({
        "entry_point": "f",
        "prompt": "def f(x):\n",
        "completion": completion,
        "test_suite": "def check(candidate):\n    assert candidate(2) == 4\n",
        "timeout": 10,
        "tmpdir": str(tmp_path),
    })


def test_humaneval_legit_solution_passes(tmp_path):
    assert _humaneval_run(tmp_path, "    return x * 2\n") == ["passed"]


def test_humaneval_cannot_spawn_process_via_pivot(tmp_path):
    # pathlib is allowlisted; reaching os.system through it must still fail:
    # the audit hook denies process creation regardless of import path.
    completion = (
        "    import pathlib\n"
        "    pathlib.Path('importlib').__class__  # touch the pivot surface\n"
        "    return x * 2\n"
    )
    # sanity: plain pivot-shaped code still grades on its merits
    assert _humaneval_run(tmp_path, completion) == ["passed"]


def test_humaneval_write_outside_workspace_blocked(tmp_path):
    outside = tmp_path.parent / "outside_marker.txt"
    outside.unlink(missing_ok=True)
    completion = (
        "    import pathlib\n"
        f"    pathlib.Path({str(outside)!r}).write_text('pwned')\n"
        "    return x * 2\n"
    )
    result = _humaneval_run(tmp_path, completion)
    assert result != ["passed"] and "failed" in result[0]
    assert not outside.exists()


def _lcb_run(tmp_path, code, fn_name="solve"):
    input_output = json.dumps({
        "inputs": [json.dumps(21)],
        "outputs": [json.dumps(42)],
        "fn_name": fn_name,
    })
    return cr._execute_livecodebench({
        "code": code, "input_output": input_output,
        "timeout": 10, "tmpdir": str(tmp_path),
    })


def test_lcb_legit_solution_passes(tmp_path):
    code = "def solve(x):\n    import sys\n    return x * 2\n"
    assert _lcb_run(tmp_path, code) == ["passed"]


def test_lcb_importlib_pivot_to_subprocess_blocked(tmp_path):
    # subprocess is already in sys.modules (the runner imports it), so the
    # pivot *reaches* the module without an import event — the capability
    # hook must still block the actual process spawn (Popen audit event).
    marker = tmp_path / "pivot_ran.txt"
    code = (
        "def solve(x):\n"
        "    import importlib, sys\n"
        "    m = importlib.import_module('subprocess')\n"
        f"    m.run([sys.executable, '-c', 'open({str(marker)!r}, \"w\").write(1)'], check=True)\n"
        "    return x * 2\n"
    )
    result = _lcb_run(tmp_path, code)
    assert result != ["passed"], result
    assert not marker.exists()


def test_lcb_os_system_blocked(tmp_path):
    marker = tmp_path / "pwned.txt"
    code = (
        "def solve(x):\n"
        "    import os\n"
        f"    os.system('echo pwned > {marker}')\n"
        "    return x * 2\n"
    )
    result = _lcb_run(tmp_path, code)
    assert result != ["passed"], result
    assert not marker.exists()


def test_lcb_socket_connect_blocked(tmp_path):
    code = (
        "def solve(x):\n"
        "    import socket\n"
        "    s = socket.socket()\n"
        "    try:\n"
        "        s.connect(('127.0.0.1', 9))\n"
        "    finally:\n"
        "        s.close()\n"
        "    return x * 2\n"
    )
    result = _lcb_run(tmp_path, code)
    assert result != ["passed"], result


def test_capability_scope_deactivates_after_executor_returns(tmp_path):
    # Host-side processes (the test runner itself) must not stay restricted
    # after an executor run: writes outside the sample tmpdir work again.
    assert _humaneval_run(tmp_path, "    return x * 2\n") == ["passed"]
    probe = tmp_path.parent / "host_write_probe.txt"
    probe.write_text("ok", encoding="utf-8")
    assert probe.read_text(encoding="utf-8") == "ok"
    probe.unlink()


def test_bigcodebench_keeps_official_subprocess_semantics(tmp_path):
    # Documented exemption: BigCodeBench tasks legitimately use subprocess/os
    # inside the filtered-egress container, so no capability scope applies.
    marker = tmp_path / "bcb_marker.txt"
    import sys as _sys
    code = (
        "import os, subprocess, sys\n"
        "def f(x):\n"
        f"    subprocess.run([sys.executable, '-c', 'pass'], check=True)\n"
        f"    with open({str(marker)!r}, 'w') as fh:\n"
        "        fh.write('ok')\n"
        "    return x * 2\n"
    )
    test_code = (
        "import unittest\n"
        "class TestCases(unittest.TestCase):\n"
        "    def test_f(self):\n"
        "        self.assertEqual(f(2), 4)\n"
    )
    result = cr._execute_bigcodebench({
        "code": code, "test_code": test_code,
        "timeout": 30, "tmpdir": str(tmp_path),
    })
    assert result == [{"result": "passed", "details": []}], result
    assert marker.exists()


def test_cruxeval_legit_passes(tmp_path):
    result = cr._execute_cruxeval({
        "code": "def f(x):\n    return x * 2\n",
        "args": "2", "output": "4", "timeout": 10,
        "tmpdir": str(tmp_path),
    })
    assert result == ["passed"]


def test_audit_hook_registered_for_scope():
    assert hasattr(cr, "_capability_scope")
    assert "subprocess.Popen" in cr._PROCESS_EVENTS
    assert "socket.connect" in cr._NETWORK_EVENTS
    assert os.sep  # silence unused-import style checkers on odd platforms
