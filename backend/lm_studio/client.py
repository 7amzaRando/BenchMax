import time
import asyncio
import hashlib
import json
import re
import threading
import logging
from difflib import SequenceMatcher
from typing import List, Dict, Any, Optional, Tuple, TypedDict
import httpx
from contextlib import aclosing

logger = logging.getLogger(__name__)

# Default per-call stream resilience: bounded connect/write phases, no
# overall cap (long-context prompts need minutes before the first token).
# Transient stream failures are retried STREAM_RETRIES_DEFAULT times per
# generation call (user-configurable per run, see below).
_STREAM_RETRY_BACKOFF_SECS = 2.0

# Deferred-abort completion signals (Loop Lab 2026-12-05, f24 + structural guard).
# A model that is finishing a normal answer says one of these in its reasoning
# tail and/or closes a fenced answer block; a runaway loop does not. Used only
# AFTER the repetition detector fires, to decide whether to cancel the abort.
_DEFER_DONE_MARKER = re.compile(
    r"output generation|proceeds|\(done\)|\*done|all good|all steps verified|"
    r"final answer|i am ready|i will output|"
    r"matches (?:the )?(?:response|requirement)|✅",
    re.I)

#: Bounds for the per-run stream resilience options (user-configurable via
#: Settings → Connection resilience, stored per run, clamped server-side).
STREAM_TIMEOUT_MIN, STREAM_TIMEOUT_MAX = 30.0, 3600.0
STREAM_TIMEOUT_DEFAULT = 300.0
STREAM_RETRIES_MIN, STREAM_RETRIES_MAX = 0, 5
STREAM_RETRIES_DEFAULT = 1


def clamp_stream_opts(stream_timeout=None, stream_retries=None):
    """Validate the stream resilience options, falling back to defaults."""
    try:
        timeout = float(stream_timeout) if stream_timeout is not None else STREAM_TIMEOUT_DEFAULT
    except (TypeError, ValueError):
        timeout = STREAM_TIMEOUT_DEFAULT
    timeout = min(max(timeout, STREAM_TIMEOUT_MIN), STREAM_TIMEOUT_MAX)
    try:
        retries = int(stream_retries) if stream_retries is not None else STREAM_RETRIES_DEFAULT
    except (TypeError, ValueError):
        retries = STREAM_RETRIES_DEFAULT
    retries = min(max(retries, STREAM_RETRIES_MIN), STREAM_RETRIES_MAX)
    return timeout, retries
# Rough chars-per-token heuristic for prompt/token estimates when the API
# omits usage counts (accurate enough for rate display, not for billing).
_TOKEN_CHARS_ESTIMATE = 4


class GenerationResult(TypedDict):
    """Typed return value for generate_completion()/generate_chat_completion()."""

    model_name: str
    raw_response: str
    thinking_content: str
    answer_content: str
    elapsed_time: float
    ttft: float
    tps: float
    prompt_tokens: int
    response_tokens: int
    thinking_tokens: int
    answer_tokens: int
    # Why generation stopped: "stop" | "length" | "repetition" | "" (unknown).
    # "length" means the model was cut off mid-thinking/answer — callers seeing
    # an empty answer_content with stop_reason=="length" know it is a budget cut.
    stop_reason: str
    # Native tool calls assembled from streamed fragments, OpenAI shape
    # (arguments parsed to dict). Empty list when the model used the
    # text-fence protocol instead.
    tool_calls: List[Dict[str, Any]]
    # Expanded observability (all optional; missing signals are None / empty).
    stop_reason_raw: Optional[str]
    usage_raw: Optional[Dict[str, Any]]
    response_id: Optional[str]
    response_model: Optional[str]
    response_created: Optional[int]
    itl_samples: List[float]
    http_requests: int
    stream_reconnects: int
    sse_lines: int
    bytes_received: int
    raw_sse_sha256: Optional[str]
    request_messages: List[Dict[str, Any]]
    tool_stream_ms: float

async def _iter_sse_lines(response, stats: Optional[Dict[str, Any]] = None):
    """Yield decoded SSE lines from an httpx streaming response.

    Single-level generator driven straight off ``aiter_raw()`` — the httpx
    aiter_text/aiter_bytes/aiter_lines chain would leave inner async
    generators un-finalized (GC-time ``athrow`` on a dead loop), which is
    what produced the "Task was destroyed but it is pending" warnings.
    The ``finally`` closes the raw iterator before this generator exits.
    """
    raw = response.aiter_raw()
    buf = b""
    digest = hashlib.sha256() if stats is not None else None
    try:
        async for chunk in raw:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8", "replace")
            if stats is not None:
                stats["bytes_received"] += len(chunk)
                stats["sse_lines"] += chunk.count(b"\n")
                assert digest is not None
                digest.update(chunk)
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.rstrip(b"\r").decode("utf-8", "ignore").strip()
                if line:
                    yield line
        tail = buf.rstrip(b"\r").decode("utf-8", "ignore").strip()
        if tail:
            yield tail
    finally:
        if stats is not None and digest is not None:
            stats["raw_sse_sha256"] = digest.hexdigest()
        await raw.aclose()

