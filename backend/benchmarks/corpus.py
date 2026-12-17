"""Shared haystack-corpus lookup for the long-context benchmarks (NIAHS, RULER).

Both benchmarks build their haystacks from the same Paul Graham essay corpus
(``data/niahs_corpus.json``), so the "where does the corpus live and how is it
read" rule is defined once here. Each benchmark keeps its own cache and error
hint; only the path resolution and file parsing are shared.
"""

import json
from pathlib import Path

from backend.paths import dataset_install_dir, dataset_load_dirs

CORPUS_FILE = "niahs_corpus.json"


def corpus_path() -> Path | None:
    """Find the haystack corpus, preferring the persistent install folder.

    ``dataset_load_dirs()`` lists the bundled snapshot first, so a corpus the
    user re-fetched into ROOT/data would be shadowed in a frozen build. The
    install folder holds the mutable copy, so it wins; the bundled copy stays
    as a fallback.
    """
    for data_dir in dict.fromkeys([dataset_install_dir(), *dataset_load_dirs()]):
        candidate = data_dir / CORPUS_FILE
        if candidate.exists():
            return candidate
    return None


def read_corpus(error_hint: str = "") -> str:
    """Return the corpus text, or raise FileNotFoundError with an actionable hint."""
    path = corpus_path()
    if path is None:
        msg = f"Corpus not found at {dataset_install_dir() / CORPUS_FILE}."
        if error_hint:
            msg += f" {error_hint}"
        raise FileNotFoundError(msg)
    with open(path, encoding="utf-8") as f:
        return json.load(f)["corpus"]
