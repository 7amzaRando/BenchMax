"""One carrier for the run-option block shared by start/resume/batch/queue.

Before this module the same ten fields (provider URL + key, sampling, context
and stream knobs) were repeated across every signature in the run-start chain
and passed positionally. ``RunOptions`` is now threaded through as a single
argument; ``backend/api.py`` maps the Pydantic request models into it at the
boundary so the public REST request/response shapes stay identical.
"""

from dataclasses import dataclass, fields
from typing import Any, Mapping, Optional


# Keyword spellings used by older call sites, stored run parameters and
# persisted queue rows. from_mapping() normalises them to field names.
_FIELD_ALIASES = {
    "temp": "temperature",
    "sys_prompt": "system_prompt",
    "disable_rep_detection": "disable_repetition_detection",
    "max_completion_tokens": "max_tokens",
}


@dataclass(frozen=True)
class RunOptions:
    """Immutable run-option block (defaults mirror the API's BaseRunParams)."""

    api_url: str = ""
    api_key: str = ""
    temperature: Optional[float] = None
    max_tokens: int = 2048
    system_prompt: str = ""
    quick_test: bool = False
    disable_repetition_detection: bool = False
    context_length: Optional[int] = None
    stream_timeout: Optional[float] = None
    stream_retries: Optional[int] = None
    # Pause the run when the no-answer rate climbs (reasoning models burning
    # the whole budget mid-thinking). Warn-only in the UI unless checked.
    # None means "not specified" so a resume keeps the run's stored value.
    pause_on_no_answer: Optional[bool] = None
    # Extra sampling knobs (Aider Polyglot (Native) writes them on every
    # request; other benchmarks ignore them). None means "not specified":
    # the key is omitted from stored params and consumers apply their own
    # defaults, so per-model vendor-best sampling can be launched per run.
    top_p: Optional[float] = None
    top_k: Optional[int] = None
    min_p: Optional[float] = None
    presence_penalty: Optional[float] = None
    frequency_penalty: Optional[float] = None
    repeat_penalty: Optional[float] = None
    aider_max_chat_history_tokens: Optional[int] = None
    # Aider Polyglot (Native): toggle upstream auto_lint (default True). None
    # means "not specified": the key is omitted from stored params and the
    # runner applies the upstream default (True), so A/B runs can be launched
    # per run while keeping default behavior identical.
    aider_auto_lint: Optional[bool] = None
    # Free-text annotation saved on the Run row at launch (e.g. "KV cache:
    # Q8_0 · Batch size: 512") so runs of the same model can be compared.
    notes: str = ""

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], *, ignore_unknown: bool = True,
                     **overrides: Any) -> "RunOptions":
        """Build from a request dump, stored parameters or a queue entry.

        Unknown keys are ignored by default because request models carry
        non-option fields (model, benchmark, run_id, ...); pass
        ``ignore_unknown=False`` for a strict parse (legacy scheduler
        keywords). ``overrides`` win over ``data`` (e.g. an already
        SSRF-validated ``api_url``).
        """
        known = {f.name for f in fields(cls)}
        values: dict[str, Any] = {}
        for key, value in data.items():
            name = _FIELD_ALIASES.get(key, key)
            if name in known:
                values[name] = value
            elif not ignore_unknown:
                raise TypeError(f"unexpected run option: {key!r}")
        values.update(overrides)
        return cls(**values)


def resolve_run_options(options: Optional[RunOptions] = None,
                        legacy: Optional[Mapping[str, Any]] = None,
                        *, temperature_default: Optional[float] = None) -> RunOptions:
    """Merge one explicit ``RunOptions`` with the pre-refactor keyword spellings.

    Exactly one of ``options``/``legacy`` may be given. ``temperature_default``
    reproduces a call site's historical temperature default only when the
    caller supplied neither form (the API path always supplies ``options``, so
    an explicit ``None`` temperature keeps meaning "omit the parameter").
    """
    if options is not None and legacy:
        raise TypeError("pass RunOptions or legacy run-option keywords, not both")
    if legacy:
        data = dict(legacy)
        if temperature_default is not None:
            # Inserted first so an explicit temp/temperature in ``legacy`` wins.
            data = {"temperature": temperature_default, **data}
        return RunOptions.from_mapping(data, ignore_unknown=False)
    if options is not None:
        return options
    if temperature_default is not None:
        return RunOptions(temperature=temperature_default)
    return RunOptions()
