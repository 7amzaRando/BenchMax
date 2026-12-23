"""Anti-loop repetition detection for streamed model output.

Extracted from ``LMStudioClient`` so the detector (phase buffers, strategies
A/B/C/D/P, confirmation counters, deferred-abort guard) lives in one place.
``LMStudioClient`` inherits :class:`RepetitionDetectorMixin`, so every
attribute and method stays reachable on the client exactly as before -- tests
and benchmarks read ``_repetition_detected`` / ``_rep_trigger`` and tune the
``_rep_*`` knobs directly.

Detection must not depend on the provider's SSE chunk size: incoming text is
sliced to ``_rep_check_chars`` so one 5,000-char delta and 5,000 one-char
deltas produce identical checks.
"""
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

# Historical logger name kept on purpose: these records were emitted from
# client.py before the move, and log filters/dashboards may match on it.
logger = logging.getLogger("backend.lm_studio.client")

# Deferred-abort completion signals (Loop Lab 2026-12-05, f24 + structural guard).
# A model that is finishing a normal answer says one of these in its reasoning
# tail and/or closes a fenced answer block; a runaway loop does not. Used only
# AFTER the repetition detector fires, to decide whether to cancel the abort.
_DEFER_DONE_MARKER = re.compile(
    r"output generation|proceeds|\(done\)|\*done|all good|all steps verified|"
    r"final answer|i am ready|i will output|"
    r"matches (?:the )?(?:response|requirement)|✅",
    re.I)


class RepetitionDetectorMixin:
    """Anti-loop detector state and strategies, mixed into LMStudioClient.

    All state lives on ``self`` (the client instance), initialized by
    :meth:`_init_rep_state` from ``LMStudioClient.__init__`` and cleared per
    generation by :meth:`_reset_rep_state`.
    """

    def _init_rep_state(self) -> None:
        """Initialize repetition-detection state (called once from __init__)."""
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
        # Per-sample aggregate: _reset_rep_state() runs per generation call, so
        # a multi-call sample (BFCL multi-turn, GAIA turns) would lose an
        # earlier call's loop and the next non-generating sample would inherit
        # it. These two survive until _begin_rep_sample().
        self._rep_hit_in_sample = False
        self._rep_trigger_sample: Optional[Dict[str, Any]] = None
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

    def _begin_rep_sample(self) -> None:
        """Clear the per-sample repetition aggregate (the run loop calls this
        once before each sample; generation-call resets keep it)."""
        self._rep_hit_in_sample = False
        self._rep_trigger_sample = None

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
            self._rep_hit_in_sample = True
            self._rep_trigger_sample = self._rep_trigger

    def _ingest_rep_text(self, text: str, phase: str) -> str:
        """Feed streamed text through repetition detection in fixed slices.

        Returns the unconsumed remainder when a deferred abort became pending
        mid-text (so the caller can feed exactly that tail to the defer guard);
        an empty string otherwise.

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
            return ""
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
                    # that completes its answer was not looping. Hand the
                    # unconsumed remainder back so the guard sees the same tail
                    # a 20-char-sliced replay would.
                    self._rep_defer_pending = True
                    return pending
                self._repetition_detected = True
                self._rep_hit_in_sample = True
                self._rep_trigger_sample = self._rep_trigger
                return ""
        return ""
