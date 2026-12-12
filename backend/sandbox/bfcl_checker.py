"""Standalone BFCL AST checker.

SPDX-License-Identifier: Apache-2.0

Adapted from the BFCL evaluator (bfcl-eval / Gorilla, UC Berkeley),
https://github.com/ShishirPatil/gorilla/tree/main/berkeley-function-call-leaderboard
Copyright 2024 Shishir K. Patil et al. Licensed under the Apache License,
Version 2.0 (http://www.apache.org/licenses/LICENSE-2.0).

Local changes (BenchMax): extracted into a single standalone module so the app
does not import the full `bfcl_eval` package (which pulls in anthropic, openai,
google-generativeai, etc.); added `multi_turn_simplified_checker()` and the
string-aware `_parse_func_call_string()` helper; adjusted type coercion and
error reporting for local model output. The upstream grading logic is
otherwise preserved.
"""
import re
from typing import Dict, Any, List

PYTHON_TYPE_MAPPING = {
    "string": str, "integer": int, "float": float, "boolean": bool,
    "array": list, "tuple": list, "dict": dict, "any": str,
}
PYTHON_NESTED_TYPE_CHECK_LIST = ["array", "tuple"]


def ast_checker(
    func_description: List[Dict],
    model_output: List[Dict],
    possible_answer: List[Dict],
    language: str,
    test_category: str,
    model_name: str,
) -> Dict[str, Any]:
    if "multi_turn" in test_category:
        return {"valid": False, "error": ["Use multi_turn_simplified_checker for multi-turn cases"], "error_type": "wrong_checker"}
    if "parallel" in test_category:
        return _parallel_function_checker_no_order(func_description, model_output, possible_answer, model_name)
    elif "multiple" in test_category:
        return _multiple_function_checker(func_description, model_output, possible_answer, model_name)
    else:
        if len(model_output) != 1:
            return {"valid": False, "error": ["Wrong number of functions."], "error_type": "wrong_count"}
        return _simple_function_checker(func_description[0], model_output[0], possible_answer[0], model_name)


def _find_description(func_descriptions, name):
    if isinstance(func_descriptions, list):
        for fd in func_descriptions:
            if fd["name"] == name:
                return fd
        return None
    return func_descriptions


def _convert_func_name(function_name, model_name):
    if "." in function_name and any(kw in model_name.lower() for kw in ["gpt", "oai", "mistral", "gemini"]):
        return re.sub(r"\.", "_", function_name)
    return function_name


def _type_checker(param, value, possible_answer, expected_type_desc, expected_type, nested_type):
    result = {"valid": True, "error": [], "is_variable": False, "error_type": "type_error"}

    possible_answer_type = None
    for ans in possible_answer:
        if ans != "":
            possible_answer_type = type(ans)
            break

    if possible_answer_type is not None and possible_answer_type != expected_type:
        result["is_variable"] = True

    if type(value) is expected_type:
        if nested_type is None:
            result["is_variable"] = result.get("is_variable", False)
            return result
        for possible_answer_item in possible_answer:
            flag = True
            if isinstance(possible_answer_item, list):
                for value_item in value:
                    cr = _type_checker(param, value_item, possible_answer_item, str(nested_type), nested_type, None)
                    if not cr["valid"]:
                        flag = False
                        break
            if flag:
                return {"valid": True, "error": [], "is_variable": result.get("is_variable", False)}
        return {"valid": False, "error": [f"Nested type check failed for {param}"], "error_type": "nested"}

    if possible_answer_type is not None and type(value) is possible_answer_type:
        result["is_variable"] = True
        return result

    return {"valid": False, "error": [f"Type mismatch for {param}"], "error_type": "type_error"}


def _standardize_string(s):
    return re.sub(r"[ \,\.\/\-\_\*\^]", "", s).lower().replace("'", '"')


def _string_checker(param, model_output, possible_answer):
    std_possible = [_standardize_string(p) if isinstance(p, str) else p for p in possible_answer]
    if _standardize_string(model_output) not in std_possible:
        return {"valid": False, "error": [f"Invalid string for {param}"], "error_type": "string_error"}
    return {"valid": True, "error": []}


