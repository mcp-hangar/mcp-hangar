"""Data models for batch invocations.

Contains data classes for batch call specifications and results,
plus configuration constants.
"""

import json
import threading
from dataclasses import dataclass, field
from typing import Any

from ....application.tasks.tool_pin_context import CurrentToolPin
from ....domain.value_objects.identity import IdentityContext
from .member_health import MemberOutcome


@dataclass(frozen=True)
class ClientRequest:
    """The caller's request a call came in, as a later ``notifications/cancelled`` names it (#2289)."""

    #: The JSON-RPC id, as JSON text so ``1`` and ``"1"`` stay apart.
    request_id: str
    #: The batch the request made, so the calls of one request are told apart
    #: from another's that reused the id.
    batch_id: str

    @classmethod
    def of(cls, request_context: Any, batch_id: str) -> "ClientRequest | None":
        """The HTTP request *request_context* carries, or None: stdio, or no request.

        Accepts a ``ServerRequestContext`` or anything exposing one as
        ``.request_context``, as the identity bridge does. Never raises.
        """
        try:
            inner = getattr(request_context, "request_context", None) or request_context
            request_id = getattr(inner, "request_id", None)
            if getattr(inner, "request", None) is None or request_id is None:
                return None
            return cls(json.dumps(request_id), batch_id)
        except Exception:  # noqa: BLE001 -- a request that cannot be named is one no cancel finds
            return None


# =============================================================================
# Configuration Constants
# =============================================================================

# Per-batch concurrency (what the LLM/caller requests via hangar_call parameter)
DEFAULT_MAX_CONCURRENCY = 10
MAX_CONCURRENCY_LIMIT = 50  # Upper bound for per-batch max_concurrency parameter

# System-wide concurrency limits (configured via config.yaml, shared across batches)
DEFAULT_GLOBAL_CONCURRENCY = 50
"""Default global limit across all mcp_servers and batches (0 = unlimited)."""

DEFAULT_PROVIDER_CONCURRENCY = 10
"""Default per-mcp_server concurrency limit (0 = unlimited)."""

DEFAULT_TIMEOUT = 60.0
MAX_TIMEOUT = 300.0
MAX_CALLS_PER_BATCH = 100
MAX_TOTAL_RESPONSE_SIZE_BYTES = 50 * 1024 * 1024  # 50MB total

DEFAULT_MAX_RETRIES = 3
"""Default number of retry attempts per call."""


# =============================================================================
# Data Classes
# =============================================================================


@dataclass
class CallSpec:
    """Specification for a single call within a batch."""

    index: int
    call_id: str
    mcp_server: str
    tool: str
    arguments: dict[str, Any]
    timeout: float | None = None
    #: Total attempts the caller asked for; None = it did not say, and the configured `retry:` policy decides.
    max_retries: int | None = None
    metadata: dict[str, str] | None = None  # W3C TraceContext headers (traceparent, tracestate)
    progress_token: str | None = None  # Minted upstream progress token (#883)
    #: The caller takes the whole result: no
    #: configured batch truncation cuts it, and no continuation is stored for
    #: it. Set by the facade's ``invoke`` (#1453) and the front door's flat
    #: call (#1609): each returns its result whole, with no way to fetch a
    #: continuation.
    whole_result: bool = False
    #: What authorized this call (#1347), as ``_authorize_calls`` derived it
    #: from the decision that admitted it: the matched role, or ``opa_policy``.
    #: The worker sets it on a copy of the caller's identity, so the call's
    #: audit record names it. Empty when auth is off or nothing decided.
    caller_roles: tuple[str, ...] = ()
    #: Set by the caller when it gives up on the call: the client cancelled
    #: the request that carries it (#2279). A call held for approval is then
    #: abandoned, as when its batch is cancelled, so the record turns
    #: ``cancelled`` at once and nobody can approve it. Only the hold reads it:
    #: a call already granted runs, once. None when the caller has no request
    #: that can be cancelled.
    caller_gone: threading.Event | None = None
    #: The HTTP request the call came in, recorded on its approval so a cancel
    #: that arrives as a request of its own finds it (#2289). None off HTTP.
    client_request: ClientRequest | None = None
    #: A SEP-2322 retry's ``inputResponses`` and the upstream's own
    #: ``requestState``, as wire keys merged into the upstream ``tools/call``
    #: (#2313). None on every other call.
    upstream_input: dict[str, Any] | None = None
    #: The group member a retry must reach: the one that issued its state
    #: (#2313). Only that member is selected; None selects as the group does.
    pinned_member: str | None = None
    #: The caller hands an upstream's ``InputRequiredResult`` on itself, or
    #: answers for it: the front door's flat call (#2313). Any other caller has
    #: no second round (#2426), and the call is reported as not completed (#2429).
    relays_input_required: bool = False

    @property
    def input_responses(self) -> Any:
        """A retry's ``inputResponses``, which the argument-level controls read too (#2342); else None."""
        return (self.upstream_input or {}).get("inputResponses")


