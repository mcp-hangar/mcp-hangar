"""Whether an upstream tool definition can be served at all (#2398, #2399)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..._sdk_compat import Tool as MCPTool
from .digest_computation import compute_three_digests, compute_tool_digest


def definition_fault(tool: Mapping[str, Any]) -> str | None:
    """Why *tool* cannot be served, as the error type that said so, or None when it can (#2398, #2399).

    A definition is served when it encodes as UTF-8 JSON, validates as an MCP
    ``Tool`` and has the digests of either pin form. A lone surrogate in any field has no UTF-8
    encoding, so no response can carry it and no digest covers it; a
    description that is not a string is not a ``Tool``. The whole definition is
    checked, not only the fields a pin serves (ADR-033: such a tool fails
    closed alone, in every enforcement mode, pinned or not).
    """
    try:
        json.dumps(tool, ensure_ascii=False).encode("utf-8")
        MCPTool.model_validate(dict(tool))
        compute_tool_digest(dict(tool))
        compute_three_digests(dict(tool))
    except (ValueError, TypeError) as exc:  # pydantic's ValidationError is a ValueError
        return type(exc).__name__
    return None