def _simple_function_checker(func_description, model_output, possible_answer, model_name):
    possible_answer = list(possible_answer.values())[0]
    func_name = func_description["name"]
    param_details = func_description["parameters"]["properties"]
    required_params = func_description["parameters"]["required"]

    func_name = _convert_func_name(func_name, model_name)

    if func_name not in model_output:
        return {"valid": False, "error": [f"Function {func_name} not found"], "error_type": "wrong_func_name"}

    model_params = model_output[func_name]

    for param in required_params:
        if param not in model_params:
            return {"valid": False, "error": [f"Missing required param: {param}"], "error_type": "missing_required"}

    for param, value in model_params.items():
        if param not in param_details or param not in possible_answer:
            return {"valid": False, "error": [f"Unexpected param: {param}"], "error_type": "unexpected_param"}

        full_details = param_details[param]
        expected_type_desc = full_details["type"]
        nested_type = None

        expected_type = PYTHON_TYPE_MAPPING.get(expected_type_desc, str)
        if expected_type_desc in PYTHON_NESTED_TYPE_CHECK_LIST:
            nested_type = PYTHON_TYPE_MAPPING.get(full_details.get("items", {}).get("type", "string"), str)

        if expected_type_desc == "tuple" and isinstance(value, tuple):
            value = list(value)

        if expected_type_desc == "float" and isinstance(value, int):
            value = float(value)

        tc = _type_checker(param, value, possible_answer[param], expected_type_desc, expected_type, nested_type)
        if not tc["valid"]:
            return tc

        if not tc.get("is_variable", False):
            if expected_type is dict:
                dcr = _dict_checker(param, value, possible_answer[param])
                if not dcr["valid"]:
                    return dcr
            elif expected_type_desc == "array" and nested_type is dict:
                ldr = _list_dict_checker(param, value, possible_answer[param])
                if not ldr["valid"]:
                    return ldr
            elif expected_type is str:
                scr = _string_checker(param, value, possible_answer[param])
                if not scr["valid"]:
                    return scr
            elif expected_type is list:
                lcr = _list_checker(param, value, possible_answer[param])
                if not lcr["valid"]:
                    return lcr

        if value not in possible_answer[param]:
            return {"valid": False, "error": [f"Invalid value for {param}"], "error_type": "value_error"}

    for param in possible_answer:
        if param not in model_params and "" not in possible_answer[param]:
            return {"valid": False, "error": [f"Optional param {param} not provided"], "error_type": "missing_optional"}

    return {"valid": True, "error": []}


def _parse_func_call_string(call_str: str) -> dict | None:
    m = re.match(r"(\w+)\s*\((.*)\)", call_str.strip())
    if not m:
        return None
    name = m.group(1)
    args_str = m.group(2).strip()
    args = {}
    if args_str:
        parts = []
        current = []
        in_single = in_double = False
        for ch in args_str:
            if ch == '"' and not in_single:
                in_double = not in_double
            elif ch == "'" and not in_double:
                in_single = not in_single
            elif ch == ',' and not in_single and not in_double:
                parts.append(''.join(current).strip())
                current = []
                continue
            current.append(ch)
        if current:
            parts.append(''.join(current).strip())
        for pair in parts:
            pair = pair.strip()
            if "=" in pair:
                k, v = pair.split("=", 1)
                k = k.strip()
                v = v.strip().strip("'\"")
                args[k] = v
    return {"name": name, "arguments": args}


