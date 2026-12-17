"""Compatibility shim: history reads moved to :mod:`backend.ops.history`.

Kept so every existing importer (``backend.operations``, ``backend.api``,
``backend.ops.exports`` and the test suite) keeps working unchanged, including
``patch("backend.ops.reads.<name>")``-style targets. New code should import
``backend.ops.history`` directly.
"""

from backend.ops.history import *  # noqa: F401,F403
from backend.ops.history import (  # noqa: F401
    _meta_dict,
    _meta_itl_p95,
    _meta_kb,
    _parse_json_or_invalid,
    _quiesce_runs,
)
