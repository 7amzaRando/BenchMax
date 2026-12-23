import re
import logging
from fractions import Fraction
from typing import Dict, Any, List, Sequence, Tuple

logger = logging.getLogger(__name__)


NO_ANSWER_ERROR = "No answer — model output was cut off mid-thinking"

# Scoring-semantics revision (single source; observability.SCORER_REV aliases
# it). Bump whenever a scorer's meaning changes so old runs are not silently
# compared with new ones. Format: YYYY-MM-DD.N.
SCORING_REV = "2026-12-23.1"


def answer_text(gen: Dict[str, Any]) -> Tuple[str, bool]:
    """Return (answer_text, no_answer) for a generation result.

    ``no_answer`` is True when the model spent its whole budget thinking and
    never produced a final answer (thinking present, empty answer — either no
    ``</think>`` in the raw text or an empty string after it). Callers should
    report NO_ANSWER_ERROR instead of a generic scorer failure in that case.

    Scorers must run on the final answer only: a raw response carrying the
    reasoning block corrupts every text match (MCQ option letters in the
    thinking are counted as "hedging", expected numbers are found in prose
    that arrives before the actual answer, keyword checks hit reasoning
    words). ``answer_content`` already excludes thinking; the raw-based
    fallback splits it out for robustness.
    """
    answer = (gen.get("answer_content") or "").strip()
    if answer:
        return answer, False
    raw = (gen.get("raw_response") or "").strip()
    lower = raw.lower()
    if "</think>" in lower:
        answer = re.split(r"</think>", raw, maxsplit=1, flags=re.IGNORECASE)[1].strip()
        return (answer, False) if answer else ("", True)
    # A leading, unclosed <think> is an unterminated reasoning block — the
    # model was cut off mid-thought; nothing gradeable was produced.
    if lower.lstrip().startswith("<think>"):
        return "", True
    # A <think> mention mid-text is prose ABOUT tags (e.g. this benchmark's
    # own prompt), not a reasoning block — grade the text as-is.
    if (gen.get("thinking_content") or "").strip():
        return "", True
    # No think markers anywhere — plain non-reasoning output.
    return raw, False


def normalize_code_answer(answer: str) -> str:
    """Extract function name from a code-type answer string."""
    ans = answer.strip()
    if ans.startswith("def "):
        return ans.split("(")[0].replace("def ", "").strip()
    return ans.split("(")[0].strip() if "(" in ans else (ans.split()[0] if ans else "")


def _infer_valid_letters(prompt: str) -> str | None:
    """Infer option universe (e.g. 'A-F') from option markers in a prompt.

    Handles both '\\nA.' (column-0 options) and '\\n  A.' (indented option
    lists); the old pattern required the letter to hug the newline, silently
    disabling the hedging check for indented lists.
    """
    opts = re.findall(r'(?m)^\s*([A-Z])\.', prompt)
    if opts:
        max_letter = max(opts)
        return "".join(chr(ord('A') + i) for i in range(ord(max_letter) - ord('A') + 1))
    return None


def _expand_valid_letters(valid_letters: str) -> set:
    """Expand an option universe like 'A-D', 'A-D,F' or 'ABCD' to {'A','B','C','D'}.

    NOTE: plain ``set("A-D")`` gives {'A','-','D'} — silently dropping B/C.
    Always expand ranges through this helper.
    """
    allowed: set = set()
    for part in valid_letters.upper().replace(',', ' ').split():
        m = re.fullmatch(r'([A-Z])-([A-Z])', part)
        if m:
            lo, hi = sorted((m.group(1), m.group(2)))
            allowed.update(chr(c) for c in range(ord(lo), ord(hi) + 1))
        else:
            allowed.update(ch for ch in part if ch.isalpha())
    return allowed


