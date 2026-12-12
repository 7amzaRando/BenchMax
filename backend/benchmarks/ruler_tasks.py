"""RULER (NVIDIA) synthetic long-context tasks — generators + answer check.

Port of the upstream synthetic tasks (github.com/NVIDIA/RULER, Apache-2.0),
scoped to the synthetic tasks only (QA tasks qa_1/qa_2 are out of scope).
Runtime-generated like NIAHS: no dataset download, fresh randomization per
sample, grading via the official ``string_match_all`` metric.
"""
import json
import logging
import math
import random
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from backend.paths import dataset_install_dir, dataset_load_dirs

logger = logging.getLogger(__name__)

CHARS_PER_TOKEN = 4
_CORPUS_FILE = "niahs_corpus.json"

NIAH_TEMPLATE = (
    "Some special magic {type_needle_v} are hidden within the following text. "
    "Make sure to memorize it. I will quiz you about the {type_needle_v} afterwards.\n"
    "{context}\n"
    "What are all the special magic {type_needle_v} for {query} mentioned in the provided text?"
)
VT_TEMPLATE = (
    "Memorize and track the chain(s) of variable assignment hidden in the following text.\n\n"
    "{context}\n"
    "Question: Find all variables that are assigned the value {query} in the text above."
)
CWE_TEMPLATE = (
    "Below is a numbered list of words. In these words, some appear more often than others. "
    "Memorize the ones that appear most often.\n{context}\n"
    "Question: What are the 10 most common words in the above list?"
)
FWE_TEMPLATE = (
    "Read the following coded text and track the frequency of each coded word. Find the three "
    "most frequently appeared coded words. {context}\n"
    "Question: Do not provide any explanation. Please ignore the dots '....'. "
    "What are the three most frequently appeared words in the above coded text?"
)
_NEEDLE_SENT = "One of the special magic {type_needle_v} for {key} is: {value}."
_NOISE_SENT = "The grass is green. The sky is blue. The sun is yellow. Here we go. There and back again."

_CORPUS_LOCK = threading.Lock()
_CORPUS_CACHE: str | None = None
_WORDLIST_LOCK = threading.Lock()
_WORDLIST_CACHE: List[str] | None = None

_STOPWORDS = frozenset({
    "the", "and", "that", "this", "with", "from", "have", "you", "your", "they",
    "them", "then", "than", "when", "what", "which", "there", "their", "about",
    "would", "could", "should", "some", "such", "into", "other", "after", "before",
    "again", "because", "between", "through", "where", "while", "those", "these",
})


def _corpus_path() -> Path | None:
    """Find the haystack corpus, preferring the persistent install folder.

    ``dataset_load_dirs()`` lists the bundled snapshot first, so a corpus the
    user re-fetched into ROOT/data would be shadowed in a frozen build. The
    install folder holds the mutable copy, so it wins; the bundled copy stays
    as a fallback.
    """
    for data_dir in dict.fromkeys([dataset_install_dir(), *dataset_load_dirs()]):
        candidate = data_dir / _CORPUS_FILE
        if candidate.exists():
            return candidate
    return None


def _load_corpus() -> str:
    global _CORPUS_CACHE
    if _CORPUS_CACHE is None:
        with _CORPUS_LOCK:
            if _CORPUS_CACHE is None:
                corpus_path = _corpus_path()
                if corpus_path is None:
                    raise FileNotFoundError(
                        f"Corpus not found at {dataset_install_dir() / _CORPUS_FILE}. "
                        "Run 'python scripts/fetch_niahs_corpus.py' to download it."
                    )
                with open(corpus_path, encoding="utf-8") as f:
                    _CORPUS_CACHE = json.load(f)["corpus"]
                logger.info(f"Loaded RULER corpus: {len(_CORPUS_CACHE):,} chars")
    return _CORPUS_CACHE


def _corpus_words() -> List[str]:
    """Derive a >=5-char lowercase word list from the corpus (cached). No new deps."""
    global _WORDLIST_CACHE
    if _WORDLIST_CACHE is None:
        with _WORDLIST_LOCK:
            if _WORDLIST_CACHE is None:
                corpus = _load_corpus().lower()
                words = sorted({w for w in re.findall(r"[a-z]{5,}", corpus) if w not in _STOPWORDS})
                if len(words) < 300:
                    raise RuntimeError("Corpus-derived word list too small for CWE/FWE tasks")
                _WORDLIST_CACHE = words
    return _WORDLIST_CACHE


def _haystack_slice(target_chars: int) -> str:
    corpus = _load_corpus()
    if len(corpus) >= target_chars:
        return corpus[:target_chars]
    repeats = math.ceil(target_chars / len(corpus))
    return (corpus * repeats)[:target_chars]


