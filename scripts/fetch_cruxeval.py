"""Download CRUXEval (cruxeval-org/cruxeval, test.jsonl, 800 functions).

Expands to 1,600 prompts: 800 output-prediction + 800 input-generation tasks.
Prompt templates are ported verbatim from github.com/facebookresearch/cruxeval
(prompts.py: make_direct_output_prompt / make_direct_input_prompt), including
the few-shot examples — they are part of the format contract.
"""
import json
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).parents[1]
DATA_DIR = REPO_ROOT / "data"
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


def download_cruxeval():
    print("Downloading CRUXEval test.jsonl...", flush=True)
    with urllib.request.urlopen(JSONL_URL) as resp:
        raw = resp.read().decode("utf-8")
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    assert len(rows) == 800, f"expected 800 rows, got {len(rows)}"

    samples = []
    for item in rows:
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

    full_path = DATA_DIR / "cruxeval_full.json"
    with open(full_path, "w", encoding="utf-8") as f:
        json.dump(samples, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(samples)} samples to {full_path}", flush=True)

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
    mini_path = DATA_DIR / "cruxeval_mini.json"
    with open(mini_path, "w", encoding="utf-8") as f:
        json.dump(mini, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(mini)} samples to {mini_path}", flush=True)
    return len(samples)


if __name__ == "__main__":
    count = download_cruxeval()
    print(f"Done. Dataset has {count} prompts.", flush=True)
