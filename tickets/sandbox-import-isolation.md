# Sandbox import isolation is only defense in depth

**Severity:** Medium
**Source:** 2026-12-23 project-wide audit (BM-AUD-017 residual)
**Status:** Open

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