def _mcq_letters(response: str, allowed: set | None = None,
                 drop_article_a: bool = False) -> List[str]:
    """Standalone option letters, ignoring the English pronoun "I".

    In an A-J universe every standalone "I" is a legal option, so "I think
    the answer is C" used to register as hedging. "I" followed by a lowercase
    word (or I'm/I'd/I've) is prose, never a choice; an option-I answer is
    written "I", "(I)" or "option I". "A" is left alone in single-answer mode:
    "A or B" is a real two-option answer, while the article case stays under
    the documented strict hedging rule. ``drop_article_a`` is for exact-set
    scoring, where the article "a" ("as a result, B and D") would otherwise
    add a phantom option A that no answer can ever remove.
    """
    matches = list(re.finditer(r'\b([A-Za-z])\b', response))
    kept = []
    for m in matches:
        letter = m.group(1).upper()
        if allowed is not None and letter not in allowed:
            continue
        after = response[m.end():]
        if drop_article_a and m.group(1) == "a" and re.match(r'\s+[a-z]', after):
            continue
        if letter == "I" and (after.startswith("'") or re.match(r'\s+[a-z]', after)):
            continue
        kept.append(letter)
    return kept


def score_mcq(response: str, answer: str, valid_letters: str | None = None,
              single_answer: bool = True) -> Tuple[bool, str]:
    """Strict single-answer MCQ scorer.

    Takes the last valid option letter as the model's choice. When
    ``single_answer`` is True (default) and the option universe is known,
    responses naming 2+ distinct valid options are marked wrong — this
    penalizes hedging ("A... actually B"), which the old last-match-wins
    rule credited.
    """
    if not response or not response.strip():
        return False, "Empty response"
    if valid_letters:
        allowed = _expand_valid_letters(valid_letters)
        extracted = _mcq_letters(response, allowed)
        if not extracted:
            return False, f"No valid letter in {valid_letters} found, expected {answer}"
        if single_answer and len(set(extracted)) > 1:
            return False, f"Multiple distinct options given ({', '.join(sorted(set(extracted)))}) — hedging not allowed"
    else:
        extracted = _mcq_letters(response)
    if not extracted:
        return False, f"No letter answer found, expected {answer}"
    chosen = extracted[-1]
    if chosen == answer.upper().strip():
        return True, ""
    return False, f"Expected {answer}, got {chosen}"


def score_mcq_multi(response: str, answers: Sequence[str],
                    valid_letters: str | None = None) -> Tuple[bool, str]:
    """'Select all that apply' MCQ scorer — exact set match, order-insensitive.

    Extra letters (hedging) or missing letters both fail. ``answers`` is the
    full set of correct option letters.
    """
    if not response or not response.strip():
        return False, "Empty response"
    expected = {a.upper().strip() for a in answers if str(a).strip()}
    if not expected:
        return False, "No ground-truth answers configured"
    allowed = _expand_valid_letters(valid_letters) if valid_letters else None
    extracted = _mcq_letters(response, allowed, drop_article_a=True)
    if not extracted:
        return False, f"No valid letters found, expected {{{', '.join(sorted(expected))}}}"
    chosen = set(extracted)
    if chosen == expected:
        return True, ""
    return False, f"Expected {{{', '.join(sorted(expected))}}}, got {{{', '.join(sorted(chosen))}}}"

def score_code(response: str, func_name: str) -> Tuple[bool, str]:
    if not response or not response.strip():
        return False, "Empty response"
    if not func_name or not func_name.strip():
        return False, "No function configured"
    # Strict: require an actual `def func_name(` definition. (A looser
    # fence-mention fallback used to live here; it credited prose that merely
    # named the function, so it was removed.)
    pattern = r'def\s+' + re.escape(func_name) + r'\s*\('
    if re.search(pattern, response):
        return True, ""
    return False, f"Function '{func_name}' not found in response"

def _unwrap_math(text: str) -> str:
    """Strip LaTeX/box wrappers so equivalent forms compare cleanly."""
    t = text.strip()
    t = re.sub(r'\\{0,2}boxed\{([^{}]*)\}', r'\1', t)
    t = re.sub(r'\\frac\{([^{}]*)\}\{([^{}]*)\}', r'\1/\2', t)
    t = t.replace('$', '').replace('\\', '')
    return t.strip()


def _parse_number(token: str):
    """Parse a numeric token to Fraction (exact) or float. Returns None if not numeric."""
    t = token.strip().replace(',', '').replace(' ', '')
    if not t:
        return None
    try:
        return Fraction(t)
    except (ValueError, ZeroDivisionError):
        pass
    try:
        return float(t)
    except ValueError:
        return None


_NUMBER_RE = re.compile(r'-?\d[\d,]*(?:\.\d+)?(?:/\d[\d,]*(?:\.\d+)?)?')