def _jittered_positions(n_units: int, n_needles: int) -> List[int]:
    """Evenly spaced positions with jitter (like NIAHS depth logic)."""
    base = [int(n_units * (i + 1) / (n_needles + 1)) for i in range(n_needles)]
    jitter = max(1, n_units // 40)
    return [max(0, min(n_units - 1, p + random.randint(-jitter, jitter))) for p in base]


def _insert_needles_essay(corpus: str, target_chars: int, needles: List[str]) -> str:
    doc = _haystack_slice(target_chars)
    positions = _jittered_positions(len(doc), len(needles))
    positions = sorted(set(positions))
    if len(positions) < len(needles):
        # Jitter collapsed two needles onto one index — fall back to exact
        # even spacing rather than silently dropping a needle's slot.
        positions = [int(len(doc) * (i + 1) / (len(needles) + 1)) for i in range(len(needles))]
    # Insert from the back so earlier positions stay valid
    for pos, needle in sorted(zip(positions, needles), key=lambda t: t[0], reverse=True):
        insertion = f"\n\n{needle}\n\n"
        doc = doc[:pos] + insertion + doc[pos:]
    return doc


def _noise_haystack(target_chars: int, needles: List[str]) -> str:
    n = max(len(needles) + 4, target_chars // (len(_NOISE_SENT) + 1))
    sentences = [_NOISE_SENT] * n
    positions = sorted(random.sample(range(n), len(needles)))
    for offset, (pos, needle) in enumerate(zip(positions, needles)):
        sentences.insert(pos + offset, needle)
    return "\n".join(sentences)


def _needle_haystack(target_chars: int, needles: List[str], distractor_cfg: Dict[str, str],
                     avoid_keys: Optional[List[str]] = None) -> str:
    """Haystack composed of distractor needles + the target needles.

    Distractor needles that would carry the same query key as a planted
    needle are re-drawn — otherwise the text would hold two needle lines
    with different values under one key (an unanswerable sample).
    """
    avoid = set(avoid_keys or ())
    n = max(10, target_chars // 120)

    def _distractor_key() -> str:
        for _ in range(50):
            key = _gen_token(distractor_cfg["ktype"])
            if key not in avoid:
                return key
        return key  # astronomically unlikely; accept anyway

    distractors = [
        _NEEDLE_SENT.format(
            type_needle_v=distractor_cfg["vtype"],
            key=_distractor_key(),
            value=_gen_token(distractor_cfg["vtype"]),
        )
        for _ in range(n)
    ]
    positions = sorted(random.sample(range(len(distractors)), len(needles)))
    for offset, (pos, needle) in enumerate(zip(positions, needles)):
        distractors.insert(pos + offset, needle)
    return "\n".join(distractors)


def _gen_token(kind: str) -> str:
    if kind == "numbers":
        return str(random.randint(10**7, 10**8 - 1))
    if kind == "uuids":
        return uuid.uuid4().hex
    if kind == "words":
        return random.choice(_corpus_words())
    raise ValueError(f"unknown token type {kind!r}")


def _join_query(queries: List[str]) -> str:
    if len(queries) == 1:
        return queries[0]
    return ", ".join(queries[:-1]) + ", and " + queries[-1]


def _gen_niah(target_chars: int, cfg: Dict[str, Any]) -> Tuple[str, List[str]]:
    ktype = cfg["ktype"]
    vtype = cfg["vtype"]
    num_k = max(cfg["k"], cfg["q"])
    keys = [_gen_token(ktype) for _ in range(num_k)]
    values = [[_gen_token(vtype) for _ in range(cfg["v"])] for _ in range(num_k)]
    needles = [
        _NEEDLE_SENT.format(type_needle_v=vtype, key=k, value=v)
        for k, vs in zip(keys, values)
        for v in vs
    ]
    random.shuffle(needles)
    haystack = {
        "noise": lambda: _noise_haystack(target_chars, needles),
        "essay": lambda: _insert_needles_essay(_load_corpus(), target_chars, needles),
        "needle": lambda: _needle_haystack(target_chars, needles, {"ktype": ktype, "vtype": vtype},
                                            avoid_keys=keys),
    }[cfg["haystack"]]()

    query_indices = random.sample(range(num_k), cfg["q"])
    query_keys = [keys[i] for i in query_indices]
    references = [v for i in query_indices for v in values[i]]
    prompt = NIAH_TEMPLATE.format(
        type_needle_v=vtype,
        context=haystack,
        query=_join_query(query_keys),
    )
    return prompt, references


def _gen_vt(target_chars: int) -> Tuple[str, List[str]]:
    num_hops = 4
    var_names = random.sample(
        ["".join(random.choices("ABCDEFGHIJKLMNOPQRSTUVWXYZ", k=5)) for _ in range(40)],
        num_hops + 1,
    )
    value = str(np.random.randint(10000, 99999))
    chain = [f"VAR {var_names[0]} = {value}"]
    for hop in range(num_hops):
        chain.append(f"VAR {var_names[hop + 1]} = VAR {var_names[hop]}")
    n_noise = max(len(chain) + 3, target_chars // (len(_NOISE_SENT) + 1))
    sentences = [_NOISE_SENT] * n_noise
    positions = sorted(random.sample(range(n_noise), len(chain)))
    for offset, (pos, line) in enumerate(zip(positions, chain)):
        sentences.insert(pos + offset, line)
    context = "\n".join(sentences)
    prompt = VT_TEMPLATE.format(context=context, query=value)
    return prompt, list(var_names)


def _gen_cwe(target_chars: int) -> Tuple[str, List[str]]:
    words = _corpus_words()
    common = random.sample(words, 10)
    fillers = random.sample([w for w in words if w not in common], 40)
    # Scale repetitions to the requested context length; keep the upstream
    # 10:1 frequency ratio (each common word must stay 10x more frequent).
    scale = max(1, int(target_chars) // 6300)
    common_reps, filler_reps = 30 * scale, 3 * scale
    items = list(common) * common_reps + list(fillers) * filler_reps
    random.shuffle(items)
    context = "\n".join(f"{i + 1}. {w}" for i, w in enumerate(items))
    prompt = CWE_TEMPLATE.format(context=context)
    return prompt, list(common)


def _gen_fwe(target_chars: int) -> Tuple[str, List[str]]:
    words = random.sample(_corpus_words(), 50)
    weights = np.array([1.0 / (i + 1) ** 2.0 for i in range(50)], dtype=float)
    # Scale the draw count to the requested context length; the 1/i^2
    # distribution (and hence the top-3 ranking) is unchanged.
    n_draws = max(500, int(target_chars) // 11)
    # Re-draw while the top-4 counts contain ties — otherwise the 3rd/4th-place
    # word becomes a coin flip the model cannot predict from the text.
    for _ in range(50):
        counts = np.random.multinomial(n_draws, weights / weights.sum())
        top4 = sorted(counts, reverse=True)[:4]
        if len(set(top4)) == 4:
            break
    items = []
    for word, count in zip(words, counts):
        items.extend([word] * int(count))
    random.shuffle(items)
    context = " ".join(f"{w}...." for w in items)
    top3 = sorted(zip(words, counts), key=lambda t: t[1], reverse=True)[:3]
    prompt = FWE_TEMPLATE.format(context=context)
    return prompt, [w for w, _ in top3]


NIAH_CFG = {
    "niah_single_1":   {"haystack": "noise",  "ktype": "words", "vtype": "numbers", "k": 1, "v": 1, "q": 1},
    "niah_single_2":   {"haystack": "essay",  "ktype": "words", "vtype": "numbers", "k": 1, "v": 1, "q": 1},
    "niah_single_3":   {"haystack": "essay",  "ktype": "words", "vtype": "uuids",   "k": 1, "v": 1, "q": 1},
    "niah_multikey_1": {"haystack": "essay",  "ktype": "words", "vtype": "numbers", "k": 4, "v": 1, "q": 1},
    "niah_multikey_2": {"haystack": "needle", "ktype": "words", "vtype": "numbers", "k": 1, "v": 1, "q": 1},
    "niah_multikey_3": {"haystack": "needle", "ktype": "uuids", "vtype": "uuids",   "k": 1, "v": 1, "q": 1},
    "niah_multivalue": {"haystack": "essay",  "ktype": "words", "vtype": "numbers", "k": 1, "v": 4, "q": 1},
    "niah_multiquery": {"haystack": "essay",  "ktype": "words", "vtype": "numbers", "k": 4, "v": 1, "q": 4},
}
TASK_NAMES = [*NIAH_CFG.keys(), "vt", "cwe", "fwe"]


def generate(task_name: str, context_length: int) -> Tuple[str, List[str]]:
    """Generate (prompt, references) for one RULER task instance."""
    target_chars = max(1024, int(context_length) * CHARS_PER_TOKEN)
    if task_name in NIAH_CFG:
        return _gen_niah(target_chars, NIAH_CFG[task_name])
    if task_name == "vt":
        return _gen_vt(target_chars)
    if task_name == "cwe":
        return _gen_cwe(target_chars)
    if task_name == "fwe":
        return _gen_fwe(target_chars)
    raise ValueError(f"Unknown RULER task {task_name!r}")


def string_match_all(answer: str, references: List[str]) -> float:
    """Official string_match_all metric: fraction of reference strings present."""
    if not references:
        return 0.0
    hits = sum(1 for r in references if r.lower() in answer.lower())
    return hits / len(references)
