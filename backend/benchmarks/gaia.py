"""GAIA benchmark — General AI Assistants (validation set).

GAIA evaluates models on real-world questions requiring multi-step reasoning,
tool use (web search, file parsing, calculation), and autonomous problem solving.

Official-protocol implementation (gaia-benchmark/leaderboard):
- Tools: calculator (safe AST math), search (real web search: Wikipedia +
  DuckDuckGo, no API key), fetch_url (reads a page as text), python (runs in the
  benchmax-sandbox Docker image, network blocked).
- System prompt is the official GAIA prompt verbatim (FINAL ANSWER template),
  plus the tools spec sent natively in the request (OpenAI tool calling);
  a prompt-fence ```tool protocol is kept as an automatic fallback when the
  serving stack rejects native tools (remembered per run).
- Scoring is the official question_scorer (see gaia_scorer.py): numbers /
  comma-separated lists / normalized strings. A response without the
  "FINAL ANSWER:" marker scores 0 — strict official grading, no mercy
  fallback — so numbers are comparable to the leaderboard methodology.
- Questions with an attachment are now answerable: the 38 files were fetched into
  data/gaia_attachments/ (scripts/fetch_gaia_attachments.py; needs an HF account
  that accepted the GAIA terms). Images go to vision-capable models as base64
  image inputs; spreadsheets/pdf/docx/zip/etc. are extracted to text and injected
  into the turn-0 user message. The three .mp3 questions (audio) are skipped
  with skip_reason="audio_attachment" — we have no transcription path. Samples
  whose attachment file is absent (not downloaded) are skipped with
  skip_reason="attachment_required".
"""
import ast
import base64
import json
import operator
import re
import html
import asyncio
import logging
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote, parse_qs, unquote, urlparse, urljoin
from typing import Any, Dict, List, Optional

import httpx

from backend.benchmarks.multi_turn_base import MultiTurnBenchmark
from backend.benchmarks.scoring import answer_text
from backend.benchmarks.gaia_scorer import question_scorer
from backend.paths import dataset_load_dirs
from backend.sandbox.safe_executor import run_python_in_sandbox

logger = logging.getLogger(__name__)
# Saved real helpers so we can detect when tests/proxies monkeypatch httpx and
# keep that injection point working (see _pinned_stream / _pinned_get below).
_ORIG_HTTPX_STREAM = httpx.stream
_ORIG_HTTPX_GET = httpx.get
_UA = "BenchMax/2.0 (local LLM benchmark app)"
# fetch_url documents are served by sites that routinely reject bot-like UAs —
# a full browser UA materially widens what the model can read.
_BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
# Markers of anti-bot / challenge shells masquerading as HTTP 200 pages.
_BLOCKED_MARKERS = (
    "client challenge",
    "just a moment",
    "attention required",
    "cf-chl",
    "challenge-platform",
    "access denied",
    "captcha",
    "checking your browser",
)
_ATTACHMENT_SUBDIR = "gaia_attachments"

# Safe math operators for calculator tool
_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_eval(expr: str) -> float:
    """Evaluate a math expression safely (no imports, no function calls).

    Pow operands are range-checked so a model-emitted ``9**9**9**9`` can't
    balloon into a multi-gigabyte bignum before the except clause runs.
    """
    tree = ast.parse(expr.strip(), mode="eval")

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return node.value
            raise ValueError(f"Not a number: {node.value!r}")
        elif isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                base = _eval(node.left)
                exp = _eval(node.right)
                if abs(exp) > 100 or abs(base) > 10**12:
                    raise ValueError("Pow operand too large")
                if abs(exp) >= 2 and abs(base) > 10**6:
                    result = abs(base) ** abs(exp)
                    if result > 10**15:
                        raise ValueError("Pow result too large")
                return operator.pow(base, exp)
            op = _SAFE_OPS.get(type(node.op))
            if op is None:
                raise ValueError(f"Unsupported operator: {type(node.op).__name__}")
            return op(_eval(node.left), _eval(node.right))
        elif isinstance(node, ast.UnaryOp):
            op = _SAFE_OPS.get(type(node.op))
            if op is None:
                raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}")
            return op(_eval(node.operand))
        else:
            raise ValueError(f"Unsupported expression: {type(node).__name__}")

    return _eval(tree)