def _numbers_equal(a, b, tol: float = 1e-9) -> bool:
    # Exact path for integers (no float precision loss on big ints).
    if isinstance(a, Fraction) and isinstance(b, Fraction):
        if a.denominator == 1 and b.denominator == 1:
            return a == b
    try:
        return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))
    except (ValueError, OverflowError):
        return False


_ANSWER_MARKER_RE = re.compile(
    r'(?i)\b(?:final\s+answer|answer)\b\s*(?:is|are|was|=|:|-{1,2}>|\u2192)?'
)


def _final_answer_region(text: str) -> str | None:
    """Text after the LAST explicit answer marker, or None when absent.

    Markers: "Answer:", "the final answer is", "Answer ->". The last marker
    wins so a restated conclusion supersedes earlier ones.
    """
    matches = list(_ANSWER_MARKER_RE.finditer(text))
    return text[matches[-1].end():] if matches else None


def _numeric_tokens(text: str, prefer_final: bool) -> List[str]:
    """Number tokens to compare, bounded to the model's final answer if possible.

    The old scorer accepted ANY number in the response, so a superseded
    intermediate value ("I first thought 7, but the answer is 9") earned
    credit for 7. Prefer the region after the last answer marker (and the
    first number in it when the answer starts there). Without a usable
    region, single-answer scoring falls back to the LAST number; multi-answer
    scoring keeps every number because each required part may be stated
    anywhere.
    """
    unwrapped = _unwrap_math(text)
    region = _final_answer_region(unwrapped)
    if region is not None:
        numbers = _NUMBER_RE.findall(region)
        if numbers and re.match(r'\s*-?\d', region):
            numbers = numbers[:1]
        if numbers:
            return numbers
    numbers = _NUMBER_RE.findall(unwrapped)
    return numbers[-1:] if prefer_final and numbers else numbers


def score_exact(response: str, answer: str, match: str = "strict") -> Tuple[bool, str]:
    if not response or not response.strip():
        return False, "Empty response"
    if match == "numeric":
        expected = _parse_number(_unwrap_math(answer))
        if expected is None:
            # Ground truth isn't numeric — fall back to strict substring.
            return score_exact(response, answer, match="strict")
        for tok in _numeric_tokens(response, prefer_final=True):
            cand = _parse_number(tok)
            if cand is not None and _numbers_equal(cand, expected):
                return True, ""
        return False, f"Expected numeric value '{answer.strip()}', not found in response"
    ans = answer.strip()
    escaped = re.escape(ans)
    if not escaped:
        return False, "No ground-truth answer configured"
    # Word boundaries alone let "2" match the "2" of "2.5" ('.' is not \w).
    # When the answer is numeric, also reject a decimal continuation/prefix.
    prefix = r'(?<!\w)' + (r'(?<!\d\.)' if ans[:1].isdigit() else '')
    suffix = r'(?!\w)' + (r'(?!\.\d)' if ans[-1:].isdigit() else '')
    if re.search(prefix + escaped + suffix, response, re.IGNORECASE):
        return True, ""
    return False, f"Expected '{answer}', not found in response"


def score_exact_multi(response: str, answers: Sequence[str],
                      match: str = "strict") -> Tuple[bool, str]:
    """Chained exact scorer — ALL parts must be present (conjunction).

    Enables multi-step items ("compute A, then use A to get B") where
    single-step recall earns nothing.
    """
    if not response or not response.strip():
        return False, "Empty response"
    parts = [str(a) for a in answers if str(a).strip()]
    if not parts:
        return False, "No ground-truth answers configured"
    missing = []
    for part in parts:
        if match == "numeric":
            # Same final-answer bound as the single scorer, but keep every
            # number in the region: each required part may appear anywhere.
            expected = _parse_number(_unwrap_math(part))
            ok = False
            if expected is None:
                ok, _ = score_exact(response, part, match="strict")
            else:
                for tok in _numeric_tokens(response, prefer_final=False):
                    cand = _parse_number(tok)
                    if cand is not None and _numbers_equal(cand, expected):
                        ok = True
                        break
        else:
            ok, _ = score_exact(response, part, match=match)
        if not ok:
            missing.append(part)
    if missing:
        return False, f"Missing required part(s): {', '.join(missing[:3])}"
    return True, ""

