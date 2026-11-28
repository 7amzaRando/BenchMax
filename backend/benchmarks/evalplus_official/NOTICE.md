# Vendored EvalPlus grading core — attribution & modification notice

This directory contains a minimal vendoring of the grading-relevant modules of
**EvalPlus** (https://github.com/evalplus/evalplus), upstream commit `26d6d00`
(`master` at vendoring time, 2026-11-28). The HumanEval+ dataset used by
BenchMax is the official **v0.1.10** release
(https://github.com/evalplus/humanevalplus_release/releases/tag/v0.1.10),
which is the dataset version hard-coded by that EvalPlus commit
(`evalplus/data/humaneval.py: HUMANEVAL_PLUS_VERSION = "v0.1.10"`).

License: **Apache-2.0** (full text in `LICENSE`). Individual upstream files
derived from OpenAI's `human-eval` retain their MIT copyright headers verbatim.

## Files and provenance

| File | Upstream path | Changes |
|---|---|---|
| `config.py` | `evalplus/config.py` | none |
| `eval/__init__.py` | `evalplus/eval/__init__.py` | imports rewritten to relative (`evalplus.config` → `..config`, etc.) |
| `eval/utils.py` | `evalplus/eval/utils.py` | imports unchanged; `time_limit` gained a Windows-only fallback because `SIGALRM`/`setitimer` do not exist there (production grading runs on Linux in Docker, where the official branch is used) |
| `eval/_special_oracle.py` | `evalplus/eval/_special_oracle.py` | none |
| `gen/util/__init__.py` | `evalplus/gen/util/__init__.py` | import rewritten to relative |
| `sanitize.py` | `evalplus/sanitize.py` | imports rewritten to relative; CLI-only `script()`/`main()` removed; `code_extract`, `get_deps`, `get_function_dependency`, `get_definition_name`, `traverse_tree`, `has_return_statement`, `extract_target_code_or_empty` and `sanitize` kept verbatim |
| `syncheck.py` | `evalplus/syncheck.py` | imports rewritten; CLI-only `script()`/`main()` removed; `syntax_check` kept verbatim |
| `LICENSE` | `LICENSE` | none |

## Behaviour pinned by these modules

- Expected outputs are recomputed from `canonical_solution` with the vendored
  `trusted_exec` on `base_input` + `plus_input`, not read from precomputed
  `results` fields.
- Per-input time limit is `max(4.0, 4.0 * canonical_runtime)`; suite budget is
  `min(60, sum(time_limits)) + 1` (`+1` more when collecting details).
- Verdict: `pass` only when every input passes both base and plus suites.
- Float comparison: type equality, length equality,
  `np.allclose(rtol=1e-7, atol=atol)`; `atol=0` with float expectations uses
  `1e-6`. HumanEval/32 (`find_zero`) uses the official oracle
  `abs(_poly(*inp, out)) <= atol` with `atol=1e-4`.
- Reliability guard disables destructive OS calls, `builtins.open`,
  `subprocess.Popen` and caps addressable memory at 4 GB.
- Solution cleanup uses the official tree-sitter sanitizer at the pinned
  dependency versions recorded in `backend/requirements.txt`.

Lint-only `# ruff: noqa` comments were added to two vendored files so the
project's `ruff check` stays clean; they do not change runtime behaviour.