@dataclass
class RetryMetadata:
    """Metadata about retry attempts for a call."""

    attempts: int
    retries: list[str]  # List of error types from retries
    total_time_ms: float

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for response."""
        return {
            "attempts": self.attempts,
            "retries": self.retries,
            "total_time_ms": round(self.total_time_ms, 2),
        }


@dataclass
class RelayCapture:
    """Context captured in a batch WORKER when an upstream ``tools/call`` returns
    a task handle, to be governed on the MAIN LOOP (ADR-014 D4).

    The ThreadPoolExecutor worker only DETECTS the upstream task result and
    snapshots the request-scoped context needed to govern it; the actual
    ``store.relay_and_govern(...)`` (register + ``TaskCreated`` emit) runs on the
    main loop at the P3.3 seam, BEFORE the handle reaches the client. Governance
    therefore binds on the request path, never in a worker thread.

    Attributes:
        identity: The worker's :class:`IdentityContext` snapshot (or ``None`` when
            unattributed). Re-bound at the seam so the store's owner cross-check
            sees the same tenant the worker authorized.
        pin: The worker's :class:`CurrentToolPin` snapshot (or ``None`` when the
            call was not digest-pinned). Re-bound at the seam so the governed
            entry is pinned to the digest authorized at invoke time (#320).
        target_server_id: Resolved backend (standalone server or selected group
            member) the task lives on; first half of the composite ledger key.
        correlation_id: Request correlation id (the call's ``call_id``).
        upstream: The raw upstream task-handle dict (``result.result``); handed
            back to the client verbatim once governed.
        logical_mcp_server: Logical mcp_server (or group) id the call targeted.
        tool: Tool name invoked on the call.
        origin_traceparent: The ``batch.call.<tool>`` span's W3C ``traceparent``,
            the origin the task's follow-ups link to (#1281); None when tracing
            is off.
    """

    identity: IdentityContext | None
    pin: CurrentToolPin | None
    target_server_id: str
    correlation_id: str
    upstream: dict[str, Any]
    logical_mcp_server: str
    tool: str
    origin_traceparent: str | None = None


@dataclass
class CallResult:
    """Result of a single call within a batch."""

    index: int
    call_id: str
    success: bool
    result: dict[str, Any] | None = None
    error: str | None = None
    error_type: str | None = None
    elapsed_ms: float = 0.0
    truncated: bool = False
    truncated_reason: str | None = None
    original_size_bytes: int | None = None
    retry_metadata: RetryMetadata | None = None
    continuation_id: str | None = None  # For fetching full response when truncated
    # ADR-014 P3: set by a batch worker when the upstream returned a task handle
    # and the relay kill-switch is on. Carries the captured request context so the
    # MAIN-LOOP seam (relay_seam.py, run by hangar_call and the front door's flat
    # call) can govern the relay; None on every other path.
    relay_capture: "RelayCapture | None" = None
    # What a failed invocation says about the group member that took it
    # (#1409). Set where the executor caught the error; None on every other path.
    member_outcome: MemberOutcome | None = None
    # The aggregate refused the call because its L7 policy could not inspect the
    # arguments (#1295): `hangar.call.outcome=error`, not `deny`.
    l7_evaluator_failed: bool = False
    # The `_meta` of a refusal shaped for its caller (ADR-029 s12); None otherwise.
    refusal_meta: dict[str, Any] | None = None
    # When a refusal that clears by waiting clears, where the gate knows (ADR-029 s12.2).
    retry_after_s: float | None = None
    # What the upstream answered when it reported its own failure (`isError: true`):
    # the whole result, untouched, so its `_meta` envelopes (SEP-3313, SEP-2643),
    # `structuredContent` and every content block reach the caller as sent (#1900).
    # None for a failure Hangar raised itself and for every success.
    upstream_result: dict[str, Any] | None = None
    # The upstream's `-32021` (code, message, `requiredCapabilities`), which the
    # front door may answer its caller with (#2315). Never serialized: no other
    # surface shows it. None for every other failure and every success.
    upstream_missing_capability: dict[str, Any] | None = None
    # The server that answered a successful call: for a group, the member it
    # selected (#2313). None for every failure.
    served_by: str | None = None


@dataclass
class BatchResult:
    """Result of a batch invocation."""

    batch_id: str
    success: bool
    total: int
    succeeded: int
    failed: int
    elapsed_ms: float
    results: list[CallResult] = field(default_factory=list)
    cancelled: int = 0


@dataclass
class ValidationError:
    """Validation error for a single call."""

    index: int
    field: str
    message: str