def score_free_form(response: str, answer: str) -> Tuple[bool, str]:
    if not response or not response.strip():
        return False, "Empty response"
    keywords = [k.strip().lower() for k in re.split(r'[,;\s]+', answer) if k.strip()]
    if not keywords:
        return False, "No ground-truth keywords configured"
    missing = [kw for kw in keywords if kw not in response.lower()]
    if missing:
        return False, f"Missing keywords: {', '.join(missing[:3])}"
    return True, ""

def _unknown_scorer(*args, **kwargs) -> Tuple[bool, str]:
    return False, "Unknown question type"


def get_scorer(sample_type: str):
    scorers = {
        "mcq": score_mcq,
        "mcq_multi": score_mcq_multi,
        "code": score_code,
        "exact": score_exact,
        "exact_multi": score_exact_multi,
        "constraint": score_constraints,
        "free_form": score_free_form,
    }
    return scorers.get(sample_type, _unknown_scorer)


def _words(text: str) -> List[str]:
    return re.findall(r"[A-Za-z0-9']+", text)


def _check_int_constraint(n: int, spec: Dict[str, Any], rule_name: str) -> str | None:
    """Check == / >= / <= constraints on an integer value. Returns error string or None (pass).

    Fails closed: a spec with no recognized bound keys is a vacuous constraint and
    is reported as a failure, never as a pass.
    """
    found = False
    for key, op in (("eq", "=="), ("min", ">="), ("max", "<=")):
        if key in spec:
            found = True
            try:
                target = int(spec[key])
            except (TypeError, ValueError):
                return f"{rule_name}: malformed spec value {spec[key]!r} for '{key}'"
            if op == "==" and n != target:
                return f"{rule_name}: got {n}, expected == {target}"
            if op == ">=" and n < target:
                return f"{rule_name}: got {n}, expected >= {target}"
            if op == "<=" and n > target:
                return f"{rule_name}: got {n}, expected <= {target}"
    if not found:
        return f"{rule_name}: no bound keys present (expected at least one of eq/min/max)"
    return None


def _check_constraint(response: str, spec: Dict[str, Any]) -> Tuple[bool, str]:
    """Evaluate one verifiable instruction-following constraint."""
    rule = spec.get("rule", "")
    if rule == "word_count":
        err = _check_int_constraint(len(_words(response)), spec, "word_count")
        return (False, err) if err else (True, "")
    if rule == "nth_word":
        raw_n = spec.get("n")
        if isinstance(raw_n, bool) or raw_n is None:
            return False, "nth_word: missing or non-integer 'n' spec"
        try:
            n = int(raw_n)
        except (TypeError, ValueError):
            return False, f"nth_word: malformed 'n' spec {raw_n!r}"
        word = spec.get("word")
        if not isinstance(word, str) or not word.strip():
            return False, "nth_word: missing 'word' spec"
        words = _words(response)
        want = word.lower().strip("'\"")
        got = words[n - 1].lower().strip("'\"") if 0 < n <= len(words) else None
        if got != want:
            return False, f"nth_word: word #{n} is '{got}', expected '{want}'"
        return True, ""
    if rule == "comma_count":
        err = _check_int_constraint(response.count(","), spec, "comma_count")
        return (False, err) if err else (True, "")
    if rule == "contains":
        text = spec.get("text")
        if not isinstance(text, str) or not text.strip():
            return False, "contains: missing or empty 'text' spec"
        raw_min = spec.get("min_count", 1)
        if isinstance(raw_min, bool):
            return False, "contains: malformed 'min_count' spec (boolean is not an integer)"
        try:
            min_count = int(raw_min)
        except (TypeError, ValueError):
            return False, f"contains: malformed 'min_count' spec {raw_min!r}"
        if min_count < 1:
            return False, f"contains: 'min_count' must be >= 1 (got {min_count})"
        n = response.count(text) if spec.get("case_sensitive") else response.lower().count(text.lower())
        if n < min_count:
            return False, f"contains: '{text}' found {n}x, need >={min_count}x"
        return True, ""
    if rule == "forbidden":
        words = spec.get("words")
        if not isinstance(words, list) or not words \
                or any(not isinstance(w, str) or not w.strip() for w in words):
            return False, "forbidden: 'words' must be a non-empty list of non-empty strings"
        def _bounded(word: str) -> str:
            # Boundary on alnum edges only: plain \b would break on "C++"
            # (ends non-word) while "very" must not match inside "Every".
            left = r'(?<!\w)' if word[:1].isalnum() else ''
            right = r'(?!\w)' if word[-1:].isalnum() else ''
            return left + re.escape(word) + right
        bad = [w for w in words if re.search(_bounded(w), response, re.IGNORECASE)]
        if bad:
            return False, f"forbidden: found {', '.join(bad[:3])}"
        return True, ""
    if rule == "ends_with":
        text = spec.get("text")
        if not isinstance(text, str) or not text.strip():
            return False, "ends_with: missing or empty 'text' spec"
        if not response.rstrip().endswith(text):
            return False, f"ends_with: response does not end with '{text}'"
        return True, ""
    if rule == "starts_with":
        text = spec.get("text")
        if not isinstance(text, str) or not text.strip():
            return False, "starts_with: missing or empty 'text' spec"
        if not response.lstrip().startswith(text):
            return False, f"starts_with: response does not start with '{text}'"
        return True, ""
    if rule == "no_consecutive_initial":
        words = [w for w in _words(response) if w and w[0].isalpha()]
        for a, b in zip(words, words[1:]):
            if a[0].lower() == b[0].lower():
                return False, f"no_consecutive_initial: '{a} {b}' share initial '{a[0].upper()}'"
        return True, ""
    if rule == "contains_quote":
        if not re.search(r'"[^"]+"|\'[^\']{3,}?\'|`[^`]+`', response):
            return False, "contains_quote: no quoted passage found"
        return True, ""
    return False, f"unknown constraint rule '{rule}'"


