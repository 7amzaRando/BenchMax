"""Base class for multi-turn agentic benchmarks.

Multi-turn benchmarks evaluate models on conversations that require multiple
exchanges — tool-use loops, iterative coding, research tasks, or multi-step
reasoning. Unlike single-turn benchmarks that send one prompt and score one
response, multi-turn benchmarks maintain a conversation history and may
execute tools between turns.

Subclasses must implement:
    - load_dataset(): return samples with "turns" and "ground_truth"
    - evaluate_turn(): process a single conversation turn
    - score(): evaluate the completed conversation

The base class handles:
    - Conversation loop management (append assistant + tool results)
    - Turn-level progress tracking via run.current_index
    - Pause/halt between turns (conversation saved to memory)
    - Token aggregation across all turns
    - Anti-loop detection (delegated to client per generation call)
"""

import logging
import threading
import time
from abc import abstractmethod
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text, NO_ANSWER_ERROR

logger = logging.getLogger(__name__)

# Live turn tracking for poll/status — updated per turn, read by operations.poll().
# Keyed by run_id so two concurrent multi-turn runs (e.g. GAIA + Tau3) can't
# overwrite each other's Turn N/M display (previously a single global slot).
_live_turn_states: Dict[Any, Dict[str, Any]] = {}
_live_turn_lock = threading.Lock()
_DEFAULT_LIVE_TURN_KEY = "default"
# Back-compat alias: historical imports may reference _live_turn_state.
_live_turn_state: Dict[str, Any] = {}


def _live_key(run_id: int | None) -> Any:
    return run_id if run_id is not None else _DEFAULT_LIVE_TURN_KEY


def get_live_turn_state(run_id: int | None = None) -> Dict[str, Any]:
    """Return a snapshot of multi-turn progress for live polling.

    With a run_id, returns that run's state (``{}`` when absent). Without
    one, returns the most recently updated run's state (``{}`` when idle) —
    preserving the previous single-slot call contract.
    """
    with _live_turn_lock:
        if run_id is not None:
            return dict(_live_turn_states.get(_live_key(run_id), {}))
        if not _live_turn_states:
            return {}
        latest = max(_live_turn_states.values(), key=lambda s: s.get("ts", 0))
        return dict(latest)


def _set_live_turn(run_id: int | None, turn: int, max_turns: int, elapsed: float) -> None:
    with _live_turn_lock:
        _live_turn_states[_live_key(run_id)] = {
            "run_id": run_id,
            "turn": turn,
            "max_turns": max_turns,
            "elapsed": elapsed,
            "ts": time.time(),
        }


def _clear_live_turn(run_id: int | None = None) -> None:
    """Clear live-turn state. ``None`` (default) clears all runs — kept so
    existing no-arg callers and tests keep their contract."""
    with _live_turn_lock:
        if run_id is None:
            _live_turn_states.clear()
        else:
            _live_turn_states.pop(_live_key(run_id), None)

# Default limits for multi-turn conversations
_DEFAULT_MAX_CONTEXT_TOKENS = 32768  # Fallback if model metadata unavailable

# Sentinel: distinguishes "no tool_calls key in this turn detail" from a
# legitimate ``tool_calls=None`` value that must be persisted.
_NO_TOOL_CALLS = object()


@dataclass
class _TurnRunState:
    """Mutable accumulators for one multi-turn sample (shared by the helpers)."""

    total_tokens: Dict[str, int]
    total_elapsed: float = 0.0
    last_tps: float = 0.0
    last_ttft: float = 0.0
    empty_error: Optional[str] = None
    empty_stop_reason: str = ""
    stopped_done: bool = False
    repetition_hit: bool = False

    def add_gen(self, gen: Optional[Dict[str, Any]], keep_last: bool = False) -> None:
        """Fold one generation dict into the totals. ``keep_last`` preserves the
        previous tps/ttft when the closing turn omits them (same as the caller)."""
        if not gen and not keep_last:
            return
        gen = gen or {}
        self.total_tokens["thinking"] += gen.get("thinking_tokens", 0)
        self.total_tokens["response"] += gen.get("response_tokens", 0)
        self.total_tokens["prompt"] += gen.get("prompt_tokens", 0)
        self.total_elapsed += gen.get("elapsed_time", 0.0)
        if keep_last:
            self.last_tps = gen.get("tps", self.last_tps)
            self.last_ttft = gen.get("ttft", self.last_ttft)
        else:
            self.last_tps = gen.get("tps", 0.0)
            self.last_ttft = gen.get("ttft", 0.0)

    def stats(self, raw_response: Optional[str] = None) -> Dict[str, Any]:
        """Shape consumed by ``_result`` (and identical to the old inline dict)."""
        out: Dict[str, Any] = {
            "elapsed_time": self.total_elapsed,
            "tps": self.last_tps,
            "ttft": self.last_ttft,
            "thinking_tokens": self.total_tokens["thinking"],
            "response_tokens": self.total_tokens["response"],
            "prompt_tokens": self.total_tokens["prompt"],
        }
        if raw_response is not None:
            out["raw_response"] = raw_response
        return out


