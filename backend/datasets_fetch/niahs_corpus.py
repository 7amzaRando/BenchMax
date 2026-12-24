"""Download Paul Graham essays as haystack corpus for the NIAHS benchmark."""
from __future__ import annotations

import re

from backend.datasets_fetch import common

ESSAY_INDEX_URL = "http://paulgraham.com/articles.html"
ESSAY_BASE_URL = "http://paulgraham.com/"
_HEADERS = {"User-Agent": "BenchMax-NIAHS/1.0"}


def strip_html(text: str) -> str:
    text = re.sub(r'<script[^>]*>.*?</script>', '', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<p[^>]*>', '\n\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'&amp;', '&', text)
    text = re.sub(r'&lt;', '<', text)
    text = re.sub(r'&gt;', '>', text)
    text = re.sub(r'&quot;', '"', text)
    text = re.sub(r'&#\d+;', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def _fetch_essay_links(cancel=None) -> list[str]:
    text = common.download_text(
        ESSAY_INDEX_URL, cancel=cancel, timeout=30, headers=_HEADERS)
    links = re.findall(r'href="([a-z]\w*\.html)"', text)
    seen = set()
    unique = []
    for link in links:
        if link not in seen and link != "index.html":
            seen.add(link)
            unique.append(link)
    return unique


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    progress(f"Fetching essay index from {ESSAY_INDEX_URL} ...")
    links = _fetch_essay_links(cancel=cancel)
    progress(f"  Found {len(links)} essay links.")

    paragraphs = []
    for i, link in enumerate(links):
        common.check_cancel(cancel)
        url = ESSAY_BASE_URL + link
        try:
            text = strip_html(common.download_text(
                url, cancel=cancel, timeout=30, headers=_HEADERS))
            if len(text) > 200:
                paragraphs.append(text)
                if (i + 1) % 10 == 0:
                    progress(f"  Fetched {i+1}/{len(links)} essays ({sum(len(p) for p in paragraphs):,} chars so far)...")
        except common.FetchCancelled:
            raise
        except Exception as e:
            progress(f"  Warning: failed to fetch {link}: {e}")

    corpus = "\n\n".join(paragraphs)
    progress(f"  Total corpus: {len(corpus):,} characters (~{len(corpus)//4:,} tokens)")
    out_path = common.out(target_dir, "data/niahs_corpus.json")
    common.write_json(out_path, {"corpus": corpus}, indent=None, ensure_ascii=False)
    progress(f"Saved corpus to {out_path}")