def _attachment_kind(file_name: str) -> str:
    ext = Path(file_name).suffix.lower()
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
        return "image"
    if ext in {".mp3", ".m4a", ".wav", ".ogg"}:
        return "audio"
    if ext in {".xlsx", ".xls", ".xlsm"}:
        return "spreadsheet"
    if ext in {".csv", ".tsv", ".parquet"}:
        return "table"
    if ext == ".pdf":
        return "pdf"
    if ext in {".docx", ".pptx", ".doc", ".ppt"}:
        return "office"
    if ext == ".zip":
        return "archive"
    return "text"  # .txt/.md/.py/.jsonld/.xml/.pdb/.yaml/...


def _extract_spreadsheet(path: Path) -> str:
    import pandas as pd
    try:
        sheets = pd.read_excel(path, sheet_name=None, nrows=200)
    except Exception as e:
        return f"(could not read spreadsheet: {e})"
    parts = []
    for name, df in list(sheets.items())[:10]:
        parts.append(f"### Sheet {name!r} ({df.shape[0]} rows x {df.shape[1]} cols)\n"
                     + df.head(200).to_csv(index=False))
    return "\n\n".join(parts)[:12000]


def _extract_zip(path: Path) -> Optional[str]:
    import io
    import pandas as pd
    out: List[str] = []
    try:
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist()[:40]:
                low = n.lower()
                try:
                    if low.endswith(".xlsx") or low.endswith(".xls"):
                        sheets = pd.read_excel(io.BytesIO(zf.read(n)),
                                               sheet_name=None, nrows=200)
                        for nm, df in list(sheets.items())[:5]:
                            out.append(f"### {n} / sheet {nm!r}\n"
                                       + df.head(200).to_csv(index=False))
                    elif low.endswith((".txt", ".md", ".xml", ".json", ".jsonld",
                                       ".yaml", ".yml", ".py", ".pdb")):
                        out.append(f"### {n}\n"
                                   + zf.read(n).decode("utf-8", errors="replace")[:4000])
                except Exception as e:
                    out.append(f"### {n}: unreadable ({e})")
    except Exception as e:
        return f"(could not read zip: {e})"
    return "\n\n".join(out)[:14000] or None


def _extract_office(path: Path) -> Optional[str]:
    # .docx/.pptx are zip+XML: pull text from w:t / a:t runs without extra deps.
    try:
        texts: List[str] = []
        with zipfile.ZipFile(path) as zf:
            for n in zf.namelist():
                if not n.endswith(".xml"):
                    continue
                if not (n.startswith("word/") or n.startswith("ppt/slides/")):
                    continue
                blob = zf.read(n).decode("utf-8", errors="replace")
                runs = re.findall(r"<[^>]*\bt[^>]*>([^<]*)</[^>]*t[^>]*>", blob)
                if runs:
                    texts.append(" ".join(r for r in runs if r.strip()))
        return " ".join(texts)[:12000] or None
    except Exception as e:
        return f"(could not read office document: {e})"


def _extract_attachment_text(path: Path, kind: str) -> Optional[str]:
    """Best-effort text extraction for text-like attachments. Never raises."""
    try:
        if kind in ("spreadsheet", "table"):
            if path.suffix.lower() in (".xlsx", ".xls", ".xlsm"):
                return _extract_spreadsheet(path)
            return path.read_text(encoding="utf-8", errors="replace")[:12000]
        if kind == "pdf":
            from pypdf import PdfReader
            reader = PdfReader(str(path))
            return "\n".join((p.extract_text() or "") for p in reader.pages)[:12000]
        if kind == "office":
            return _extract_office(path)
        if kind == "archive":
            return _extract_zip(path)
        return path.read_text(encoding="utf-8", errors="replace")[:12000]
    except Exception as e:
        return f"(could not read attachment: {e})"