class LMStudioClient:
    async def aclose(self):
        """Close every pooled client this instance created (idempotent).

        A client object is reused across several fresh event loops (each
        ``_run_async`` call builds its own), so closing only ``_client`` used
        to leak pools bound to earlier loops. Closing from the *current*
        running loop is safe even for a client created on a now-dead loop —
        the socket is loop-agnostic once the transport close is awaited.
        """
        with self._client_lock:
            clients = list(self._all_clients)
            self._client = None
            self._client_loop = None
            self._closing_clients.clear()
        for client, _loop in clients:
            if client.is_closed:
                continue
            try:
                await client.aclose()
            except RuntimeError:
                # No live loop to drive the transport close (sync caller).
                # The pool is detached from self, so nothing else uses it.
                pass

    def __init__(self, base_url: str = "http://127.0.0.1:1234", api_key: Optional[str] = None):
        base_url = base_url.rstrip("/")
        self.base_url = base_url
        self.api_key = api_key
        self._headers = {"Content-Type": "application/json"}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._client: Optional[httpx.AsyncClient] = None
        self._client_loop = None  # Event loop the pooled client is bound to
        # Every pool ever created by this instance, paired with the loop that
        # created it. Kept so a loop switch can close the abandoned pool
        # instead of leaving its sockets to accumulate. Closed entries are
        # pruned once the registry grows past a small bound.
        self._all_clients: List[Tuple[httpx.AsyncClient, Any]] = []
        self._closing_clients: set = set()  # id() of pools with a close scheduled
        self._client_lock = threading.Lock()
        # Set by the run thread: checked inside the SSE loop so a halt stops an
        # in-flight generation immediately instead of after the full token
        # budget (minutes for reasoning models at ~20-60 tps).
        self._halt_event = None

        # Repetition detection state. Three independent buffers (reasoning /
        # answer-content / tool-call text) so a repetitive thinking block can't
        # abort a normal answer, answer noise can't corrupt reasoning detection,
        # and looping tool-call arguments are caught in their own stream.
        self._rep_buffers = {"reasoning": "", "content": "", "tool": ""}
        self._rep_max_len = 1000     # Max chars to retain per buffer for loop analysis
        self._rep_check_len = 200    # Length of tail gram to check for repeats (200 chars ≈ 50 tokens)
        # f24 config (Loop Lab 2026-12-05 final test): 200-char minimum buffer starts
        # checking earlier than the old 400 while keeping the tail gram meaningful.
        self._rep_min_buf = 200      # Minimum total buffer length before we start checking
        self._rep_sim_threshold = 0.95 # SequenceMatcher ratio for adjacent blocks
        self._repetition_detected = False
        self._rep_trigger: Optional[Dict[str, Any]] = None  # {strategy, phase, consecutive} once confirmed
        self._rep_disabled = False   # Set by operations.py when user disables detection
        self._rep_consecutive = {"reasoning": 0, "content": 0, "tool": 0}  # Consecutive flags per phase (cooldown)
        # Loop Lab (2026-11-30): required=2 for both phases (confirm2 config) doubles
        # detection recall (0.10 vs 0.05) at the same FP rate (13.65/1000) with
        # zero score-flip FPs, per the 3333-trace merged-corpus sweep. The
        # previous 3/4 thresholds were over-conservative and missed half the
        # genuine loops. Strategy D stays disabled in reasoning (retrospective
        # 2026-11-24): enabling it raises recall to 0.25 but introduces 35
        # score-flip FPs on enumeration traces.
        self._rep_required_reasoning = 2  # Thinking-phase confirm threshold
        self._rep_required_content = 2    # Answer/code phase confirm threshold
        self._rep_grace_content = 100    # Chars of answer skipped before content-phase checks begin
        self._rep_content_seen = 0        # Total content chars ingested (drives the grace window)
        self._rep_chars_since_check = {"reasoning": 0, "content": 0, "tool": 0}
        # Caches for the hot per-check path: normalized view keyed by exact
        # buffer, and the split word list keyed by exact normalized text.
        self._rep_view = None
        self._rep_words = None
        # Check every N characters ingested per phase, not every N stream
        # chunks: SSE chunk size varies wildly between providers, so a
        # chunk-based cadence made detection latency depend on the server.
        # Incoming text is sliced to this size, so 1-char and 1,000-char
        # deltas produce identical checks. 20 chars ≈ 5 tokens: the 2/2-check
        # confirmation window is ~40 chars of persistence.
        self._rep_check_chars = 20
        # Strategy D in the reasoning phase. Disabled 2026-11-25: reasoning
        # traces repeat enumeration phrasing while their state advances (all 77
        # reasoning-phase D rejections had zero answer tokens). Kept as an
        # attribute so regression tests can replay the pre-fix behaviour.
        self._rep_shingle_reasoning = False
        # Strategy D globally. Disabled 2026-12-05 (f24): the Loop Lab guard
        # search showed D adds no holdout recall the guard can keep while it
        # feeds score-flip FPs. Kept as an attribute for regression replay.
        self._rep_shingle_enabled = False
        # Strategy P globally. Disabled 2026-12-05 (f24): the guarded f24
        # config reaches higher holdout recall without it.
        self._rep_p_enabled = False
        # Strategy C fragment occurrences required. f24 uses 2 (was 3).
        self._rep_c_min = 2
        # Strategy A occurrences required in the reasoning phase. f24 uses 1:
        # the raw-tail guard below is disabled when this is < 2. A single
        # restatement of a formula/plan is still the normal-reasoning case the
        # deferred-abort guard handles (it cancels the abort when the answer
        # completes), so the detector itself no longer needs the 2x margin.
        self._rep_a_reasoning_min = 1
        # Strategy B (adjacent 200-char similarity >= 0.95) in the reasoning
        # phase. Disabled 2026-11-27: all 8 reasoning-phase B rejections were
        # step-by-step enumeration/case analysis ("Iteration i=3 ... i=4 ...",
        # "Try Arnold at position 3 ... position 4 ..."), where adjacent blocks
        # are 0.95+ similar because the template repeats while the values advance.
        # A covers verbatim reasoning loops (f24: 1 occurrence in reasoning,
        # 2 elsewhere); C catches 150-char fragments repeated 2+ times. B is reasoning-only by design,
        # so disabling it here means it never runs.
        self._rep_adjacent_reasoning = False
        # Deferred abort (2026-12-05, Loop Lab final test): when the detector
        # fires, do not cut the stream immediately. Consume up to
        # _rep_defer_lookahead chars more; if the model completes a fenced
        # answer (or signals it is done and punctuates), cancel the abort and
        # let the trace finish. Genuine loops never complete an answer, so they
        # stay aborted and still save tokens. Holdout: 0 score flips, 79.5%
        # recall vs 64.7% for the old detector at 2.0 vs 3.1 FP/1000.
        self._rep_defer_enabled = True
        self._rep_defer_lookahead = 2000   # Answer chars consumed after detection before giving up
        self._rep_defer_total_cap = 6000   # Hard cap on all chars consumed while deferring
        self._rep_defer_pending = False    # Detector fired; waiting for the tail decision
        self._rep_defer_muted = False      # Abort was cancelled; stop detecting this generation
        self._rep_defer_seen = 0           # Answer chars consumed since detection
        self._rep_defer_total = 0          # All chars consumed since detection
        self._rep_defer_reasoning: List[str] = []
        self._rep_defer_answer: List[str] = []
        self._tool_call_acc: Dict[int, Dict[str, Any]] = {}  # Native tool calls, keyed by index

        # Model management state: instance_id captured from last load_model() call
        self._loaded_instance_id: Optional[str] = None

        logger.debug(f"[DEBUG] LMStudioClient.__init__: received={base_url} -> stored as '{self.base_url}'")

    def _schedule_stale_close(self, stale: httpx.AsyncClient) -> None:
        """Close a pool left behind by a previous event loop.

        Called from sync code, so ``aclose()`` cannot be awaited directly.
        The *caller's* loop is running and can drive the transport close even
        when the pool was created on a loop that has since been closed;
        scheduling there is what stops sockets piling up across the many
        fresh loops ``_run_async`` creates. The task must be created while a
        loop is running so it completes before that loop is torn down.
        """
        if stale.is_closed:
            return
        key = id(stale)
        with self._client_lock:
            if key in self._closing_clients:
                return
            self._closing_clients.add(key)
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            self._closing_clients.discard(key)
            return  # No loop to close on; aclose() will pick it up later.

        async def _close() -> None:
            try:
                await stale.aclose()
            except RuntimeError:
                pass

        try:
            running_loop.create_task(_close())
        except RuntimeError:
            self._closing_clients.discard(key)

    def _get_client(self) -> httpx.AsyncClient:
        """Lazily create httpx.AsyncClient bound to the current event loop.

        _run_async() creates a fresh event loop per call, and the model-queue
        path reuses one LMStudioClient across load → run → unload. An
        httpx.AsyncClient's connection pool is bound to the loop that created
        it, so reusing it on a new loop crashes on Windows with
        "Event loop is closed" (proactor transport.close → call_soon on the
        dead loop). Detect the loop switch and close the stale pool on the
        new (running) loop, then create a fresh one.
        """
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        stale: List[httpx.AsyncClient] = []
        with self._client_lock:
            client = self._client
            if client is not None and (
                client.is_closed
                or (running_loop is not None and self._client_loop is not None
                    and self._client_loop is not running_loop)
            ):
                stale.append(client)
                client = None
            if client is None:
                client = httpx.AsyncClient(timeout=None, headers=self._headers)
                self._all_clients.append((client, running_loop))
                # Bound the audit registry: once closed, old pools are pure
                # bookkeeping and can be dropped (never drop an open pool).
                if len(self._all_clients) > 256:
                    self._all_clients = [
                        (c, loop) for c, loop in self._all_clients if not c.is_closed
                    ][-256:] or self._all_clients[-256:]
            self._client = client
            self._client_loop = running_loop
        for old in stale:
            logger.debug("Closing stale httpx client from a previous event loop")
            self._schedule_stale_close(old)
        return client

    # Lines that carry no signal for loop detection — excluding them stops
    # boilerplate (braces, imports, bare JSON scaffolding) from tripping the
    # substring strategies on code / tool-call output.
    _NOISE_LINE_RE = re.compile(
        r"^\s*(?:"
        r"[{}\[\]();,]*"                       # lone braces/brackets/semicolons
        r"|end\s*;?"
        r"|import\s+[\w.,\s*]+"              # bare python import
        r"|from\s+\S+\s+import\s+[\w.,\s*]+" # bare python from-import
        r"|\"[^\"]{1,64}\"\s*:\s*[\[{]?\s*,?" # pure "key": / "key": { scaffolding
        r")\s*$",
        re.IGNORECASE,
    )

    @classmethod
    def _strip_noise_lines(cls, text: str) -> str:
        """Drop content-free boilerplate lines, keeping payload lines intact."""
        return "\n".join(
            line for line in text.split("\n")
            if line.strip() and not cls._NOISE_LINE_RE.match(line)
        )

    @staticmethod
    def _ws_norm(text: str) -> str:
        """Collapse all whitespace runs to a single space (drift tolerance)."""
        return re.sub(r"\s+", " ", text)

    @staticmethod
    def _shingle_repeat(norm_words: List[str], size: int = 8) -> bool:
        """True when an exact `size`-word shingle occurs 5+ times.

        Cheap necessary condition first: a shingle seen 5+ times must start
        with a word that itself appears at 5+ shingle positions. Normal prose
        has almost no such words, so the (allocating) tuple keys are only
        built for actual repetition candidates. The decision is unchanged.
        """
        n_shingles = len(norm_words) - size + 1
        if n_shingles < 5:
            return False
        starts: Dict[str, int] = {}
        for i in range(n_shingles):
            w = norm_words[i]
            starts[w] = starts.get(w, 0) + 1
        counts: Dict[Tuple[str, ...], int] = {}
        for i in range(n_shingles):
            if starts[norm_words[i]] < 5:
                continue
            key = tuple(norm_words[i:i + size])
            counts[key] = counts.get(key, 0) + 1
            if counts[key] >= 5:
                return True
        return False

    @staticmethod
    def _similar(a: str, b: str, threshold: float) -> bool:
        """SequenceMatcher ratio >= threshold, with cheap upper-bound guards.

        ``real_quick_ratio``/``quick_ratio`` are guaranteed upper bounds on
        ``ratio`` (length- and character-multiset based), so rejecting a pair
        on either bound cannot change a detection decision — it only avoids
        the expensive longest-match walk for pairs that cannot possibly pass.
        """
        matcher = SequenceMatcher(None, a, b, autojunk=False)
        if matcher.real_quick_ratio() < threshold:
            return False
        if matcher.quick_ratio() < threshold:
            return False
        return matcher.ratio() >= threshold

    def _period_repeat(self, work: str) -> bool:
        """Detect ≥3 consecutive near-identical repeats of a 300–800 char block
        anchored at the tail (the shape of a verbatim re-emission loop)."""
        n = len(work)
        if n < 900:
            return False
        upper = min(800, n // 3)
        for p in range(upper, 299, -20):
            b3, b2, b1 = work[n - p:n], work[n - 2 * p:n - p], work[n - 3 * p:n - 2 * p]
            if len(b1) < p or not b3.strip():
                continue
            # Verbatim triples are the common case — skip both matchers.
            if b3 == b2 == b1:
                return True
            # Two ~300-800 char SequenceMatcher.ratio() calls per period used
            # to dominate the detector's cost; the bounded pre-check rejects
            # dissimilar blocks with an O(n) multiset pass instead.
            if (self._similar(b3, b2, self._rep_sim_threshold)
                    and self._similar(b3, b1, self._rep_sim_threshold)):
                return True
        return False

    def _check_repetition(self, phase: str = "reasoning") -> bool:
        """
        Detects model looping by checking for repeated long substrings in one
        phase buffer ("reasoning", "content", or "tool"). "tool" uses the
        content thresholds and, like content, allows Strategy D. Uses
        complementary strategies:

        Strategy A (tail-in-body): whitespace-normalized tail 200 chars appears earlier.
        Strategy B (adjacent similarity, reasoning phase only): last 200 chars are
            ≥95% similar to the preceding 200. Disabled for code/answer output,
            where boilerplate blocks make this the false-positive engine.
        Strategy C (150-char fragment count): a 150-char tail fragment appears 2+ times.
        Strategy D (shingle frequency): an exact 8-word shingle appears 5+ times.
            Disabled globally in the f24 config; kept for regression replay.
        Strategy P (period repeat): ≥3 consecutive near-identical 300–800 char blocks
            anchored at the tail. Disabled globally in the f24 config.

        A single detection event is NOT enough to flag a loop — the per-phase
        consecutive counter must reach the phase threshold (2 events in every
        phase, the f24 config) to confirm, eliminating transient false positives.
        """
        buf = self._rep_buffers[phase]
        consecutive = self._rep_consecutive
        if len(buf) < self._rep_min_buf:
            consecutive[phase] = 0
            return False

        # Reuse the normalized view when the buffer has not changed: repeated
        # checks on the same buffer (confirmation windows, replay fixtures)
        # otherwise re-ran the regex and noise-line scan every time.
        view = self._rep_view
        if view is not None and view[0] == phase and view[1] == buf:
            work, norm, newline_ok = view[2], view[3], view[4]
        else:
            is_multiline = buf.count('\n') > 5
            work = self._strip_noise_lines(buf) if is_multiline else buf
            norm = self._ws_norm(work)
            # In multi-line output the repeated fragment must still carry a
            # newline (guard against single-line boilerplate loops).
            newline_ok = (not is_multiline) or ('\n' in work[-400:])
            self._rep_view = (phase, buf, work, norm, newline_ok)

        tail = norm[-self._rep_check_len:]
        body = norm[:-self._rep_check_len]

        strategy = None

        # Strategy A: whitespace-normalized 200-char tail appears in body.
        # Reasoning legitimately restates a formula, plan, or worked example
        # once, so it needs a third occurrence; content keeps two. Of the 50
        # reasoning-A rejections in the local history, 46 were single
        # restatements and the 4 real ones were degenerate character runs.
        if newline_ok and tail:
            needed = self._rep_a_reasoning_min if phase == "reasoning" else 1
            # Guard against whitespace-normalization false positives: the
            # normalized tail may match an earlier block even when the raw
            # text does not repeat verbatim. Require the raw (un-normalized)
            # 200-char tail to appear at least twice in the raw buffer. This
            # removes ~7/11 content-phase FPs (songs, code, enumeration whose
            # repetition is structural, not verbatim) while preserving ~92%
            # of genuine loops (Loop Lab 2026-11-30 mutation analysis).
            raw_tail = work[-self._rep_check_len:]
            raw_ok = (self._rep_a_reasoning_min < 2) or (work.count(raw_tail) >= 2)
            if raw_ok and body.count(tail) >= needed:
                strategy = "A"

        # Strategy B: adjacent block similarity — reasoning phase only
        if strategy is None and phase == "reasoning" and self._rep_adjacent_reasoning \
                and len(norm) >= self._rep_check_len * 2:
            preceding = norm[-self._rep_check_len * 2:-self._rep_check_len]
            if len(preceding) == len(tail) and newline_ok:
                if self._similar(tail, preceding, self._rep_sim_threshold):
                    strategy = "B"

        # Strategy C: 150-char fragment appearing _rep_c_min+ times (handles
        # alignment issues). f24 uses 2 (was hardcoded 3).
        if strategy is None:
            half = tail[-150:]
            if len(half) >= 150 and newline_ok and body.count(half) >= self._rep_c_min:
                strategy = "C"

        # Strategy D: exact 8-word shingle appearing 5+ times.
        # Disabled in the reasoning phase by default: the 2026-11-24
        # retrospective (docs/analysis/anti-loop-retrospective.md) read every
        # rejection in runs 124/125 and found model-2 reasoning traces are cut
        # off right where they start emitting the answer — the "repeating"
        # phrases are enumeration steps while state advances. Reasoning is
        # structurally repetitive while content is not (model 1: 96/96
        # genuine). Strategy A still covers genuine reasoning loops; D and
        # B-style checks stay active in the content phase.
        # _rep_shingle_reasoning lets tests replay the pre-fix behaviour;
        # _rep_shingle_enabled turns D off globally (f24, 2026-12-05).
        if strategy is None and self._rep_shingle_enabled \
                and (phase != "reasoning" or self._rep_shingle_reasoning):
            words = self._rep_words
            if words is None or words[0] != norm:
                words = (norm, norm.split())
                self._rep_words = words
            if self._shingle_repeat(words[1]) and newline_ok:
                strategy = "D"

        # Strategy P: ≥3 consecutive near-identical 300–800 char blocks at the tail.
        # Disabled in the f24 config (2026-12-05).
        if strategy is None and self._rep_p_enabled and self._period_repeat(work):
            strategy = "P"

        if strategy is not None:
            consecutive[phase] += 1
        else:
            consecutive[phase] = 0

        required = self._rep_required_reasoning if phase == "reasoning" else self._rep_required_content
        if consecutive[phase] >= required:
            self._rep_trigger = {
                "strategy": strategy,
                "phase": phase,
                "consecutive": consecutive[phase],
            }
            return True
        return False

    async def get_loaded_models(self) -> List[Dict[str, Any]]:
        """Queries the /models endpoint to retrieve loaded models."""
        url = f"{self.base_url}/models"
        try:
            logger.info(f"Querying LM Studio at {url}")
            response = await self._get_client().get(url, timeout=10)
        except Exception as e:
            logger.error(f"Cannot reach provider at {url}: {e}")
            raise  # Connection refused/timeout → provider unreachable
        logger.info(f"Response status: {response.status_code}")
        if response.status_code == 200:
            data = response.json()
            models = data.get("data", [])
            if not models and "models" in data:
                models = data["models"]
            if not models and isinstance(data, list):
                models = data
            normalized = []
            for m in models:
                if isinstance(m, dict):
                    if "id" not in m:
                        m["id"] = m.get("name") or m.get("model") or str(m)
                    normalized.append(m)
                else:
                    normalized.append({"id": m})
            return normalized
        elif response.status_code == 404 or response.status_code == 500:
            logger.warning(f"LM Studio returned {response.status_code} for /models endpoint - this is normal")
            return []
        return []

    async def get_models_metadata(self) -> Dict[str, Dict[str, Any]]:
        """Queries /api/v0/models for rich metadata (max_context_length, state, etc.). Returns dict keyed by model ID."""
        base = self.base_url.rsplit('/v1', 1)[0] if '/v1' in self.base_url else self.base_url
        url = f"{base}/api/v0/models"
        try:
            resp = await self._get_client().get(url)
            if resp.status_code == 200:
                data = resp.json()
                entries = data.get("data", [])
                return {m["id"]: m for m in entries if isinstance(m, dict) and "id" in m}
        except Exception as e:
            logger.warning(f"Could not fetch model metadata from {url}: {e}")
        return {}

    async def get_active_model_name(self) -> Optional[str]:
        """Returns the ID of the first loaded model, or None."""
        models = await self.get_loaded_models()
        if models:
            return models[0].get("id")
        return None

    def _parse_reasoning_and_answer(self, full_text: str, response_json: Optional[Dict[str, Any]] = None) -> Tuple[str, str]:
        """
        Extracts thinking/reasoning and final answer from response.
        Supports both <think>...</think> tags and 'reasoning_content' API field.
        """
        thinking = ""
        answer = full_text

        # 1. Try to read reasoning_content from response json if available
        if response_json:
            try:
                # Some API returns choice['message']['reasoning_content']
                choices = response_json.get("choices", [])
                if choices:
                    msg = choices[0].get("message", {})
                    if "reasoning_content" in msg and msg["reasoning_content"]:
                        thinking = msg["reasoning_content"]
                        # If reasoning_content was split out, answer is just content
                        answer = msg.get("content", "")
                        return thinking, answer
            except Exception as e:
                logger.debug(f"Reasoning/answer parse (choices) failed: {e}")

        # 2. Fallback to parsing <think> tags from full text
        if "<think>" in full_text:
            try:
                parts = re.split(r"\r?\n\s*response\s*\r?\n", full_text, maxsplit=1)
                think_part = parts[0]
                answer = parts[1].strip() if len(parts) > 1 else ""
                t = re.split(r"\r?\n\s*thinking\s*\r?\n", think_part, maxsplit=1)
                if len(t) > 1:
                    thinking = t[1].strip()
                elif " thinking" in think_part:
                    thinking = think_part.split(" thinking", 1)[1].strip()
                else:
                    thinking = ""
                # Marker-based split succeeded — keep it as-is.
                if len(parts) > 1:
                    return thinking, answer
                # No line markers: fall back to literal <think>...</think>
                # extraction (the format most reasoning templates stream as
                # raw content when the server does not split reasoning out).
                pos = 0
                chunks: list[str] = []
                while True:
                    m = re.match(r"\s*<think>(?P<think>.*?)</think>",
                                 full_text[pos:], re.DOTALL | re.IGNORECASE)
                    if not m:
                        break
                    chunks.append(m.group("think").strip())
                    pos += m.end()
                if chunks:
                    thinking = "\n".join(c for c in chunks if c)
                    answer = full_text[pos:].strip()
                    return thinking, answer
                # Unclosed <think>: no final answer exists (output cut off
                # mid-thinking). Return an empty answer so answer_text()
                # reports NO_ANSWER — never grade the reasoning as the answer.
                # A mid-text mention of the tag is prose, not a block — fall
                # through to the untagged path (full text is the answer).
                if not full_text.lstrip().lower().startswith("<think>"):
                    return "", full_text
                return "", ""
            except Exception:
                # If splitting fails, return full text as answer
                logger.debug("Failed to split reasoning/answer on think tags", exc_info=True)
                pass

        return thinking, answer

    def _reset_rep_state(self) -> None:
        """Clear repetition-detection state for a new generation call."""
        self._rep_buffers = {"reasoning": "", "content": "", "tool": ""}
        self._rep_consecutive = {"reasoning": 0, "content": 0, "tool": 0}
        self._rep_chars_since_check = {"reasoning": 0, "content": 0, "tool": 0}
        self._rep_view = None
        self._rep_words = None
        self._rep_content_seen = 0
        self._repetition_detected = False
        self._rep_trigger = None
        self._rep_defer_pending = False
        self._rep_defer_muted = False
        self._rep_defer_seen = 0
        self._rep_defer_total = 0
        self._rep_defer_reasoning = []
        self._rep_defer_answer = []
        self._tool_call_acc = {}

    def _assemble_tool_calls(self) -> List[Dict[str, Any]]:
        """Fold accumulated native tool-call fragments into OpenAI's shape.

        Returns a list (ordered by stream index) of
        {"id", "type": "function", "function": {"name", "arguments" (parsed dict),
        "raw_arguments" (the streamed string, for echoing back in the assistant
        message verbatim)}}. Malformed argument JSON is preserved under
        "__raw_arguments__" instead of crashing the turn.
        """
        out: List[Dict[str, Any]] = []
        for idx in sorted(self._tool_call_acc):
            slot = self._tool_call_acc[idx]
            fn = slot.get("function", {})
            name = fn.get("name", "")
            args_raw = fn.get("arguments", "") or ""
            try:
                parsed = json.loads(args_raw) if args_raw.strip() else {}
                if not isinstance(parsed, dict):
                    parsed = {"__raw_arguments__": args_raw}
            except Exception:
                parsed = {"__raw_arguments__": args_raw}
            out.append({
                "id": slot.get("id") or f"call_{idx}",
                "type": slot.get("type") or "function",
                "function": {
                    "name": name,
                    "arguments": parsed,
                    "raw_arguments": args_raw,
                },
            })
        return out

    @staticmethod
    def _build_stream_payload(
        model_name: str,
        messages: List[Dict[str, Any]],
        temperature: Optional[float],
        max_tokens: Optional[int],
        stop_tokens: Optional[List[str]],
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Build the POST body shared by both completion entry points."""
        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": True,
            # OpenAI-compatible servers only send the final `usage` chunk in
            # streaming mode when this is set. `usage` is the only exact token
            # source we have (including completion_tokens_details.reasoning_tokens).
            "stream_options": {"include_usage": True},
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if stop_tokens:
            payload["stop"] = stop_tokens
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        return payload

    def _accumulate_delta_text(
        self,
        delta: Dict[str, Any],
        thinking_parts: List[str],
        full_text_parts: List[str],
    ) -> Tuple[bool, bool]:
        """Fold one SSE delta into the accumulators.

        Returns (got_content, aborted): got_content is True when this delta
        carried non-empty content/reasoning (for TTFT); aborted is True when
        repetition detection confirmed a loop and the stream was closed.
        """
        got_content = False
        tool_text = ""
        # Native tool calls arrive as fragments keyed by index; fold them into
        # per-slot accumulators (id/type/name/arguments-string) here.
        tc_pieces = delta.get("tool_calls")
        if tc_pieces:
            got_content = True
            for piece in tc_pieces:
                idx = piece.get("index", 0)
                slot = self._tool_call_acc.setdefault(idx, {
                    "id": "",
                    "type": "function",
                    "function": {"name": "", "arguments": ""},
                })
                if piece.get("id"):
                    slot["id"] = piece["id"]
                if piece.get("type"):
                    slot["type"] = piece["type"]
                fn = piece.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
                # Tool-call argument streams can loop too (repeated JSON
                # objects/keys). Own buffer so they can't contaminate the
                # answer-phase check.
                fn_text = (fn.get("name") or "") + (fn.get("arguments") or "")
                if fn_text:
                    tool_text += fn_text
                    self._ingest_rep_text(fn_text, "tool")
        rc = delta.get("reasoning_content")
        content = delta.get("content")
        # Deferred abort: only text arriving AFTER the detection event feeds
        # the completion check (same as the Loop Lab replay, which reads the
        # tail starting at event_index + 1).
        was_pending = self._rep_defer_pending
        if rc:
            thinking_parts.append(rc)
            self._ingest_rep_text(rc, "reasoning")
        elif rc is not None:
            thinking_parts.append(rc)
        if content:
            full_text_parts.append(content)
            self._ingest_rep_text(content, "content")
        elif content is not None:
            full_text_parts.append(content)
        if rc is not None and rc != "":
            got_content = True
        if content is not None and content != "":
            got_content = True
        if was_pending and self._rep_defer_pending:
            self._defer_step(rc or "", (content or "") + tool_text)
        return got_content, self._repetition_detected

    def _defer_step(self, reasoning_piece: str, answer_piece: str) -> None:
        """Decide a pending abort from the post-detection tail (f24 guard).

        Cancels the abort when the model completes a fenced answer or says a
        done marker and punctuates; confirms it once the lookahead is spent.
        """
        if reasoning_piece:
            self._rep_defer_reasoning.append(reasoning_piece)
        if answer_piece:
            self._rep_defer_answer.append(answer_piece)
            self._rep_defer_seen += len(answer_piece)
        self._rep_defer_total += len(reasoning_piece) + len(answer_piece)
        answer_tail = "".join(self._rep_defer_answer).strip()
        fence = len(answer_tail) > 80 and answer_tail.endswith("```")
        done = (len(answer_tail) > 5
                and answer_tail.endswith((".", "```", "}", "]", '"', "?"))
                and bool(_DEFER_DONE_MARKER.search(
                    "".join(self._rep_defer_reasoning)[-600:])))
        if fence or done:
            logger.info("Deferred abort cancelled: the answer completed (%s).",
                        "fence" if fence else "done marker")
            self._rep_defer_pending = False
            self._rep_defer_muted = True
            self._repetition_detected = False
            self._rep_trigger = None
        elif (self._rep_defer_seen >= self._rep_defer_lookahead
              or self._rep_defer_total >= self._rep_defer_total_cap):
            self._rep_defer_pending = False
            self._repetition_detected = True

    def _ingest_rep_text(self, text: str, phase: str) -> None:
        """Feed streamed text through repetition detection in fixed slices.

        Detection must not depend on the provider's SSE chunk size: one
        5,000-char delta and 5,000 one-char deltas have to produce the same
        checks. Slicing to ``_rep_check_chars`` also keeps the confirmation
        counter meaningful for coarse-chunk servers, where a 200-char delta
        used to yield a single check and could never reach the 4-check
        content threshold.

        Reasoning, content, and tool-call text are tracked in separate buffers
        with their own consecutive-event cooldowns. Content-phase checks are
        suppressed during a short grace window after the answer starts (models
        legitimately re-state the question there).
        """
        if self._rep_disabled or self._rep_defer_muted or self._rep_defer_pending or not text:
            return
        step = self._rep_check_chars
        pending = text
        while pending:
            room = max(1, step - self._rep_chars_since_check[phase])
            piece = pending[:room]
            pending = pending[room:]
            buf = self._rep_buffers[phase] + piece
            if len(buf) > self._rep_max_len:
                buf = buf[-self._rep_max_len:]
            self._rep_buffers[phase] = buf
            self._rep_chars_since_check[phase] += len(piece)
            if phase == "content":
                self._rep_content_seen += len(piece)
            if self._rep_chars_since_check[phase] < step:
                continue
            self._rep_chars_since_check[phase] = 0
            if phase == "content" and self._rep_content_seen < self._rep_grace_content:
                continue
            # Short buffer is the common case at stream start: mirror the
            # guard inside _check_repetition without paying for a full call.
            if len(buf) < self._rep_min_buf:
                self._rep_consecutive[phase] = 0
                continue
            if self._check_repetition(phase):
                trigger = self._rep_trigger or {}
                logger.warning(
                    "Repetition detected in %s phase (strategy %s, %d consecutive) — model may be looping.",
                    trigger.get("phase", phase), trigger.get("strategy", "?"), trigger.get("consecutive", 0),
                )
                if self._rep_defer_enabled:
                    # Wait for the post-detection tail before aborting: a model
                    # that completes its answer was not looping.
                    self._rep_defer_pending = True
                    return
                self._repetition_detected = True
                return

    async def _stream_chat(
        self, url: str, payload: Dict[str, Any], prompt_tokens_est: int, model_name: str,
        read_timeout: Optional[float] = None, max_retries: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Run the SSE stream loop shared by both completion entry points.

        Returns a dict: {full_text, thinking_content, prompt_tokens,
        completion_tokens, ttft, first_chunk_received, total_time,
        finish_reason, tool_calls}. Closes the stream early when repetition
        detection confirms a loop.

        read_timeout/max_retries override the module defaults per call (used
        for per-run settings); None keeps the compiled-in defaults.
        """
        read_timeout, max_retries = clamp_stream_opts(read_timeout, max_retries)
        stream_timeout = httpx.Timeout(None, connect=30.0, read=read_timeout, write=60.0, pool=30.0)
        last_exc: Optional[Exception] = None
        finish_reason = ""
        for attempt in range(max_retries + 1):
            full_text_parts: list[str] = []
            thinking_parts: list[str] = []
            completion_tokens_est = 0
            # Exact reasoning share from the API usage chunk, when reported
            # (OpenAI-compatible: usage.completion_tokens_details.reasoning_tokens).
            reasoning_tokens: Optional[int] = None
            ttft = 0.0
            start_time = time.time()
            first_chunk_received = False
            # Expanded observability signals for this attempt.
            itl_samples: List[float] = []
            last_content_ts: Optional[float] = None
            stream_stats: Dict[str, Any] = {
                "bytes_received": 0, "sse_lines": 0, "raw_sse_sha256": None}
            usage_raw: Optional[Dict[str, Any]] = None
            response_id: Optional[str] = None
            response_model: Optional[str] = None
            response_created: Optional[int] = None
            stop_reason_raw = ""
            first_tool_ts: Optional[float] = None
            last_tool_ts: Optional[float] = None

            try:
                logger.debug("Starting streaming request to %s (attempt %d/%d)", url, attempt + 1, max_retries + 1)
                async with self._get_client().stream(
                    "POST", url, json=payload, timeout=stream_timeout
                ) as response:
                    logger.debug("Response status: %d", response.status_code)
                    if response.status_code != 200:
                        error_body = await response.aread()
                        logger.error("Error body: %s", error_body.decode("utf-8", errors="ignore"))
                        raise RuntimeError(
                            f"LM Studio returned status {response.status_code}: "
                            f"{error_body.decode('utf-8', errors='ignore')}"
                        )
                    aborted = False
                    done = False
                    post_done_lines = 0
                    async with aclosing(_iter_sse_lines(response, stream_stats)) as _lines:
                        async for line in _lines:
                            if done:
                                # Drain the tail instead of breaking: breaking
                                # here leaves httpx's internal stream generator
                                # suspended mid-iteration, and the GC-time
                                # athrow task can't finish on a closing event
                                # loop (logged as "Task was destroyed but it is
                                # pending" after every completed run).
                                post_done_lines += 1
                                if post_done_lines > 256:
                                    # A misbehaving server that keeps the SSE
                                    # stream open after [DONE] — stop waiting.
                                    break
                                continue
                            if not line.strip():
                                continue
                            if not line.startswith("data: "):
                                continue
                            data_str = line[6:]
                            if data_str.strip() == "[DONE]":
                                done = True
                                continue
                            halt_ev = getattr(self, "_halt_event", None)
                            if halt_ev is not None and halt_ev.is_set() is True:
                                # Abort the current generation; the benchmark
                                # loop sees the same event and marks the run
                                # HALTED without scoring this partial sample.
                                finish_reason = "halted"
                                await response.aclose()
                                break
                            try:
                                chunk_json = json.loads(data_str)
                            except Exception as parse_err:
                                logger.debug(f"Chunk parsing warning: {parse_err}")
                                continue
                            if not response_id and chunk_json.get("id"):
                                response_id = str(chunk_json["id"])
                            if not response_model and chunk_json.get("model"):
                                response_model = str(chunk_json["model"])
                            if response_created is None and chunk_json.get("created") is not None:
                                response_created = chunk_json["created"]
                            choices = chunk_json.get("choices", [])
                            if choices:
                                fr = choices[0].get("finish_reason")
                                if fr:
                                    finish_reason = fr
                                    stop_reason_raw = str(fr)
                                delta = choices[0].get("delta", {})
                                if isinstance(delta, dict) and delta.get("tool_calls"):
                                    tool_now = time.time()
                                    if first_tool_ts is None:
                                        first_tool_ts = tool_now
                                    last_tool_ts = tool_now
                                got_content, aborted = self._accumulate_delta_text(
                                    delta, thinking_parts, full_text_parts
                                )
                                if got_content:
                                    now = time.time()
                                    if last_content_ts is not None:
                                        itl_samples.append(now - last_content_ts)
                                    last_content_ts = now
                                    if not first_chunk_received:
                                        ttft = now - start_time
                                        first_chunk_received = True
                                if aborted:
                                    finish_reason = "repetition"
                                    # Close the stream while the loop is alive so the
                                    # response generator isn't destroyed pending at shutdown.
                                    await response.aclose()
                                    break
                            if "usage" in chunk_json:
                                usage = chunk_json["usage"]
                                usage_raw = dict(usage) if isinstance(usage, dict) else None
                                if isinstance(usage, dict):
                                    prompt_tokens_est = usage.get("prompt_tokens", prompt_tokens_est)
                                    completion_tokens_est = usage.get("completion_tokens", completion_tokens_est)
                                    details = usage.get("completion_tokens_details")
                                    if isinstance(details, dict) and details.get("reasoning_tokens") is not None:
                                        try:
                                            reasoning_tokens = int(details["reasoning_tokens"])
                                        except (TypeError, ValueError):
                                            reasoning_tokens = None
                if self._rep_defer_pending:
                    # Stream ended while the deferred decision was pending: no
                    # completed answer appeared, so the loop confirmation stands.
                    self._rep_defer_pending = False
                    self._repetition_detected = True
                    finish_reason = "repetition"
            except RuntimeError:
                # HTTP error statuses carry their own message — not transient, no retry.
                raise
            except (httpx.TimeoutException, httpx.ConnectError, httpx.RemoteProtocolError) as e:
                # Transient: stalled stream or dropped connection. str(e) is
                # often empty (e.g. bare ReadTimeout), so build a message that
                # names the cause instead of logging a blank line.
                last_exc = e
                if attempt < max_retries:
                    logger.warning(
                        "LM Studio stream %s on attempt %d/%d — retrying in %.0fs: %s",
                        type(e).__name__, attempt + 1, max_retries + 1,
                        _STREAM_RETRY_BACKOFF_SECS, model_name,
                    )
                    self._reset_rep_state()
                    await asyncio.sleep(_STREAM_RETRY_BACKOFF_SECS)
                    continue
                logger.error(
                    "LM Studio stream %s after %d attempt(s): no data for %ss — "
                    "model/server stalled, sample skipped",
                    type(e).__name__, max_retries + 1,
                    read_timeout, exc_info=True,
                )
                raise RuntimeError(
                    f"LM Studio stream {type(e).__name__} after "
                    f"{max_retries + 1} attempt(s): no data for "
                    f"{read_timeout:.0f}s — model/server stalled (sample skipped)"
                ) from e
            except Exception as e:
                logger.error(f"Inference calling error: {e}", exc_info=True)
                raise

            total_time = time.time() - start_time
            return {
                "full_text": "".join(full_text_parts),
                "thinking_content": "".join(thinking_parts),
                "prompt_tokens": prompt_tokens_est,
                "completion_tokens": completion_tokens_est,
                "reasoning_tokens": reasoning_tokens,
                "ttft": ttft,
                "first_chunk_received": first_chunk_received,
                "total_time": total_time,
                "finish_reason": finish_reason,
                "tool_calls": self._assemble_tool_calls(),
                "stop_reason_raw": stop_reason_raw or None,
                "usage_raw": usage_raw,
                "response_id": response_id,
                "response_model": response_model,
                "response_created": response_created,
                "itl_samples": itl_samples,
                "http_requests": attempt + 1,
                "stream_reconnects": attempt,
                "sse_lines": stream_stats["sse_lines"],
                "bytes_received": stream_stats["bytes_received"],
                "raw_sse_sha256": stream_stats["raw_sse_sha256"],
                "tool_stream_ms": (round((last_tool_ts - first_tool_ts) * 1000.0, 3)
                                   if first_tool_ts is not None and last_tool_ts is not None
                                   else 0.0),
            }
        # Unreachable: the loop either returns or raises. Kept for type-checkers.
        raise RuntimeError(
            f"LM Studio stream failed after {max_retries + 1} attempt(s): {last_exc}"
        ) from last_exc

    @staticmethod
    def _assemble_result(
        model_name: str,
        full_text: str,
        thinking_content: str,
        prompt_tokens_est: int,
        completion_tokens_est: int,
        ttft: float,
        first_chunk_received: bool,
        total_time: float,
        parse_fn,
        stop_reason: str = "",
        tool_calls: Optional[List[Dict[str, Any]]] = None,
        *,
        stop_reason_raw: Optional[str] = None,
        usage_raw: Optional[Dict[str, Any]] = None,
        reasoning_tokens: Optional[int] = None,
        response_id: Optional[str] = None,
        response_model: Optional[str] = None,
        response_created: Optional[int] = None,
        itl_samples: Optional[List[float]] = None,
        http_requests: int = 1,
        stream_reconnects: int = 0,
        sse_lines: int = 0,
        bytes_received: int = 0,
        raw_sse_sha256: Optional[str] = None,
        request_messages: Optional[List[Dict[str, Any]]] = None,
        tool_stream_ms: float = 0.0,
    ) -> GenerationResult:
        """Split thinking/answer, estimate tokens, compute TPS, build the result dict."""
        tool_calls = tool_calls or []
        if not thinking_content:
            thinking_content, answer_content = parse_fn(full_text)
        else:
            answer_content = full_text

        if (
            reasoning_tokens is not None
            and completion_tokens_est > 0
            and (reasoning_tokens > 0 or not thinking_content)
        ):
            # Exact split from the API usage chunk: reasoning_tokens is a subset
            # of completion_tokens (OpenAI-compatible contract). Clamp because
            # some backends report reasoning_tokens > completion_tokens.
            thinking_tokens = max(0, min(reasoning_tokens, completion_tokens_est))
            answer_tokens = completion_tokens_est - thinking_tokens
        elif completion_tokens_est == 0:
            thinking_tokens = int(len(thinking_content) / _TOKEN_CHARS_ESTIMATE)
            answer_tokens = int(len(answer_content) / _TOKEN_CHARS_ESTIMATE)
            # A non-empty part is at least one token — never report 0 for real output.
            if thinking_content and thinking_tokens == 0:
                thinking_tokens = 1
            if answer_content and answer_tokens == 0:
                answer_tokens = 1
            completion_tokens_est = thinking_tokens + answer_tokens
        elif thinking_content:
            if reasoning_tokens is not None:
                logger.debug(
                    "usage reported reasoning_tokens=%s but reasoning text was streamed; "
                    "falling back to length-proportional split", reasoning_tokens)
            thinking_ratio = len(thinking_content) / (len(thinking_content) + len(answer_content) + 1)
            thinking_tokens = max(1, int(completion_tokens_est * thinking_ratio))
            answer_tokens = max(1, completion_tokens_est - thinking_tokens)
        else:
            thinking_tokens = 0
            answer_tokens = completion_tokens_est

        generation_time = total_time - ttft
        if generation_time > 0.01 and completion_tokens_est > 0:
            tps = completion_tokens_est / generation_time
        else:
            tps = 0.0

        logger.debug(
            "Generation complete: model=%s tps=%.1f ttft=%.3f tokens=%d elapsed=%.2fs",
            model_name, tps, ttft if first_chunk_received else total_time,
            completion_tokens_est, total_time,
        )
        return GenerationResult(
            model_name=model_name,
            raw_response=full_text if not thinking_content else f"<think>\n{thinking_content}\n</think>\n{answer_content}",
            thinking_content=thinking_content,
            answer_content=answer_content,
            elapsed_time=total_time,
            ttft=ttft if first_chunk_received else total_time,
            tps=tps,
            prompt_tokens=prompt_tokens_est,
            # response_tokens is the answer-only share (exclusive of thinking);
            # thinking + response must reconstruct completion_tokens_est so the
            # UI stacked chart / token totals don't double-count reasoning.
            response_tokens=answer_tokens,
            thinking_tokens=thinking_tokens,
            answer_tokens=answer_tokens,
            stop_reason=stop_reason or "stop",
            tool_calls=tool_calls,
            stop_reason_raw=stop_reason_raw,
            usage_raw=usage_raw,
            response_id=response_id,
            response_model=response_model,
            response_created=response_created,
            itl_samples=itl_samples or [],
            http_requests=http_requests,
            stream_reconnects=stream_reconnects,
            sse_lines=sse_lines,
            bytes_received=bytes_received,
            raw_sse_sha256=raw_sse_sha256,
            request_messages=request_messages or [],
            tool_stream_ms=tool_stream_ms,
        )

    async def _native_api_url(self, path: str) -> str:
        """Builds a native API URL from the given path (e.g. '/api/v1/models/load')."""
        base = self.base_url.rsplit('/v1', 1)[0] if '/v1' in self.base_url else self.base_url
        return f"{base.rstrip('/')}{path}"

    async def load_model(self, model_id: str) -> Dict[str, Any]:
        """Loads a model into memory via LM Studio native API.
        Stores the returned instance_id on self for later unload."""
        url = await self._native_api_url("/api/v1/models/load")
        payload = {"model": model_id}
        try:
            resp = await self._get_client().post(url, json=payload, timeout=httpx.Timeout(300.0))
            body = resp.json() if resp.text else {}
            result = {"status_code": resp.status_code, "body": body}
            if isinstance(body, dict):
                iid = (
                    body.get("instance_id")
                    or body.get("id")
                    or body.get("model_id")
                    or body.get("data", {}).get("instance_id")
                    or body.get("data", {}).get("id")
                )
                if iid:
                    self._loaded_instance_id = str(iid)
                    result["instance_id"] = str(iid)
                    logger.info(f"Captured instance_id '{iid}' from load response")
                else:
                    logger.info(f"load_model response (no instance_id found): {json.dumps(body)[:500]}")
            return result
        except Exception as e:
            logger.error(f"load_model failed for {model_id}: {e}")
            return {"error": str(e)}

    async def _fetch_instance_id_from_models(self, model_id: str) -> Optional[str]:
        """Queries /api/v1/models and tries every field of every entry to find instance_id."""
        url = await self._native_api_url("/api/v1/models")
        try:
            resp = await self._get_client().get(url, timeout=10)
            if resp.status_code != 200:
                logger.warning(f"/api/v1/models returned {resp.status_code}")
                return None
            data = resp.json()
            logger.info(f"/api/v1/models raw keys: {list(data.keys())}")
            entries = data.get("data", data.get("models", []))
            logger.info(f"/api/v1/models entry count: {len(entries)}")
            for m in entries:
                if not isinstance(m, dict):
                    continue
                logger.info(f"Model entry keys: {list(m.keys())} | raw: {json.dumps(m)[:300]}")
                if m.get("id") == model_id:
                    iid = (
                        m.get("instance_id")
                        or m.get("id")
                        or m.get("model_id")
                        or m.get("key")
                        or str(m.get("index", ""))
                    )
                    if iid:
                        logger.info(f"Found instance_id '{iid}' for model '{model_id}' via /api/v1/models")
                        return str(iid)
            for m in entries:
                if isinstance(m, dict) and m.get("state") == "loaded":
                    for k, v in m.items():
                        if k and v and ("id" in k.lower() or "instance" in k.lower()):
                            logger.info(f"Fallback instance_id from key '{k}' = '{v}'")
                            return str(v)
        except Exception as e:
            logger.warning(f"_fetch_instance_id_from_models failed: {e}")
        return None

    async def unload_model(self, model_id: Optional[str] = None) -> Dict[str, Any]:
        """Unloads a model. Uses stored instance_id, then queries /api/v1/models,
        then tries model_id as instance_id, then sends empty payload as last resort."""
        url = await self._native_api_url("/api/v1/models/unload")
        instance_id = self._loaded_instance_id
        source = "from_load_response"

        if not instance_id and model_id:
            instance_id = await self._fetch_instance_id_from_models(model_id)
            source = "from_models_query" if instance_id else "none"

        payload = {}
        if instance_id:
            payload["instance_id"] = instance_id
        elif model_id:
            # Try model_id as instance_id (some LM Studio versions use this)
            payload["instance_id"] = model_id
            source = "model_id_as_instance_id"

        logger.info(f"Unloading model '{model_id}' using {source}: payload={payload}")
        try:
            resp = await self._get_client().post(url, json=payload, timeout=httpx.Timeout(60.0))
            body = resp.json() if resp.text else {}
            logger.info(f"Unload response ({resp.status_code}): {json.dumps(body)[:300]}")
            if resp.status_code != 200 and model_id and isinstance(body, dict):
                err_msg = body.get("error", {}).get("message", "")
                if "instance_id" in err_msg and source == "from_models_query":
                    payload2 = {"instance_id": model_id}
                    logger.info(f"Retrying unload with model_id as instance_id: {payload2}")
                    resp2 = await self._get_client().post(url, json=payload2, timeout=httpx.Timeout(60.0))
                    body2 = resp2.json() if resp2.text else {}
                    return {"status_code": resp2.status_code, "body": body2}
            return {"status_code": resp.status_code, "body": body}
        except Exception as e:
            logger.error(f"unload_model failed: {e}")
            return {"error": str(e)}

    async def get_model_state(self, model_id: str) -> Optional[str]:
        """Returns the state of a model ('loaded' or 'not-loaded') or None if not found."""
        base = self.base_url.rsplit('/v1', 1)[0] if '/v1' in self.base_url else self.base_url
        native_url = f"{base}/api/v1/models"
        try:
            resp = await self._get_client().get(native_url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                entries = data.get("data", data.get("models", []))
                for m in entries:
                    if isinstance(m, dict) and m.get("id") == model_id:
                        return m.get("state", "unknown")
        except Exception as e:
            logger.warning(f"get_model_state failed: {e}")
        return None

    async def stop_generation(
        self,
        model_name: str,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Sends a stop command to LM Studio via POST /v1/chat/completions.
        Uses a cancel instruction message to avoid API rejection of empty messages array.
        """
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": model_name,
            "messages": [{"role": "user", "content": "[STOP]"}],
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        try:
            response = await self._get_client().post(url, json=payload, timeout=httpx.Timeout(5.0))
            return {"status_code": response.status_code}
        except Exception as e:
            logger.warning(f"stop_generation failed: {e}")
            return {"error": str(e)}

    async def generate_completion(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
        stop_tokens: Optional[List[str]] = None,
        model_name: Optional[str] = None,
        images: Optional[List[str]] = None,
        stream_timeout: Optional[float] = None,
        stream_retries: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> GenerationResult:
        """Send a completions request to LM Studio.

        Uses stream=True to measure accurate TTFT and TPS.
        If images is provided (list of base64 PNG strings), sends as multimodal message.

        Args:
            prompt: The user prompt text.
            system_prompt: Optional system message prepended to the conversation.
            temperature: Sampling temperature (0.0 = deterministic).
            max_tokens: Maximum tokens to generate (alias for max_completion_tokens).
            max_completion_tokens: Maximum tokens to generate.
            stop_tokens: Optional list of strings that halt generation when encountered.
            model_name: Model ID to use. If None, uses the currently loaded model.
            images: Optional list of base64-encoded PNG image strings (for vision models).

        Returns:
            dict with keys:
                - raw_response (dict): The full API response JSON.
                - thinking_content (str): Reasoning/thinking content (if model outputs it).
                - answer_content (str): The final answer text.
                - tps (float): Tokens per second during generation.
                - ttft (float): Time to first token in seconds.
                - elapsed_time (float): Total generation time in seconds.
                - prompt_tokens (int): Number of input tokens (estimated or from API).
                - completion_tokens (int): Number of output tokens (estimated or from API).
                - total_tokens (int): Total token count.
                - thinking_tokens (int): Tokens in thinking_content (estimated).
                - response_tokens (int): Tokens in answer_content (estimated).
                - stop_reason (str): Why generation stopped ("stop", "length", "repetition", etc.).
        """
        # Accept both max_tokens and max_completion_tokens as aliases
        if max_completion_tokens is not None:
            max_tokens = max_completion_tokens

        if not model_name:
            logger.info("No model_name provided, fetching active model...")
            model_name = await self.get_active_model_name()
            if not model_name:
                raise ValueError("No model is loaded in LM Studio, or server is unreachable.")
        
        # LM Studio expects /v1/chat/completions for OpenAI-compatible API (base_url already includes /v1)
        url = f"{self.base_url}/chat/completions"
        logger.debug("Sending to %s model=%s", url, model_name)

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})

        if images:
            content_parts = [{"type": "text", "text": prompt}]
            for b64 in images:
                content_parts.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{b64}"}
                })
            messages.append({"role": "user", "content": content_parts})
        else:
            messages.append({"role": "user", "content": prompt})

        payload = self._build_stream_payload(model_name, messages, temperature, max_tokens, stop_tokens, tools=tools)

        # Reset repetition detection for this generation call
        self._reset_rep_state()

        # We will parse usage info if sent at the end of the stream, or estimate it
        prompt_tokens_est = int(len(prompt) / _TOKEN_CHARS_ESTIMATE)

        outcome = await self._stream_chat(
            url, payload, prompt_tokens_est, model_name,
            read_timeout=stream_timeout, max_retries=stream_retries,
        )

        return self._assemble_result(
            model_name,
            outcome["full_text"],
            outcome["thinking_content"],
            outcome["prompt_tokens"],
            outcome["completion_tokens"],
            outcome["ttft"],
            outcome["first_chunk_received"],
            outcome["total_time"],
            self._parse_reasoning_and_answer,
            stop_reason=outcome["finish_reason"],
            tool_calls=outcome["tool_calls"],
            stop_reason_raw=outcome.get("stop_reason_raw"),
            usage_raw=outcome.get("usage_raw"),
            reasoning_tokens=outcome.get("reasoning_tokens"),
            response_id=outcome.get("response_id"),
            response_model=outcome.get("response_model"),
            response_created=outcome.get("response_created"),
            itl_samples=outcome.get("itl_samples"),
            http_requests=outcome.get("http_requests", 1),
            stream_reconnects=outcome.get("stream_reconnects", 0),
            sse_lines=outcome.get("sse_lines", 0),
            bytes_received=outcome.get("bytes_received", 0),
            raw_sse_sha256=outcome.get("raw_sse_sha256"),
            request_messages=payload.get("messages") or [],
            tool_stream_ms=outcome.get("tool_stream_ms", 0.0),
        )

    async def generate_chat_completion(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.0,
        max_tokens: Optional[int] = None,
        max_completion_tokens: Optional[int] = None,
        stop_tokens: Optional[List[str]] = None,
        model_name: Optional[str] = None,
        images: Optional[List[str]] = None,
        stream_timeout: Optional[float] = None,
        stream_retries: Optional[int] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
    ) -> GenerationResult:
        """Send a chat completion request with a pre-built messages array.

        Unlike generate_completion(), this accepts a full conversation history
        (list of {"role": ..., "content": ...} dicts) directly, enabling
        true multi-turn conversations via the OpenAI messages API.

        Args:
            messages: Full message history. Each dict has "role" ("system", "user", "assistant") and "content".
            temperature: Sampling temperature (0.0 = deterministic).
            max_tokens: Maximum tokens to generate (alias for max_completion_tokens).
            max_completion_tokens: Maximum tokens to generate.
            stop_tokens: Optional list of strings that halt generation when encountered.
            model_name: Model ID to use. If None, uses the currently loaded model.
            images: Optional list of base64-encoded PNG image strings (appended as user image content).

        Returns:
            Same dict as generate_completion().
        """
        if max_completion_tokens is not None:
            max_tokens = max_completion_tokens

        if not model_name:
            model_name = await self.get_active_model_name()
            if not model_name:
                raise ValueError("No model is loaded in LM Studio, or server is unreachable.")

        url = f"{self.base_url}/chat/completions"
        logger.debug("Sending chat completion to %s model=%s messages=%d", url, model_name, len(messages))

        # Build final messages list, handling images if provided
        final_messages = []
        for msg in messages:
            final_messages.append(msg)

        # Append images to the last user message if provided
        if images and final_messages:
            last_msg = final_messages[-1]
            if last_msg.get("role") == "user":
                content_parts = [{"type": "text", "text": last_msg.get("content", "")}]
                for b64 in images:
                    content_parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{b64}"}
                    })
                final_messages[-1] = {"role": "user", "content": content_parts}

        # Estimate prompt tokens from all message content
        prompt_text = " ".join(
            m.get("content", "") if isinstance(m.get("content"), str) else ""
            for m in final_messages
        )
        prompt_tokens_est = int(len(prompt_text) / _TOKEN_CHARS_ESTIMATE)

        payload = self._build_stream_payload(
            model_name, final_messages, temperature, max_tokens, stop_tokens, tools=tools
        )

        # Reset repetition detection
        self._reset_rep_state()

        outcome = await self._stream_chat(
            url, payload, prompt_tokens_est, model_name,
            read_timeout=stream_timeout, max_retries=stream_retries,
        )

        return self._assemble_result(
            model_name,
            outcome["full_text"],
            outcome["thinking_content"],
            outcome["prompt_tokens"],
            outcome["completion_tokens"],
            outcome["ttft"],
            outcome["first_chunk_received"],
            outcome["total_time"],
            self._parse_reasoning_and_answer,
            stop_reason=outcome["finish_reason"],
            tool_calls=outcome["tool_calls"],
            stop_reason_raw=outcome.get("stop_reason_raw"),
            usage_raw=outcome.get("usage_raw"),
            reasoning_tokens=outcome.get("reasoning_tokens"),
            response_id=outcome.get("response_id"),
            response_model=outcome.get("response_model"),
            response_created=outcome.get("response_created"),
            itl_samples=outcome.get("itl_samples"),
            http_requests=outcome.get("http_requests", 1),
            stream_reconnects=outcome.get("stream_reconnects", 0),
            sse_lines=outcome.get("sse_lines", 0),
            bytes_received=outcome.get("bytes_received", 0),
            raw_sse_sha256=outcome.get("raw_sse_sha256"),
            request_messages=payload.get("messages") or [],
            tool_stream_ms=outcome.get("tool_stream_ms", 0.0),
        )