class MultiTurnBenchmark(BaseBenchmark):
    """Base class for multi-turn agentic benchmarks.

    Sample schema (returned by load_dataset()):
        {
            "task_id": str,
            "turns": [{"role": "user", "content": "..."}],  # initial user messages
            "ground_truth": any,          # expected final state/answer
            "tools": [dict] | None,       # optional tool definitions
            "max_turns": int,             # max conversation turns (default: 10)
            "metadata": dict | None,      # optional difficulty/category info
        }

    Subclass contract:
        - evaluate_turn() receives the full conversation so far and must
          return {"response": str, "tool_calls": list|None, "done": bool}.
        - score() receives the sample, full conversation, and final response,
          and must return {"correct": bool, "score": float, "details": dict}.
    """

    @abstractmethod
    def load_dataset(self) -> List[Dict[str, Any]]:
        """Load and return the dataset. Each sample must have at minimum:
        task_id, turns (list of initial user messages), ground_truth.
        """
        pass

    @abstractmethod
    async def evaluate_turn(
        self,
        turn_idx: int,
        conversation: List[Dict[str, str]],
        sample: Dict[str, Any],
        params: Dict[str, Any],
        model_name: str,
    ) -> Dict[str, Any]:
        """Process a single conversation turn.

        Args:
            turn_idx: Current turn index (0-based).
            conversation: Full conversation history so far (mutable list).
            sample: The dataset sample being evaluated.
            params: Run parameters (temperature, max_tokens, etc.).
            model_name: Model ID.

        Returns:
            {
                "response": str,           # Model's text response for this turn
                "tool_calls": list|None,    # Tool calls the model wants to execute
                "done": bool,              # Whether the conversation should end
                "gen": dict|None,          # Optional: raw gen dict from _generate_chat()
                                         # (used by base class to accumulate token counts)
            }
        """
        pass

    @abstractmethod
    def score(
        self,
        sample: Dict[str, Any],
        conversation: List[Dict[str, str]],
        final_response: str,
    ) -> Dict[str, Any]:
        """Score the completed conversation.

        Args:
            sample: The original dataset sample.
            conversation: Full conversation history (all turns).
            final_response: The model's final response text.

        Returns:
            {
                "correct": bool,
                "score": float,       # 0.0 to 1.0
                "details": dict,      # Scoring details (stored in scoring_details column)
            }
        """
        pass

    async def execute_tools(
        self,
        tool_calls: List[Dict[str, Any]],
        sample: Dict[str, Any],
    ) -> List[Dict[str, str]]:
        """Execute tool calls and return tool result messages.

        Default implementation returns error messages (no tools executed).
        Override in subclasses that support specific tool types.

        Args:
            tool_calls: List of tool call dicts from the model.
            sample: The dataset sample (for context).

        Returns:
            List of {"role": "tool", "content": str} messages to append.
        """
        results = []
        for call in tool_calls:
            tool_name = call.get("name", "unknown")
            results.append({
                "role": "tool",
                "content": f"Error: Tool '{tool_name}' is not implemented in this benchmark.",
            })
        return results

    async def _get_model_context_limit(self, model_name: str) -> int:
        """Query LM Studio for the model's actual loaded context window.

        Checks /api/v1/models for loaded_instances[].config.context_length
        (the actual limit the model was loaded with), then falls back to
        max_context_length. Returns the default fallback if unavailable.
        """
        try:
            # /api/v1/models has loaded_instances with config.context_length
            base = self.client.base_url.rsplit("/v1", 1)[0] if "/v1" in self.client.base_url else self.client.base_url
            url = f"{base}/api/v1/models"
            resp = await self.client._get_client().get(url, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                entries = data.get("models", data.get("data", []))
                for entry in entries:
                    key = entry.get("key", entry.get("id", ""))
                    if model_name not in key and key not in model_name:
                        continue
                    # Check loaded instance config first
                    for inst in entry.get("loaded_instances", []):
                        ctx = inst.get("config", {}).get("context_length")
                        if ctx and ctx > 0:
                            logger.info("Model %s loaded context: %d tokens", model_name, ctx)
                            return ctx
                    # Fall back to max_context_length
                    ctx = entry.get("max_context_length")
                    if ctx and ctx > 0:
                        logger.info("Model %s max context: %d tokens (not loaded)", model_name, ctx)
                        return ctx
        except Exception as e:
            logger.warning("Could not fetch model context limit: %s", e)
        logger.info("Using default context limit: %d tokens", _DEFAULT_MAX_CONTEXT_TOKENS)
        return _DEFAULT_MAX_CONTEXT_TOKENS

    def _truncate_conversation(
        self,
        conversation: List[Dict[str, str]],
        max_tokens: int,
    ) -> List[Dict[str, str]]:
        """Truncate oldest turns when conversation exceeds context window.

        Strategy: always preserve the system message (first if role=system)
        and the FIRST user message - the task statement. Dropping it first
        left single-question agent histories (GAIA) with only tool chatter and
        no user message at all, which guaranteed a failed sample. Middle
        messages are dropped oldest-first, tool results are never kept
        without their preceding assistant call, and if the pinned task alone
        exceeds the budget its text is trimmed with an explicit marker.
        Estimates tokens as len(text) / 4 (rough heuristic).

        Args:
            conversation: Full conversation history (mutated in place).
            max_tokens: Maximum estimated input tokens before truncation.

        Returns:
            Truncated conversation (same list, modified in place).
        """
        def _chars(msgs) -> int:
            return sum(len(m.get("content") or "") for m in msgs)

        if _chars(conversation) // 4 <= max_tokens:
            return conversation

        logger.warning(
            "Context overflow: ~%d estimated tokens exceeds %d limit, truncating oldest turns",
            _chars(conversation) // 4, max_tokens,
        )

        system_msg = None
        if conversation and conversation[0].get("role") == "system":
            system_msg = conversation[0]
        messages = list(conversation[1:] if system_msg else conversation)

        # Pin the task statement rather than letting the drop loop eat it.
        pin_idx = next((i for i, m in enumerate(messages) if m.get("role") == "user"), None)
        pinned = messages.pop(pin_idx) if pin_idx is not None else None

        def _assembled():
            return (([system_msg] if system_msg else [])
                    + ([pinned] if pinned else []) + messages)

        # Keep dropping the oldest group (up to the next user message) until
        # the whole assembled history fits.
        while messages and _chars(_assembled()) // 4 > max_tokens:
            drop_end = 0
            for idx, msg in enumerate(messages):
                if idx > 0 and msg.get("role") == "user":
                    drop_end = idx
                    break
            if drop_end == 0:
                drop_end = 1
            messages = messages[drop_end:]
            # An orphaned tool result (its assistant call was dropped) is
            # invalid for strict chat templates and carries no meaning.
            while messages and messages[0].get("role") == "tool":
                messages = messages[1:]

        # Pinned task alone still over budget: trim its text instead of
        # deleting the question outright.
        if _chars(_assembled()) // 4 > max_tokens and pinned is not None:
            marker = "\n[... truncated to fit context ...]"
            others = _chars(_assembled()) - len(pinned.get("content") or "")
            allowed = max(0, max_tokens * 4 - others - len(marker))
            content = pinned.get("content") or ""
            if len(content) > allowed:
                pinned = dict(pinned)
                pinned["content"] = content[:allowed].rstrip() + marker
                logger.warning(
                    "Task prompt trimmed to fit context budget (%d chars kept)", allowed)

        conversation.clear()
        if system_msg:
            conversation.append(system_msg)
        if pinned:
            conversation.append(pinned)
        conversation.extend(messages)
        return conversation

    @staticmethod
    def _ensure_user_first(
        conversation: List[Dict[str, str]],
    ) -> List[Dict[str, str]]:
        """Drop leading non-user messages so the first non-system message is
        user-role (mirrors Tau3's _request_messages for strict chat
        templates like ornith that reject user-less histories)."""
        if not conversation:
            return conversation
        keep_system = conversation[0].get("role") == "system"
        rest = conversation[1:] if keep_system else conversation
        idx = 0
        while idx < len(rest) and rest[idx].get("role") != "user":
            idx += 1
        if idx:
            del rest[:idx]
            conversation[:] = ([conversation[0]] if keep_system else []) + rest
        return conversation

    @staticmethod
    def _initial_conversation(turns: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        """Build the mutable conversation from the sample's seeded turns."""
        conversation: List[Dict[str, str]] = []
        for turn in turns:
            conversation.append({
                "role": turn.get("role", "user"),
                "content": turn.get("content", ""),
            })
        return conversation

    @staticmethod
    def _seed_turn_details(turns: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Seed scoring_details.turns with the initial (untimed) user turns."""
        details: List[Dict[str, Any]] = []
        for turn in turns:
            details.append({
                "turn": -1,
                "role": turn.get("role", "user"),
                "content": turn.get("content", "")[:4000],
            })
        return details

    @staticmethod
    def _turn_detail(
        turn_idx: int,
        role: str,
        content: str,
        gen: Optional[Dict[str, Any]],
        *,
        tool_calls=_NO_TOOL_CALLS,
        **extra: Any,
    ) -> Dict[str, Any]:
        """Build one persisted per-turn record; extras override base fields."""
        gen = gen or {}
        detail: Dict[str, Any] = {
            "turn": turn_idx,
            "role": role,
            "content": content[:4000],
            "tps": gen.get("tps", 0.0),
            "ttft": gen.get("ttft", 0.0),
            "thinking_tokens": gen.get("thinking_tokens", 0),
            "response_tokens": gen.get("response_tokens", 0),
            "prompt_tokens": gen.get("prompt_tokens", 0),
            "elapsed_time": gen.get("elapsed_time", 0.0),
            "stop_reason": gen.get("stop_reason", ""),
        }
        detail.update(extra)
        if tool_calls is not _NO_TOOL_CALLS:
            detail["tool_calls"] = tool_calls
        return detail

    def _failure_result(
        self,
        initial_prompt: str,
        turn_details: List[Dict[str, Any]],
        state: _TurnRunState,
        error_message: str,
        **extra: Any,
    ) -> Dict[str, Any]:
        """Uniform early-exit result (halt / no-user / turn or score failure)."""
        return self._result(
            initial_prompt,
            state.stats(),
            correct=False,
            error_message=error_message,
            scoring_details={"turns": turn_details, **extra},
        )

    async def _try_evaluate_turn(
        self,
        turn_idx: int,
        conversation: List[Dict[str, str]],
        sample: Dict[str, Any],
        params: Dict[str, Any],
        model_name: str,
    ) -> tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Call the (possibly overridden) evaluate_turn; return (result, error)."""
        try:
            result = await self.evaluate_turn(
                turn_idx, conversation, sample, params, model_name
            )
            if not isinstance(result, dict):
                msg = f"evaluate_turn returned {type(result).__name__}, expected dict"
                logger.error(f"evaluate_turn failed at turn {turn_idx}: {msg}")
                return None, f"Turn {turn_idx} failed: {msg}"
            return result, None
        except Exception as e:
            logger.error(f"evaluate_turn failed at turn {turn_idx}: {e}")
            return None, f"Turn {turn_idx} failed: {e}"

    async def _execute_tool_calls(
        self,
        tool_calls: List[Dict[str, Any]],
        sample: Dict[str, Any],
        conversation: List[Dict[str, str]],
        turn_details: List[Dict[str, Any]],
        turn_idx: int,
    ) -> None:
        """Dispatch tools and record each tool result in scoring_details.turns."""
        tool_results = await self.execute_tools(tool_calls, sample)
        conversation.extend(tool_results)
        for tr in tool_results:
            turn_details.append({
                "turn": turn_idx,
                "role": tr.get("role", "tool"),
                "content": tr.get("content", "")[:2000],
                "tool": tr.get("tool", tr.get("name", "")),
            })

    async def _run_closing_turn(
        self,
        sample: Dict[str, Any],
        params: Dict[str, Any],
        model_name: str,
        conversation: List[Dict[str, str]],
        turn_details: List[Dict[str, Any]],
        state: _TurnRunState,
        max_turns: int,
    ) -> None:
        """Opt-in final turn with tools withdrawn (GAIA's reference-agent nudge)."""
        if state.empty_error:
            nudge = (
                "You ran out of room to think. Do not reason further. "
                "State your best answer now from what you already have, "
                "in the requested format."
            )
            closing_reason = "empty_turn"
        else:
            nudge = (
                "No further tool calls are possible. Answer now, using "
                "only what you already have, and state your final answer "
                "explicitly."
            )
            closing_reason = "turn_cap"
        closing_conversation = list(conversation) + [
            {"role": "user", "content": nudge}
        ]
        try:
            result = await self.evaluate_turn(
                max_turns,
                closing_conversation,
                {**sample, "_final_answer_turn": True, "tools": None},
                params,
                model_name,
            )
            response = (result.get("response") or "").strip()
            gen = result.get("gen") or {}
            state.add_gen(gen, keep_last=True)
            if response:
                # Any tool calls the model sneaks into the closing turn
                # are not executed — the nudge says answer only.
                conversation.append({"role": "assistant", "content": response})
                turn_details.append(self._turn_detail(
                    max_turns, "assistant", response, gen,
                    closing=True, closing_reason=closing_reason,
                ))
                state.empty_error = None  # content exists now — grade it
        except Exception as e:
            logger.warning("Closing turn failed: %s", e)

    async def evaluate_sample(
        self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str
    ) -> Dict[str, Any]:
        """Run a full multi-turn conversation and score it.

        This implements the standard BaseBenchmark contract. It manages the
        conversation loop, delegates turn processing to evaluate_turn(),
        executes tools, and calls score() when done.

        Safety limits:
        - max_turns: from sample (default 10) — stops the loop. There is no
          wall-clock cap: an arbitrary time limit would silently score slow
          (but correct) models on low-end hardware as failures.
        - max_context_tokens: queried from model metadata, falls back to sample/default
        """
        max_turns = sample.get("max_turns", 10)
        turns = sample.get("turns", [])

        # Query model's actual context limit from LM Studio metadata
        max_context_tokens = await self._get_model_context_limit(model_name)

        # Build initial conversation from sample's turn list
        conversation = self._initial_conversation(turns)

        # Extract the initial prompt for the result dict
        initial_prompt = conversation[0]["content"] if conversation else ""

        state = _TurnRunState({"thinking": 0, "response": 0, "prompt": 0})
        sample_start = time.time()
        run_id = params.get("_run_id") or params.get("run_id")

        # Per-turn details for persistence (scoring_details.turns) and live progress
        turn_details = self._seed_turn_details(turns)

        for turn_idx in range(max_turns):
            _set_live_turn(run_id, turn_idx + 1, max_turns, time.time() - sample_start)
            # Halt can arrive mid-sample; check at every turn boundary instead
            # of waiting for the whole agentic sample to finish.
            _halt_ev = getattr(self.client, "_halt_event", None)
            if _halt_ev is not None and _halt_ev.is_set() is True:
                _clear_live_turn(run_id)
                return self._failure_result(
                    initial_prompt, turn_details, state, "Halted", halted=True)
            # Context overflow handling: truncate oldest turns if too long
            conversation = self._truncate_conversation(conversation, max_context_tokens)
            # Truncation can leave an assistant/tool-first history, which
            # strict chat templates (e.g. ornith) reject with "No user query
            # found in messages". Re-ensure user-first before sending.
            conversation = self._ensure_user_first(conversation)
            if not any(m.get("role") == "user" and (m.get("content") or "").strip()
                       for m in conversation):
                logger.error("No user message left after truncation at turn %d", turn_idx)
                _clear_live_turn(run_id)
                return self._failure_result(
                    initial_prompt, turn_details, state,
                    "No user message left after context truncation", error_turn=turn_idx)

            result, error_message = await self._try_evaluate_turn(
                turn_idx, conversation, sample, params, model_name
            )
            if error_message is not None:
                _clear_live_turn(run_id)
                return self._failure_result(
                    initial_prompt, turn_details, state, error_message, error_turn=turn_idx)

            response = result.get("response") or ""
            tool_calls = result.get("tool_calls")
            done = result.get("done", False)

            # Accumulate token counts from this turn's generation call
            gen = result.get("gen")
            state.add_gen(gen)

            # The loop detector cut this generation off. Stop the conversation
            # here: every turn calls _reset_rep_state(), so if we continued the
            # next turn would clear the flag and this sample would be scored as
            # a normal partial answer (base.run_evaluation only sees the flag
            # left by the final generation call).
            if gen and gen.get("stop_reason") == "repetition":
                state.repetition_hit = True
                logger.warning(
                    "Repetition detected at turn %d — ending conversation.", turn_idx)
                if response:
                    conversation.append({"role": "assistant", "content": response})
                turn_details.append(self._turn_detail(
                    turn_idx, "assistant", response, gen,
                    stop_reason="repetition", repetition=True, tool_calls=tool_calls,
                ))
                break

            # Early stop: if response is empty and no tool calls, model is done.
            # Do NOT append the empty message — it breaks the Jinja chat template
            # on the next turn (LM Studio throws "Cannot perform operation on undefined values").
            if not response.strip() and not tool_calls:
                # Distinguish "model was cut off mid-thinking" (budget exhausted,
                # answer_content empty, stop_reason == "length") from a model that
                # genuinely produced nothing — the former is a max_tokens problem,
                # not a capability signal, and should not read as a silent failure.
                stop_reason = (gen or {}).get("stop_reason", "")
                state.empty_stop_reason = stop_reason
                no_answer = False
                if gen:
                    try:
                        no_answer = answer_text(gen)[1]
                    except Exception:
                        no_answer = False
                if no_answer:
                    state.empty_error = (
                        NO_ANSWER_ERROR +
                        (f" (stop_reason={stop_reason})" if stop_reason else "")
                    )
                else:
                    state.empty_error = (
                        f"Model produced an empty response at turn {turn_idx}" +
                        (f" (stop_reason={stop_reason})" if stop_reason else "")
                    )
                logger.info(
                    "Empty response at turn %d, stopping — %s", turn_idx, state.empty_error)
                # Record empty turn for debugging (truncated)
                turn_details.append(self._turn_detail(
                    turn_idx, "assistant", "[empty response]", gen,
                    stop_reason=stop_reason,
                ))
                break

            # Append assistant response to conversation (only non-empty).
            # Native (OpenAI-format) tool calls, when present, must be echoed
            # on the assistant message — strict chat templates reject a bare
            # `role: "tool"` message that answers nothing.
            assistant_msg: Dict[str, Any] = {"role": "assistant", "content": response}
            native_tool_calls = result.get("assistant_tool_calls")
            if native_tool_calls:
                assistant_msg["tool_calls"] = native_tool_calls
            conversation.append(assistant_msg)

            # Record per-turn details for scoring_details.turns
            turn_details.append(self._turn_detail(
                turn_idx, "assistant", response, gen, tool_calls=tool_calls))

            # Execute tools if present (before checking done, so score() can see results)
            if tool_calls:
                await self._execute_tool_calls(
                    tool_calls, sample, conversation, turn_details, turn_idx)

            if done:
                state.stopped_done = True
                break

        # Closing turn (gbench/reference-agent pattern, opt-in via sample
        # ["final_answer_nudge"] — GAIA sets it): the official setup gives the
        # model one final turn with tools WITHDRAWN and an explicit "answer
        # now" instruction — either after the tool-turn cap is reached, or
        # when the model ended inside reasoning with no content and no calls.
        # The closing turn is scored like any other; it can never call tools.
        if sample.get("final_answer_nudge") and not state.stopped_done and not state.repetition_hit:
            await self._run_closing_turn(
                sample, params, model_name, conversation, turn_details, state, max_turns)

        _clear_live_turn(run_id)

        # Score the conversation
        try:
            score_result = self.score(sample, conversation, conversation[-1]["content"] if conversation else "")
        except Exception as e:
            logger.error(f"score() failed: {e}")
            return self._failure_result(
                initial_prompt, turn_details, state, f"Scoring failed: {e}")

        # Build the prompt summary (all user turns concatenated)
        prompt_summary = "\n".join(
            m["content"] for m in conversation if m["role"] == "user"
        )

        # Build raw response summary (all assistant turns)
        raw_response = "\n---\n".join(
            m["content"] for m in conversation if m["role"] == "assistant"
        )

        return self._result(
            prompt_summary,
            state.stats(raw_response),
            correct=score_result.get("correct", False),
            error_message=state.empty_error or (None if score_result.get("correct") else score_result.get("details", {}).get("error")),
            scoring_details={
                "score": score_result.get("score", 0.0),
                "turns_used": len([m for m in conversation if m["role"] == "assistant"]),
                "conversation_length": len(conversation),
                "turns": turn_details,
                "max_turns": max_turns,
                "stop_reason": state.empty_stop_reason,
                **score_result.get("details", {}),
            },
        )