def _attachment_for(sample_row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    file_name = sample_row.get("file_name", "") or ""
    if not file_name:
        return None
    rel = sample_row.get("file_path") or file_name
    # Attachments are user-installed, so they may live in any loader folder
    # (ROOT/data in a frozen build), never only next to the bundled code.
    for data_dir in dataset_load_dirs():
        att_dir = data_dir / _ATTACHMENT_SUBDIR
        p = att_dir / rel
        if not p.exists():
            p = att_dir / file_name  # tolerate layout drift
        if p.exists():
            return {"path": str(p), "name": file_name, "kind": _attachment_kind(file_name)}
    return None


def _image_b64(path: str) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except Exception:
        return None



def _strip_html(text: str) -> str:
    """Remove scripts/styles/tags and collapse whitespace to plain text."""
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>", " ",
                  text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _wiki_search(query: str, limit: int = 5) -> List[str]:
    r = httpx.get(
        "https://en.wikipedia.org/w/api.php",
        params={"action": "query", "list": "search",
                "srsearch": query[:300], "srlimit": str(limit), "format": "json"},
        headers={"User-Agent": _UA}, timeout=10.0,
    )
    r.raise_for_status()
    out = []
    for hit in r.json().get("query", {}).get("search", []):
        title = hit.get("title", "")
        snippet = _strip_html(hit.get("snippet", ""))
        out.append(f"- [Wikipedia] {title}: {snippet} "
                   f"(https://en.wikipedia.org/wiki/{quote(title)})")
    return out


def _ddg_url(raw: str) -> str:
    """DuckDuckGo html results wrap outbound links in a redirector with a uddg= param."""
    if "uddg=" not in raw:
        return raw
    try:
        q = parse_qs(urlparse(raw).query)
        return unquote(q.get("uddg", [raw])[0])
    except Exception:
        return raw


def _ddg_search(query: str, limit: int = 5) -> List[str]:
    r = httpx.get(
        "https://html.duckduckgo.com/html/",
        params={"q": query[:300]},
        headers={"User-Agent": _UA}, timeout=10.0,
    )
    r.raise_for_status()
    out = []
    for block in r.text.split('class="result__a"')[1:]:
        m = re.match(r'[^>]*href="([^"]+)"[^>]*>([\s\S]*?)</a>', block)
        if not m:
            continue
        url = _ddg_url(m.group(1))
        title = _strip_html(m.group(2))
        snip_m = re.search(r'result__snippet[^>]*>([\s\S]*?)</(?:a|div)>', block)
        snippet = _strip_html(snip_m.group(1)) if snip_m else ""
        out.append(f"- [Web] {title}: {snippet} ({url})")
        if len(out) >= limit:
            break
    return out


def _web_search(query: str) -> str:
    """Real web search: Wikipedia (structured) + DuckDuckGo (general). Never raises."""
    query = (query or "").strip()
    if not query:
        return "search: empty query"
    results: List[str] = []
    errors: List[str] = []
    try:
        results.extend(_wiki_search(query))
    except Exception as e:
        errors.append(f"wikipedia: {e}")
    try:
        results.extend(_ddg_search(query))
    except Exception as e:
        errors.append(f"duckduckgo: {e}")
    if not results:
        if errors:
            return "Search unavailable (" + "; ".join(errors) + ")"
        return f"No results found for '{query}'"
    return "\n".join(results[:6])[:3000]


def _ssrf_check(url: str) -> Optional[str]:
    """SSRF guard for fetch_url: None when the URL is safe to fetch, else a reason.

    Delegates to the shared `_resolve_validated_target` guard, which resolves
    ALL A/AAAA records (not just the first IPv4 answer) and rejects the URL if
    ANY address is private / loopback / link-local / reserved / multicast /
    unspecified. Applied to the initial URL, every redirect hop, and the
    Wayback snap_url. An unresolvable host is rejected (fail closed).

    DNS rebinding is defeated at connect time: `_pinned_stream` / `_pinned_get`
    connect to the validated IP with the original Host header and TLS SNI, so
    httpx never re-resolves the hostname. No residual TOCTOU on the fetch path.
    """
    try:
        from backend.ops.datasets import _resolve_validated_target
        _resolve_validated_target(url, allow_loopback=False)
    except ValueError as e:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return f"only http:// or https:// URLs are allowed (got {parsed.scheme or 'none'})"
        return str(e)
    return None


@contextmanager
def _pinned_stream(url: str, *, headers: dict, timeout: float,
                   follow_redirects: bool = False):
    """Stream a GET pinned to a validated IP, preserving the original URL.

    If a test/proxy monkeypatched ``httpx.stream`` we keep that as the injection
    point (calling it with the original URL); only the real transport is pinned.
    """
    if httpx.stream is not _ORIG_HTTPX_STREAM:
        with httpx.stream("GET", url, headers=headers, timeout=timeout,
                          follow_redirects=follow_redirects) as r:
            yield r
        return
    from backend.ops.datasets import _pinned_client
    with _pinned_client(url, allow_loopback=False, timeout=timeout) as client:
        with client.stream("GET", url, headers=headers,
                           follow_redirects=follow_redirects) as r:
            yield r


def _pinned_get(url: str, **kwargs):
    """GET pinned to a validated IP; honors monkeypatched httpx.get like above."""
    if httpx.get is not _ORIG_HTTPX_GET:
        return httpx.get(url, **kwargs)
    from backend.ops.datasets import _pinned_client
    timeout = kwargs.pop("timeout", 10.0)
    with _pinned_client(url, allow_loopback=False, timeout=timeout) as client:
        return client.get(url, **kwargs)


def _fetch_page_text(url: str, user_agent: str, timeout: float) -> str:
    """Fetch one page; returns stripped text. Raises on error/block (caller handles).

    SSRF-guarded: the initial URL and every redirect Location are re-validated
    with _ssrf_check. Redirects are followed manually (max 5 hops) because
    httpx's follow_redirects would skip the per-hop check.
    """
    current = url
    hops = 0
    while True:
        reason = _ssrf_check(current)
        if reason:
            raise RuntimeError(f"blocked: {reason}")
        with _pinned_stream(current, headers={"User-Agent": user_agent},
                            timeout=timeout, follow_redirects=False) as r:
            if r.status_code in (301, 302, 303, 307, 308):
                location = r.headers.get("location")
                if not location:
                    raise RuntimeError("redirect without a Location header")
                hops += 1
                if hops > 5:
                    raise RuntimeError("too many redirects (max 5)")
                current = urljoin(current, location)
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}")
            ctype = r.headers.get("content-type", "")
            if not any(t in ctype for t in ("html", "text", "json", "xml")):
                raise RuntimeError(f"unsupported content-type '{ctype}'")
            chunks = b""
            for chunk in r.iter_bytes():
                chunks += chunk
                if len(chunks) > 300_000:
                    break
            text = chunks.decode(r.encoding or "utf-8", errors="replace")
        break
    plain = _strip_html(text)
    low = plain.lower()[:2000]
    if any(m in low for m in _BLOCKED_MARKERS):
        raise RuntimeError("anti-bot challenge / blocked page")
    if not plain:
        raise RuntimeError("(empty page)")
    return plain