def score_constraints(response: str, constraints: Sequence[Dict[str, Any]]) -> Tuple[bool, str]:
    """Programmatic instruction-following scorer — ALL constraints must hold.

    Unlike single-gold-string matching, any response satisfying every
    constraint passes, so the check is strict but not arbitrary.
    """
    if not response or not response.strip():
        return False, "Empty response"
    specs = list(constraints or [])
    if not specs:
        return False, "No constraints configured"
    failures = []
    for spec in specs:
        ok, err = _check_constraint(response, spec)
        if not ok:
            failures.append(err)
    if failures:
        return False, "; ".join(failures[:3])
    return True, ""


def score_sample(raw_response: str, sample: Dict[str, Any]) -> Tuple[bool, str]:
    """Full hardened dispatch for one custom-benchmark sample.

    Routes on ``sample["type"]`` and honors the optional per-sample keys:
    ``valid_letters`` (MCQ universe, inferred from the prompt when absent),
    ``single_answer`` (default True — hedging fails), ``answers`` (list for
    multi-answer / multi-part items), ``match`` ("strict" | "numeric"),
    ``constraints`` (list of rule specs for type "constraint").
    """
    qtype = sample.get("type")
    if qtype is None:
        # Typeless samples keep the legacy free-form keyword behavior.
        return score_free_form(raw_response, sample.get("answer", ""))
    if qtype == "mcq":
        valid_letters = sample.get("valid_letters") or _infer_valid_letters(sample.get("prompt", ""))
        return score_mcq(raw_response, sample.get("answer", ""),
                         valid_letters,
                         single_answer=sample.get("single_answer", True))
    if qtype == "mcq_multi":
        valid_letters = sample.get("valid_letters") or _infer_valid_letters(sample.get("prompt", ""))
        answers = sample.get("answers") or ([sample.get("answer", "")] if sample.get("answer") else [])
        return score_mcq_multi(raw_response, answers, valid_letters)
    if qtype == "exact":
        answers = sample.get("answers")
        match = sample.get("match", "strict")
        if answers:
            return score_exact_multi(raw_response, answers, match=match)
        return score_exact(raw_response, sample.get("answer", ""), match=match)
    if qtype == "exact_multi":
        return score_exact_multi(raw_response, sample.get("answers", []),
                                 match=sample.get("match", "strict"))
    if qtype == "code":
        return score_code(raw_response, normalize_code_answer(sample.get("answer", "")))
    if qtype == "constraint":
        return score_constraints(raw_response, sample.get("constraints", []))
    if qtype == "free_form":
        return score_free_form(raw_response, sample.get("answer", ""))
    # Unknown explicit type — fail closed instead of keyword-matching.
    return False, f"Unknown question type '{qtype}'"
