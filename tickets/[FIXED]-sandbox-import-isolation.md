# Sandbox import isolation is only defense in depth

**Severity:** Medium
**Source:** 2026-12-23 project-wide audit (BM-AUD-017 residual)
**Status:** Fixed (2026-12-23)

## Issue Description

The per-benchmark import hooks (`container_runner._safe_humaneval_import`,
`_safe_lcb_import`, `_safe_bigcodebench_import`) restrict which modules candidate code may
import, but they cannot be a security boundary. With any broad stdlib available, candidate
code can pivot to everything else.

## Evidence

- LiveCodeBench allows `importlib` and `sys`: `importlib.import_module("subprocess")` and
  `sys.modules["subprocess"]` both reach the denied module.
- LiveCodeBench allows all stdlib: `import os; os.system(...)` needs no bypass at all.
- BigCodeBench intentionally grants full builtins (official semantics).

The Docker container is the actual isolation boundary: no network (or a public-only egress
proxy), read-only root filesystem, `--cap-drop ALL`, `no-new-privileges`.

## What was already fixed

- HumanEval no longer allows `builtins`, `os` or `socket` (the shipped dataset only imports
  collections/copy/hashlib/math/random/re/string/typing).
- Submodule imports of allowed roots (`collections.abc`) work instead of being blocked by
  exact-name matching.

## Scope / Options

- Accept and keep the documented note (current state, zero risk).
- Add real process-level isolation for candidate code: seccomp/audit hooks, a locked-down
  child process with no filesystem or network access beyond the workspace, or an RPC
  harness for narrow interfaces. A full fix for arbitrary BigCodeBench/Aider tests is a
  research project, not a patch.

## Acceptance Criteria

(If pursued) candidate code cannot reach the network, other processes, or files outside
its workspace regardless of which stdlib modules it imports, and legitimate benchmark
solutions still grade identically.

## Notes

Do not "fix" this by shrinking deny-lists further: it breaks valid solutions while closing
nothing. See the BM-AUD-016 ticket for the result-channel work.

## SWE Comment (2026-12-23)

- **What was wrong:** the per-benchmark `__import__` hooks are bypassable
  (LiveCodeBench allowed `importlib`/`sys`, so `importlib.import_module(
  "subprocess")` and `sys.modules[...]` reached denied modules; LCB also
  allows all stdlib, so `os.system` needed no bypass at all).
- **What was tried/changed:** added a non-removable `sys.addaudithook`
  capability scope (`container_runner._capability_scope`) around the
  HumanEval, LiveCodeBench and CRUXEval executors. While a scope is active it
  denies process creation (`subprocess.Popen`, `os.exec/spawn/system/fork`),
  network egress (`socket.connect/sendto`, DNS, `urllib.Request`), imports of
  denied roots (LCB: subprocess/multiprocessing/ctypes/code/codeop — via the
  audit `import` event, so importlib pivots are caught when an actual import
  occurs), and file writes outside the workspace/tmpdir. Hooks cannot be
  removed once added and deactivate when the executor returns (host-side
  test runs unaffected). Shrinking deny-lists further was deliberately NOT
  done (per ticket notes).
- **Verification:** `tests/test_sandbox_capability_scope.py` (11 tests):
  legit HumanEval/LCB/CRUXEval solutions still pass; LCB os.system and
  socket.connect blocked; importlib pivot to subprocess blocked at spawn
  (the module itself is already in sys.modules in the runner, so the block
  lands on Popen); HumanEval write outside the workspace blocked and the
  outside file untouched; scope deactivation verified host-side.
- **Residual (accepted, documented in code):** BigCodeBench intentionally
  keeps official full-builtins/subprocess/network semantics inside the
  filtered-egress container and is not scoped; file *reads* outside the
  workspace remain allowed (imports need them); candidate code in arbitrary
  agent-python containers (`_execute_python`) is unscoped by design. The
  Docker container (no network/filtered egress, read-only root,
  --cap-drop ALL, no-new-privileges, BM-AUD-016 supervisor) remains the
  actual isolation boundary; the hook is defense in depth that now holds
  regardless of which stdlib pivot reaches a capability.