def _wayback_fetch(url: str) -> Optional[str]:
    """Fallback via the Internet Archive's Wayback Machine. None when unavailable."""
    try:
        r = _pinned_get("https://archive.org/wayback/available",
                        params={"url": url},
                        headers={"User-Agent": _BROWSER_UA}, timeout=10.0)
        snapshot = (r.json().get("archived_snapshots") or {}).get("closest") or {}
        snap_url = snapshot.get("url")
        if not snap_url:
            return None
        # id_ suffix returns the original archived payload, not the Wayback chrome.
        if not snap_url.endswith("id_") and "/web/" in snap_url:
            ts = snap_url.split("/web/", 1)[1].split("/", 1)[0]
            snap_url = f"https://web.archive.org/web/{ts}id_/{url}"
        # The snap_url comes from an archive.org response — validate it with the
        # same SSRF guard before fetching (it is a redirect target like any other).
        snap_reason = _ssrf_check(snap_url)
        if snap_reason:
            logger.info("wayback snapshot blocked for %s: %s", url, snap_reason)
            return None
        text = _fetch_page_text(snap_url, _BROWSER_UA, timeout=20.0)
        return f"(Wayback Machine snapshot of {url})\n{text[:5000]}"
    except Exception as e:
        logger.info("wayback fallback failed for %s: %s", url, e)
        return None


def _fetch_url(url: str) -> str:
    """Fetch a page and return its readable text (truncated). Never raises.

    Falls back to a Wayback Machine snapshot when the live page errors out or
    is an anti-bot challenge shell — paywalled/JS-walled documents are then
    still readable. Genuinely blocked documents return an explicit marker so
    the model knows access is unavailable rather than "the answer doesn't
    exist".
    """
    url = (url or "").strip()
    if not re.match(r"^https?://", url):
        return "fetch_url: only http:// or https:// URLs are allowed"
    blocked = _ssrf_check(url)
    if blocked:
        return f"fetch_url: blocked — {blocked}"
    try:
        text = _fetch_page_text(url, _BROWSER_UA, timeout=15.0)
        return text[:5000]
    except Exception as direct_err:
        if str(direct_err).startswith("blocked:"):
            # SSRF guard tripped (incl. redirect hops) — do not hand the
            # internal URL to archive.org either.
            return f"fetch_url: {direct_err}"
        wb = _wayback_fetch(url)
        if wb:
            return wb
        return (f"fetch_url: document unavailable ({direct_err}); "
                f"not archived in the Wayback Machine either. "
                f"Answer from search snippets if they contain the fact.")


