"""Download CRUXEval (cruxeval-org/cruxeval, test.jsonl, 800 functions).

Expands to 1,600 prompts: 800 output-prediction + 800 input-generation tasks.
Prompt templates are ported verbatim from github.com/facebookresearch/cruxeval
(prompts.py: make_direct_output_prompt / make_direct_input_prompt), including
the few-shot examples — they are part of the format contract.
"""
from __future__ import annotations

import json

from backend.datasets_fetch import common

JSONL_URL = "https://huggingface.co/datasets/cruxeval-org/cruxeval/resolve/main/test.jsonl"

# ── Vendored verbatim from github.com/facebookresearch/cruxeval/prompts.py
#    (make_direct_output_prompt / make_direct_input_prompt) ──
MAKE_DIRECT_OUTPUT_PROMPT = """You are given a Python function and an assertion containing an input to the function. Complete the assertion with a literal (no unsimplified expressions, no function calls) containing the output when executing the provided code on the given input, even if the function is incorrect or incomplete. Do NOT output any extra information. Provide the full assertion with the correct output in [ANSWER] and [/ANSWER] tags, following the examples.

[PYTHON]
def f(n):
    return n
assert f(17) == ??
[/PYTHON]
[ANSWER]
assert f(17) == 17
[/ANSWER]

[PYTHON]
def f(s):
    return s + "a"
assert f("x9j") == ??
[/PYTHON]
[ANSWER]
assert f("x9j") == "x9ja"
[/ANSWER]

[PYTHON]
{code}
assert f({input}) == ??
[/PYTHON]
[ANSWER]
"""

MAKE_DIRECT_INPUT_PROMPT = """You will be given a function f and an output in the form f(??) == output. Find any input such that executing f on the input leads to the given output. There may be multiple answers, but you should only output one. In [ANSWER] and [/ANSWER] tags, complete the assertion with one such input that will produce the output when executing the function.

[PYTHON]
def f(my_list):
    count = 0
    for i in my_list:
        if len(i) % 2 == 0:
            count += 1
    return count
assert f(??) == 3
[/PYTHON]
[ANSWER]
assert f(["mq", "px", "zy"]) == 3
[/ANSWER]

[PYTHON]
def f(s1, s2):
    return s1 + s2
assert f(??) == "banana"
[/PYTHON]
[ANSWER]
assert f("ba", "nana") == "banana"
[/ANSWER]

[PYTHON]
{code}
assert f(??) == {output}
[/PYTHON]
[ANSWER]
"""


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    progress("Downloading CRUXEval test.jsonl...")
    raw = common.download_text(JSONL_URL, cancel=cancel)
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert len(rows) == 800, f"expected 800 rows, got {len(rows)}"

    samples = []
    for item in rows:
        common.check_cancel(cancel)
        base = {
            "code": item["code"],
            "input": item["input"],
            "output": item["output"],
            "sample_id": item["id"],
        }
        samples.append({
            **base,
            "task_id": f"cruxeval/output/{item['id']}",
            "task": "output",
            "category": "output",
            "prompt": MAKE_DIRECT_OUTPUT_PROMPT.format(code=item["code"], input=item["input"]),
        })
        samples.append({
            **base,
            "task_id": f"cruxeval/input/{item['id']}",
            "task": "input",
            "category": "input",
            "prompt": MAKE_DIRECT_INPUT_PROMPT.format(code=item["code"], output=item["output"]),
        })

    full_path = common.out(target_dir, "data/cruxeval_full.json")
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    # Mini: 3 output + 2 input, including one string-valued answer so the
    # literal parser is exercised.
    outputs = [s for s in samples if s["task"] == "output"]
    inputs = [s for s in samples if s["task"] == "input"]
    stringy = next((s for s in outputs if isinstance(s["output"], str) and s["output"].startswith(('"', "'"))), None)
    mini_output = [stringy] if stringy else []
    for s in outputs:
        if len(mini_output) >= 3:
            break
        if s is not stringy:
            mini_output.append(s)
    mini = mini_output + inputs[:2]
    assert len(mini) == 5, f"mini build failed: {len(mini)}"
    mini_path = common.out(target_dir, "data/cruxeval_mini.json")
    common.write_json(mini_path, mini, indent=2, ensure_ascii=False)
    progress(f"Saved {len(mini)} samples to {mini_path}")