def _norm_val(v) -> str:
    """Normalize an argument value for comparison (type-insensitive)."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        f = float(v)
        return str(int(f)) if f.is_integer() else repr(f)
    s = str(v).strip().strip("'\"")
    s = re.sub(r"\s+", " ", s).lower()
    try:
        f = float(s.replace(",", ""))
        return str(int(f)) if f.is_integer() else repr(f)
    except Exception:
        return s


def _check_multi_turn_args(name, gt_args, model_args, turn_idx):
    """Best-effort argument verification for one matched call.

    Returns an error dict or None (pass). GT arguments are authoritative;
    positional-only GT calls (no ``=`` in the source call string) can't be
    verified by argument and are handled name-only by the caller.
    """
    if not isinstance(model_args, dict):
        return {"valid": False,
                "error_message": f"Turn {turn_idx}: arguments for '{name}' are not an object",
                "failed_turn": turn_idx}
    for k, gtv in gt_args.items():
        if k not in model_args:
            return {"valid": False,
                    "error_message": f"Turn {turn_idx}: missing param '{k}' for '{name}'",
                    "failed_turn": turn_idx}
        if _norm_val(model_args[k]) != _norm_val(gtv):
            return {"valid": False,
                    "error_message": f"Turn {turn_idx}: param '{k}' for '{name}' expected {gtv!r}, got {model_args[k]!r}",
                    "failed_turn": turn_idx}
    for k in model_args:
        if k not in gt_args:
            return {"valid": False,
                    "error_message": f"Turn {turn_idx}: unexpected param '{k}' for '{name}'",
                    "failed_turn": turn_idx}
    return None


def multi_turn_simplified_checker(
    model_turns: list[list[dict]],
    ground_truth_turns: list[list[str]],
    test_category: str,
    excluded_function: str | list = "",
    missed_function: dict | str = "",
) -> dict:
    if not model_turns:
        return {"valid": False, "error_message": "No model output provided"}
    if not ground_truth_turns:
        return {"valid": False, "error_message": "No ground truth provided"}

    parsed_all_gt = []
    for gt_turn in ground_truth_turns:
        parsed_gt = []
        for gt_str in gt_turn:
            parsed = _parse_func_call_string(gt_str)
            if parsed:
                parsed_gt.append(parsed)
        parsed_all_gt.append(parsed_gt)

    missed_func_by_turn = {}
    if isinstance(missed_function, dict):
        for k, v in missed_function.items():
            turn_num = int(k)
            if isinstance(v, list):
                missed_func_by_turn[turn_num] = v
            else:
                missed_func_by_turn[turn_num] = [v]

    excluded_funcs = excluded_function if isinstance(excluded_function, list) else ([excluded_function] if excluded_function else [])

    for turn_idx, model_calls in enumerate(model_turns):
        gt_calls = parsed_all_gt[turn_idx] if turn_idx < len(parsed_all_gt) else []
        this_turn_missed = missed_func_by_turn.get(turn_idx, [])

        if not gt_calls:
            if model_calls:
                return {
                    "valid": False,
                    "error_message": f"Turn {turn_idx}: Model called functions when it should abstain",
                    "failed_turn": turn_idx,
                }
            continue

        model_parsed = []
        for mc in model_calls:
            if isinstance(mc, dict):
                model_parsed.append((mc.get("name", ""), mc.get("arguments", {}) or {}))
            elif isinstance(mc, str):
                parsed = _parse_func_call_string(mc)
                model_parsed.append(((parsed or {}).get("name") or mc, (parsed or {}).get("arguments") or {}))
            else:
                model_parsed.append((str(mc), {}))
        model_names = [n for n, _ in model_parsed]
        gt_names = [gt["name"] for gt in gt_calls]

        for mc_name, _mc_args in model_parsed:
            if mc_name in excluded_funcs:
                return {
                    "valid": False,
                    "error_message": f"Turn {turn_idx}: Model called excluded function '{mc_name}'",
                    "failed_turn": turn_idx,
                }

            if mc_name not in gt_names and mc_name not in this_turn_missed:
                return {
                    "valid": False,
                    "error_message": f"Turn {turn_idx}: Unexpected function '{mc_name}' called",
                    "failed_turn": turn_idx,
                }

        for gt_name in gt_names:
            if gt_name in this_turn_missed:
                if gt_name in model_names:
                    return {
                        "valid": False,
                        "error_message": f"Turn {turn_idx}: Model should have missed function '{gt_name}' but called it",
                        "failed_turn": turn_idx,
                    }
                continue
            if gt_name not in model_names:
                return {
                    "valid": False,
                    "error_message": f"Turn {turn_idx}: Expected function '{gt_name}' not called",
                    "failed_turn": turn_idx,
                }

        # Argument verification: match each GT call (that carries args) to an
        # unused same-name model call and compare parameters.
        used_model_idx: set[int] = set()
        for gt in gt_calls:
            gt_name = gt["name"]
            gt_args = gt.get("arguments", {})
            if not gt_args or gt_name in this_turn_missed:
                continue
            cand = None
            for i, (mc_name, mc_args) in enumerate(model_parsed):
                if i in used_model_idx:
                    continue
                if mc_name == gt_name:
                    cand = (i, mc_args)
                    break
            if cand is None:
                continue  # absence already reported by the name checks above
            used_model_idx.add(cand[0])
            arg_err = _check_multi_turn_args(gt_name, gt_args, cand[1], turn_idx)
            if arg_err:
                return arg_err

        # Count-based duplicate check: every model call must correspond to a
        # gold call (a repeated call with the right name used to pass).
        gt_counts: Dict[str, int] = {}
        for name in gt_names:
            gt_counts[name] = gt_counts.get(name, 0) + 1
        model_counts: Dict[str, int] = {}
        for name in model_names:
            model_counts[name] = model_counts.get(name, 0) + 1
        for name, count in model_counts.items():
            if name in this_turn_missed:
                continue
            if count > gt_counts.get(name, 0):
                return {
                    "valid": False,
                    "error_message": f"Turn {turn_idx}: Extra duplicate call to '{name}'",
                    "failed_turn": turn_idx,
                }

    return {"valid": True, "error_message": ""}


def _parallel_function_checker_no_order(func_descriptions, model_output, possible_answers, model_name):
    if len(model_output) != len(possible_answers):
        return {"valid": False, "error": ["Wrong number of functions."], "error_type": "wrong_count"}

    matched_indices = []
    for i in range(len(possible_answers)):
        func_name_expected = list(possible_answers[i].keys())[0]
        func_desc = _find_description(func_descriptions, func_name_expected)

        found = False
        for idx in range(len(model_output)):
            if idx in matched_indices:
                continue
            result = _simple_function_checker(func_desc, model_output[idx], possible_answers[i], model_name)
            if result["valid"]:
                matched_indices.append(idx)
                found = True
                break

        if not found:
            return {"valid": False, "error": [f"No match for possible answer {i}"], "error_type": "no_match"}

    return {"valid": True, "error": []}


def _multiple_function_checker(func_descriptions, model_output, possible_answers, model_name):
    if len(model_output) != len(possible_answers):
        return {"valid": False, "error": ["Wrong number of functions."], "error_type": "wrong_count"}

    for i in range(len(possible_answers)):
        func_name_expected = list(possible_answers[i].keys())[0]
        func_desc = _find_description(func_descriptions, func_name_expected)
        result = _simple_function_checker(func_desc, model_output[i], possible_answers[i], model_name)
        if not result["valid"]:
            return result

    return {"valid": True, "error": []}


def _dict_checker(param, model_output, possible_answers):
    for pa in possible_answers:
        if pa == "":
            continue
        flag = True
        for key, value in model_output.items():
            if key not in pa:
                flag = False
                break
            sv = _standardize_string(value) if isinstance(value, str) else value
            sp = [_standardize_string(p) if isinstance(p, str) else p for p in pa[key]]
            if sv not in sp:
                flag = False
                break
        if flag:
            return {"valid": True, "error": []}
    return {"valid": False, "error": [f"Dict value mismatch for {param}"], "error_type": "dict_error"}


def _list_checker(param, model_output, possible_answer):
    std_out = list(model_output)
    for i in range(len(std_out)):
        if isinstance(std_out[i], str):
            std_out[i] = _standardize_string(model_output[i])

    std_pa = []
    for pa in possible_answer:
        std_pa.append([])
        for j in range(len(pa)):
            if isinstance(pa[j], str):
                std_pa[-1].append(_standardize_string(pa[j]))
            else:
                std_pa[-1].append(pa[j])

    if std_out not in std_pa:
        return {"valid": False, "error": [f"List value mismatch for {param}"], "error_type": "list_error"}
    return {"valid": True, "error": []}


def _list_dict_checker(param, model_output, possible_answers):
    for pa in possible_answers:
        if pa == "":
            continue
        if len(model_output) != len(pa):
            continue
        match = True
        for i, item in enumerate(model_output):
            if isinstance(item, dict):
                dr = _dict_checker(f"{param}[{i}]", item, [pa[i]] if i < len(pa) else [])
                if not dr["valid"]:
                    match = False
                    break
        if match:
            return {"valid": True, "error": []}
    return {"valid": False, "error": [f"List of dicts mismatch for {param}"], "error_type": "list_dict_error"}