def _extract_final_answer_official(assistant_text: str) -> str:
    """Text after the LAST 'FINAL ANSWER:' marker (official GAIA protocol)."""
    matches = list(re.finditer(r"FINAL ANSWER\s*:\s*(.+)", assistant_text, re.IGNORECASE))
    if not matches:
        return ""
    return matches[-1].group(1).strip()


def _iter_tool_json(text: str):
    """Yield tool-call dicts ({"name": ...}) from JSON embedded in text.

    Uses a real JSON decoder so nested braces inside arguments parse: the old
    ``\\{[^{}]*"name"...[^{}]*\\}`` regex cut the object off at the first
    argument brace and silently dropped the call. Accepts a single object, an
    array of objects, or several objects in prose.
    """
    decoder = json.JSONDecoder()
    idx = 0
    while True:
        start = text.find("{", idx)
        if start == -1:
            return
        try:
            obj, end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            idx = start + 1
            continue
        idx = end
        for item in (obj if isinstance(obj, list) else [obj]):
            if isinstance(item, dict) and "name" in item:
                yield item


# Tool definitions exposed to the model
GAIA_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Evaluate a mathematical expression. Supports +, -, *, /, //, %, **. Returns a number.",
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "The math expression to evaluate, e.g. '2 + 2' or '(3.14 * 10**2) / 4'"
                    }
                },
                "required": ["expression"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": "Search the web. Returns the top results from Wikipedia (title + snippet) and DuckDuckGo (title + snippet + URL). Use this for any factual lookup; follow up with fetch_url to read a specific page.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query, e.g. 'year Eiffel Tower completed'"
                    }
                },
                "required": ["query"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch a web page and return its readable text content (truncated to 5000 chars). Use after search to read the actual page that contains the answer. Automatically falls back to a Wayback Machine snapshot if the live page is blocked/JS-walled; the result will say so. If both fail, answer from search snippets instead of saying it can't be accessed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "The http(s) URL to fetch"
                    }
                },
                "required": ["url"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "python",
            "description": "Run Python 3 code in a sandbox (no network, 10s timeout). Returns stdout, stderr and the exit code. Use for math, parsing, decoding, checksums, unit conversions — anything easier to compute than to reason about.",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {
                        "type": "string",
                        "description": "The Python source to run"
                    }
                },
                "required": ["code"]
            }
        }
    },
]


