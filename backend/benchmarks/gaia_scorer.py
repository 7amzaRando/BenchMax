"""Official GAIA scoring — quasi exact match, bug-for-bug port.

Ported from the official leaderboard scorer
(huggingface.co/spaces/gaia-benchmark/leaderboard/blob/main/scorer.py, Apache-2.0
space by the GAIA authors). Logic is identical to the upstream function so our
numbers are comparable to published GAIA results; only formatting differs.

Semantics (kept deliberately, including the quirks):
- Ground truth parses as a float  -> compare as numbers after stripping $, %, commas
- Ground truth contains , or ;    -> split into lists on [,;], compare element-wise
  (length must match; numeric elements compare as numbers, others as strings
  without punctuation removal). A GT like "3,676" is a TWO-element list, not 3676.
- Otherwise                       -> string compare after removing all whitespace,
  punctuation and lowercasing
"""
import re
import string
import logging

logger = logging.getLogger(__name__)


def normalize_number_str(number_str: str) -> float:
    # Strip common units/commas so "$1,000" and "1000" normalize the same.
    for char in ["$", "%", ","]:
        number_str = number_str.replace(char, "")
    try:
        return float(number_str)
    except ValueError:
        return float("inf")


def split_string(s: str, char_list=(",", ";")) -> list:
    pattern = f"[{''.join(char_list)}]"
    return re.split(pattern, s)


def normalize_str(input_str: str, remove_punct: bool = True) -> str:
    no_spaces = re.sub(r"\s", "", input_str)
    if remove_punct:
        translator = str.maketrans("", "", string.punctuation)
        return no_spaces.lower().translate(translator)
    return no_spaces.lower()


def question_scorer(model_answer: str, ground_truth: str) -> bool:
    def is_float(element) -> bool:
        try:
            float(element)
            return True
        except (ValueError, TypeError):
            return False

    if model_answer is None:
        model_answer = "None"
    model_answer = str(model_answer)
    ground_truth = str(ground_truth)

    # GT is a number
    if is_float(ground_truth):
        return normalize_number_str(model_answer) == float(ground_truth)

    # GT is a comma/semicolon-separated list
    elif any(char in ground_truth for char in [",", ";"]):
        gt_elems = split_string(ground_truth)
        ma_elems = split_string(model_answer)
        if len(gt_elems) != len(ma_elems):
            logger.warning(
                "GAIA answer lists have different lengths (%d vs %d), returning False.",
                len(ma_elems), len(gt_elems),
            )
            return False
        comparisons = []
        for ma_elem, gt_elem in zip(ma_elems, gt_elems):
            if is_float(gt_elem):
                normalized_ma_elem = normalize_number_str(ma_elem)
                comparisons.append(normalized_ma_elem == float(gt_elem))
            else:
                comparisons.append(
                    normalize_str(ma_elem, remove_punct=False)
                    == normalize_str(gt_elem, remove_punct=False)
                )
        return all(comparisons)

    # GT is a string
    else:
        return normalize_str(model_answer) == normalize_str(ground_truth)
