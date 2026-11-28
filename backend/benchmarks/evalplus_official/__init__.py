"""Vendored EvalPlus grading core for HumanEval+ (dataset release v0.1.10).

Source: https://github.com/evalplus/evalplus at commit 26d6d00 (master at the
time of vendoring), paired with the official HumanEvalPlus v0.1.10 dataset at
https://github.com/evalplus/humanevalplus_release/releases/tag/v0.1.10.

The modules here are upstream verbatim except for rewritten imports (absolute
``evalplus.*`` → relative), removal of CLI-only helpers, and a Windows-only
``time_limit`` fallback used by host-side tests. No scoring logic was changed.
See NOTICE.md and LICENSE for attribution and licensing.
"""

UPSTREAM_REPO = "https://github.com/evalplus/evalplus"
UPSTREAM_COMMIT = "26d6d00"
DATASET_VERSION = "v0.1.10"
