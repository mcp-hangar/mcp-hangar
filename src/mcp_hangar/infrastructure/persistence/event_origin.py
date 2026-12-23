"""The trace a stored event came from, kept beside it in the `metadata` column.

A replica that tails the log applies a peer's event with no idea which request
produced it. The row carries the answer as data: the W3C `traceparent` of the
span the event was appended under, and the instance that produced it (ADR-029
s8, #1288). Nothing else goes in, so its size is bounded and it holds nothing
from the event. It is not part of `data`, so replay never sees it.

It is optional in both directions. An append with no span writes NULL, and a
NULL, a row from before this existed, or anything malformed reads as "origin
unknown", which gives no link. It never stops an event from loading.
"""

import json
import re
from typing import Any

from mcp_hangar.domain.events import DomainEvent
from mcp_hangar.errors import bounded_error_type

_TRACEPARENT_SHAPE = re.compile(r"[0-9a-f]{2}-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}")

#: Longer than anything `origin_metadata` writes, so never parsed.
_MAX_METADATA_CHARS = 1024


def origin_metadata(traceparent: str | None, event: DomainEvent) -> str | None:
    """The `metadata` value for one event row as JSON text, or None when its origin is unknown."""
    if traceparent is None:
        return None
    return json.dumps({"origin": {"traceparent": traceparent, "producer": bounded_error_type(event.produced_by)}})


def origin_traceparent(metadata: Any) -> str | None:
    """The `traceparent` in a stored `metadata` value, or None when it has none that is well formed.

    Accepts JSON text (SQLite) and the object psycopg2 makes of a JSONB value.
    """
    if isinstance(metadata, str):
        if len(metadata) > _MAX_METADATA_CHARS:
            return None
        try:
            metadata = json.loads(metadata)
        except (ValueError, RecursionError):
            return None
    origin = metadata.get("origin") if isinstance(metadata, dict) else None
    traceparent = origin.get("traceparent") if isinstance(origin, dict) else None
    if isinstance(traceparent, str) and _TRACEPARENT_SHAPE.fullmatch(traceparent):
        return traceparent
    return None