class GAIABenchmark(MultiTurnBenchmark):
    """GAIA — General AI Assistants benchmark (validation set).

    Evaluates multi-step reasoning with tool use. The model receives a question
    and must use calculator and search tools across multiple turns to reach
    the answer.
    """

    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "gaia_full.json",
            fetch_hint="Install via the dataset installer or run scripts/fetch_gaia.py",
        )
        raw = self._load_json_cached(path)
        # Map fetched rows onto the MultiTurnBenchmark sample schema. This
        # also guarantees the turn-0 request starts with a user message —
        # strict chat templates (e.g. ornith) reject user-less histories
        # with "No user query found in messages".
        return [{
            "task_id": s.get("task_id", f"gaia/{i}"),
            "turns": [{"role": "user", "content": s.get("question", "")}],
            "ground_truth": s.get("answer", ""),
            "tools": GAIA_TOOLS,
            "max_turns": 20,
            # gbench/reference-agent pattern: on cap or empty reasoning turn,
            # one closing turn with tools withdrawn is appended automatically.
            "final_answer_nudge": True,
            "category": s.get("category", "unknown"),
            "level": s.get("level", ""),
            "year": s.get("year", ""),
            "file_name": s.get("file_name", ""),
            "file_path": s.get("file_path", ""),
            "attachment": _attachment_for(s),
        } for i, s in enumerate(raw)]

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        """Skip attachment questions we cannot support.

        Supported attachments (files in data/gaia_attachments/) are answered
        with the file in context. Two kinds are skipped: audio (.mp3 — we have
        no transcription path) and samples whose file was never downloaded.
        """
        file_name = sample.get("file_name") or ""
        if file_name:
            prompt = sample["turns"][0]["content"] if sample.get("turns") else ""
            att = sample.get("attachment")
            if att is None:
                return self._result(
                    prompt,
                    {"elapsed_time": 0.0, "tps": 0.0, "ttft": 0.0,
                     "thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 0},
                    correct=False,
                    error_message=(
                        f"Skipped: attachment '{file_name}' not downloaded — run "
                        "scripts/fetch_gaia_attachments.py (HF account with GAIA terms)"
                    ),
                    scoring_details={
                        "skipped": True,
                        "skip_reason": "attachment_required",
                        "attachment": file_name,
                        "category": sample.get("category", "unknown"),
                        "turns": [],
                    },
                )
            if att.get("kind") == "audio":
                return self._result(
                    prompt,
                    {"elapsed_time": 0.0, "tps": 0.0, "ttft": 0.0,
                     "thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 0},
                    correct=False,
                    error_message=(
                        f"Skipped: '{file_name}' is an audio attachment — BenchMax has "
                        "no transcription model for it"
                    ),
                    scoring_details={
                        "skipped": True,
                        "skip_reason": "audio_attachment",
                        "attachment": file_name,
                        "category": sample.get("category", "unknown"),
                        "turns": [],
                    },
                )
        return await super().evaluate_sample(sample, params, model_name)

    async def evaluate_turn(
        self,
        turn_idx: int,
        conversation: List[Dict[str, str]],
        sample: Dict[str, Any],
        params: Dict[str, Any],
        model_name: str,
    ) -> Dict[str, Any]:
        """Process a single conversation turn.

        Sends the full conversation history to the model with tool definitions.
        Parses the response for tool calls.
        """
        # Build messages array with full conversation history
        messages = list(conversation)  # copy to avoid mutation

        images: Optional[List[str]] = None

        # Attach the file content/image on the first turn only.
        if turn_idx == 0:
            att = sample.get("attachment")
            if att:
                if att.get("kind") == "image":
                    img_b64 = _image_b64(att["path"])
                    if img_b64:
                        images = [img_b64]
                    else:
                        logger.warning("GAIA: could not read attachment %s", att["path"])
                else:
                    att_text = _extract_attachment_text(Path(att["path"]), att["kind"])
                    if att_text:
                        last = messages[-1]
                        q = last.get("content", "")
                        block = (
                            f"\n\nAttached file {att['name']} — its contents "
                            f"(extracted to text):\n```\n{att_text}\n```"
                        )
                        messages[-1] = {**last, "content": f"{q}{block}"}
        # The system prompt is re-inserted EVERY turn: `conversation` only
        # stores agent/user/tool messages, so a turn-0-only insert would drop
        # the FINAL ANSWER template after the first tool call and make correct
        # answers unparseable.
        tools = sample.get("tools") or GAIA_TOOLS
        tools_desc = self._format_tools_for_prompt(tools)
        system_msg = {
            "role": "system",
            "content": (
                "You are a general AI assistant. I will ask you a question. "
                "Report your thoughts, and finish your answer with the following template:\n"
                "FINAL ANSWER: [YOUR FINAL ANSWER]\n\n"
                "YOUR FINAL ANSWER should be a number OR as few words as possible OR a "
                "comma separated list of numbers and/or strings. If you are asked for a "
                "number, don't use comma to write your number neither use units such as $ or "
                "percent sign unless specified otherwise. If you are asked for a string, "
                "don't use articles, neither abbreviations (e.g. for cities), and write the "
                "digits in plain text unless specified otherwise.\n\n"
                "You have access to the following tools. Use them by calling them "
                "directly — they are provided in the request:\n\n"
                f"{tools_desc}\n\n"
                "If your serving stack does not support native tool calling, output a "
                "JSON block on its own line instead:\n"
                '```tool\n{"name": "tool_name", "arguments": {"param": "value"}}\n```\n\n'
                "You will then receive the tool result as the next message — read it carefully. "
                "You may call tools as many times as you need. If a tool returns an error or no "
                "information, do not make up the answer — search differently or reason from what "
                "you actually found.\n\n"
                "When you have the final answer, output it on a new line as:\n"
                "FINAL ANSWER: <your answer>"
            ),
        }
        messages.insert(0, system_msg)

        # Native tool calling first (like the official GAIA agents); if the
        # server rejects the tools payload we fall back to the prompt-fence
        # protocol for the rest of this run (see except path below). In the
        # final-answer closing turn (sample["_final_answer_turn"]), tools are
        # withdrawn entirely — answer only, mirroring the reference agent.
        withdraw_tools = bool(sample.get("_final_answer_turn"))
        native_tools = getattr(self, "_native_tools_ok", True) and not withdraw_tools
        tools_arg = (sample.get("tools") or GAIA_TOOLS) if native_tools else None
        try:
            gen = await self._generate_chat(
                messages,
                params,
                model_name,
                tools=tools_arg,
                images=images,
            )
        except RuntimeError as e:
            msg = str(e).lower()
            if native_tools and "tool" in msg and any(
                s in msg for s in ("400", "not support", "unsupported", "unknown", "invalid")
            ):
                logger.warning(
                    "Server rejected native tools (%s); falling back to prompt-fence "
                    "protocol for the rest of this run", e)
                self._native_tools_ok = False
                gen = await self._generate_chat(messages, params, model_name, images=images)
            else:
                raise

        response = answer_text(gen)[0]

        # Prefer native tool calls (structured, ids for the conversation);
        # fall back to parsing the ```tool fence from the text.
        native = gen.get("tool_calls") or []
        if native:
            tool_calls = [{
                "id": tc.get("id"),
                "name": tc.get("function", {}).get("name", ""),
                "arguments": tc.get("function", {}).get("arguments") or {},
                "native": True,
            } for tc in native]
            assistant_tool_calls = [{
                "id": tc.get("id"),
                "type": "function",
                "function": {
                    "name": tc.get("function", {}).get("name", ""),
                    "arguments": tc.get("function", {}).get("raw_arguments", "{}"),
                },
            } for tc in native]
        else:
            fence_calls = self._parse_tool_calls(response)
            tool_calls = [{**c, "id": f"call_{i}", "native": False}
                          for i, c in enumerate(fence_calls)]
            assistant_tool_calls = None

        # Check if model indicated it's done (FINAL ANSWER or legacy "Answer:" line)
        done = bool(
            re.search(r"FINAL ANSWER\s*:", response, re.IGNORECASE)
            or re.search(r"(?:^|\n)\s*Answer:\s*", response, re.IGNORECASE)
        )

        return {
            "response": response,
            "tool_calls": tool_calls if tool_calls else None,
            "assistant_tool_calls": assistant_tool_calls,
            "done": done,
            "gen": gen,
        }

    def _format_tools_for_prompt(self, tools: List[Dict]) -> str:
        """Format tool definitions into a human-readable prompt string."""
        lines = []
        for tool in tools:
            func = tool.get("function", tool)
            name = func.get("name", "unknown")
            desc = func.get("description", "")
            params = func.get("parameters", {}).get("properties", {})
            required = func.get("parameters", {}).get("required", [])

            lines.append(f"- {name}: {desc}")
            for pname, pinfo in params.items():
                req = "(required)" if pname in required else "(optional)"
                lines.append(f"    {pname}: {pinfo.get('description', '')} {req}")
        return "\n".join(lines)

    def _parse_tool_calls(self, response: str) -> List[Dict[str, Any]]:
        """Parse tool calls from model response.

        Looks for JSON blocks in ```tool ... ``` fences, or bare JSON objects
        with "name" and "arguments" keys.
        """
        tool_calls = []

        # Strategy 1: ```tool ... ``` blocks. The closing fence may hug the
        # JSON (no newline before it), and the body may hold nested braces.
        for match in re.finditer(r"```tool\s*\n?(.*?)```", response, re.DOTALL):
            for call in _iter_tool_json(match.group(1)):
                tool_calls.append({
                    "name": call["name"],
                    "arguments": call.get("arguments", {}),
                })

        # Strategy 2: bare JSON objects with name/arguments (if no fenced blocks found)
        if not tool_calls:
            for call in _iter_tool_json(response):
                tool_calls.append({
                    "name": call["name"],
                    "arguments": call.get("arguments", {}),
                })

        return tool_calls

    async def execute_tools(
        self,
        tool_calls: List[Dict[str, Any]],
        sample: Dict[str, Any],
    ) -> List[Dict[str, str]]:
        """Execute tool calls and return tool result messages.

        Native tool calls (from gen["tool_calls"]) produce schema-valid
        {"role": "tool", "tool_call_id": ...} messages paired with the assistant
        tool_calls message. Fence-mode fallback calls produce role:"user"
        messages instead (a bare role:"tool" message answers nothing and is
        rejected by strict chat templates).

        Tools: calculator (safe AST math), search (real web search: Wikipedia +
        DuckDuckGo), fetch_url (read a page as text), python (benchmax-sandbox).
        """
        results = []
        for i, call in enumerate(tool_calls):
            name = call.get("name", "")
            args = call.get("arguments", {})
            native = bool(call.get("native"))
            tool_id = call.get("id") or f"call_{i}"

            if name == "calculator":
                expression = args.get("expression", "")
                try:
                    value = _safe_eval(expression)
                    # Format nicely: int if whole number, else float
                    if isinstance(value, float) and value == int(value):
                        value = int(value)
                    content = f"calculator({expression}) = {value}"
                except Exception as e:
                    content = f"calculator({expression}) error: {e}"

            elif name == "search":
                query = args.get("query", "")
                result_text = await asyncio.to_thread(_web_search, query)
                content = f"search({query}) =\n{result_text}"

            elif name == "fetch_url":
                url = args.get("url", "")
                result_text = await asyncio.to_thread(_fetch_url, url)
                content = f"fetch_url({url}) =\n{result_text}"

            elif name == "python":
                code = args.get("code", "")
                res = await asyncio.to_thread(run_python_in_sandbox, code, 10.0)
                if res.get("ok"):
                    stdout = res.get("stdout", "")
                    content = f"python exit_code=0\nstdout:\n{stdout}"
                else:
                    content = (
                        f"python exit_code={res.get('exit_code')}\n"
                        f"stderr:\n{res.get('stderr')}\nstdout:\n{res.get('stdout', '')}"
                    )

            else:
                content = f"Error: Unknown tool '{name}'"

            if native:
                # Native mode: answer the assistant's tool_calls message with a
                # properly-id'd tool message (valid OpenAI chat schema — strict
                # Jinja templates accept this and nothing else).
                results.append({
                    "role": "tool",
                    "tool_call_id": tool_id,
                    "name": name,
                    "content": content,
                })
            else:
                # Fence fallback: no assistant tool_calls exist, so role="tool"
                # would be schema-invalid for strict templates — wrap it as a
                # plain user message instead.
                results.append({
                    "role": "user",
                    "content": f"Tool result for {name}:\n{content}",
                })

        return results

    def score(
        self,
        sample: Dict[str, Any],
        conversation: List[Dict[str, str]],
        final_response: str,
    ) -> Dict[str, Any]:
        """Score the completed conversation.

        Uses the official GAIA protocol exactly: take the text after the LAST
        "FINAL ANSWER:" marker (searching all assistant messages, latest wins),
        and grade with the official question_scorer (quasi exact match — numbers,
        comma/semicolon lists, normalized strings). A response without the
        marker scores 0 — same as the official leaderboard. No mercy fallback,
        no containment leniency, no judge.
        """
        ground_truth = sample.get("ground_truth", "")

        assistant_text = "\n".join(
            msg.get("content", "")
            for msg in conversation
            if msg.get("role") == "assistant"
        )
        extracted = _extract_final_answer_official(assistant_text)

        correct = question_scorer(extracted, ground_truth) if extracted else False

        # Count tool calls (native OpenAI messages and/or fenced ```tool blocks)
        tool_call_count = 0
        for msg in conversation:
            if msg.get("role") == "assistant":
                native = msg.get("tool_calls")
                if native:
                    tool_call_count += len(native)
                else:
                    tool_call_count += len(self._parse_tool_calls(msg.get("content", "")))

        turns_used = len([m for m in conversation if m["role"] == "assistant"])

        cat = sample.get("category", sample.get("level", "unknown"))
        return {
            "correct": correct,
            "score": 1.0 if correct else 0.0,
            "details": {
                "ground_truth": ground_truth,
                "extracted_answer": extracted,
                "turns_used": turns_used,
                "tool_calls_made": tool_call_count,
                "category": cat,
            },
        }
