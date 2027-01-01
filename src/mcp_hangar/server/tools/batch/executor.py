"""Batch execution engine.

Provides parallel execution of batch invocations with:
- ThreadPoolExecutor for concurrent execution
- Two-level semaphore concurrency control (global + per-mcp_server)
- Single-flight pattern for cold starts
- Cooperative cancellation
- Circuit breaker integration
- Response truncation
"""

import asyncio
import contextvars
import threading
import time
import uuid
from collections.abc import Callable, Coroutine
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal, TypeVar, cast

from mcp_types.methods import is_input_required

from ....application.commands import InvokeToolCommand, StartMcpServerCommand
from ....application.group_events import publish_group_events
from ....application.read_models.tool_projection import get_tool_projection_registry
from ....application.services.mutator_pipeline import MutatorPipeline
from ....application.services.validator_pipeline import ValidatorPipeline
from ....application.tasks.tool_pin_context import CurrentToolPin, get_current_tool_pin, set_current_tool_pin
from ....context import bind_routing_headers, get_identity_context, identity_context_var, release_routing_headers
from ....domain.contracts.mutator import MutationContext
from ....domain.contracts.validator import Part, ValidationContext
from ....domain.events import (
    BatchCallCompleted,
    BatchInvocationCompleted,
    BatchInvocationRequested,
    ToolCallRefused,
    ToolWithdrawnRejected,
)
from ....domain.exceptions import (
    CannotStartMcpServerError,
    EgressPolicyDeniedError,
    ToolDefinitionChangedError,
    ToolDefinitionInvalidError,
    UpstreamPeerKeyMismatchError,
)
from ....domain.model.mcp_server import (
    DEAD_NOT_REVIVED_BY_CALLS,
    START_REFUSED_IN_BACKOFF,
    START_REFUSED_NOT_REVIVED_BY_CALLS,
)
from ....domain.model.mcp_server_group import MemberSelection, RouteReason
from ....domain.policies.header_exposure import set_group_owners
from ....domain.services import get_tool_access_resolver
from ....domain.services.access_decision import decide
from ....domain.services.digest_validator import DigestValidator
from ....domain.services.governance_overlays import read_as_one_set
from ....domain.value_objects import DigestEnforcement, DigestPolicy
from ....domain.value_objects.access import GATE_TOOL_ACCESS, Decision, Target
from ....domain.value_objects.access import Caller as AccessCaller
from ....domain.value_objects.identity import IdentityContext
from ....domain.value_objects.tool_digest import JudgedTool
from ....domain.value_objects.truncation import ContinuationOwner
from ....errors import ExpectedRefusal, bounded_error_type
from ....fastmcp_server.header_verdicts import can_withhold, withholding_verdict
from ....infrastructure.observability.l7_verdicts import (
    L7Decision,
    L7VerdictHolder,
    bounded_l7_decision,
    holding_l7_verdict,
    record_l7_decision,
)
from ....infrastructure.observability.startup_spans import StartupSpanAdapter
from ....infrastructure.single_flight import SingleFlight
from ....logging_config import get_logger
from ....metrics import (
    BATCH_CALLS_TOTAL,
    BATCH_CANCELLATIONS_TOTAL,
    BATCH_CIRCUIT_BREAKER_REJECTIONS_TOTAL,
    BATCH_CONCURRENCY_GAUGE,
    BATCH_DURATION_SECONDS,
    BATCH_SIZE_HISTOGRAM,
    TENANT_QUOTA_REFUSALS_TOTAL,
    TOOL_ACCESS_DENIED_TOTAL,
)
from ....negotiation import (
    read_protocol_negotiation,
    reset_current_protocol_negotiation,
    set_current_protocol_negotiation,
)
from ....observability.conventions import GATE_REASONS, MCP, Caller, Gate, GenAI, McpServer, Retry, Route, Shaping
from ....observability.tracing import (
    caller_ids_on_spans,
    current_traceparent,
    extract_trace_context,
    get_tracer,
    record_call_outcome,
    record_gate_decision,
    record_handled_failure,
    record_mutation,
    record_pin_change_class,
    record_retry_attempt,
    record_route,
    settle_failed_call,
)
from ....retry import RetryPolicy, RetryResult, configured_retry_policy, retry_sync
from ....stream_ids import MCP_SERVER
from ...context import get_context
from ...state import GROUPS
from .concurrency import ConcurrencyManager, get_concurrency_manager
from .hold_clock import held_for_approval
from .member_health import MemberOutcome, member_outcome
from .models import BatchResult, CallResult, CallSpec, RelayCapture, RetryMetadata
from .refusal_shape import DISPATCH_REFUSALS, Disposition, disposition, shape_refusal
from .relay_seam import upstream_task
from .shutdown import batch_abandoned_error, track_batch, untrack_batch, wait_unless_abandoned
from .tenant_admission import CONCURRENCY, NO_BUDGET, RATE, Grant, Refusal, Reservation, get_tenant_admission

logger = get_logger(__name__)

#: What a caller refused by its tenant's execution budget is told, by reason (#1445).
_TENANT_QUOTA_MESSAGES = {
    NO_BUDGET: "No execution budget is configured for this tenant",
    CONCURRENCY: "This tenant's execution budget is exhausted: too many calls in flight",
    RATE: "This tenant's execution budget is exhausted: calls started too fast",
}

#: What a caller is told when the upstream answered with a request for input
#: this path has no second round to carry (#2429), and the code it is told with.
INPUT_REQUIRED_UNSUPPORTED = "InputRequiredNotSupported"
INPUT_REQUIRED_UNSUPPORTED_TEXT = (
    "The upstream needs input from the client to answer this call, and hangar_call cannot carry that "
    "request. The front door's flat tools/call can, with protocol revision 2026-07-28."
)

#: Refusals that mean the gate machinery broke, not that it said no: `error`,
#: not `deny` (ADR-029 s5). The call stops either way.
_GATE_ERRORS = frozenset({"McpServerStartError", "ApprovalGateError", "ApprovalRevalidationError"})

#: Refusals raised past the gates rather than returned by one: the aggregate's
#: L7 policy (#1295), a spent command-bus rate-limit budget, and an upstream
#: whose TLS key is not in its key list (ADR-030 §5). A call they end
#: is `deny`, not `error` -- each is the gateway answering on purpose, which is
#: what `ExpectedRefusal` marks. `tests/unit/test_refusal_span_status.py` holds
#: this set to the exceptions carrying that marker, so a new one cannot be
#: recorded as a failure here while the tracer treats it as a refusal.
_REFUSED_AT_DISPATCH = frozenset(DISPATCH_REFUSALS)

#: The dispatch refusals the aggregate's L7 policy raises (#1295). Their log line
#: carries the verdict's bounded fields, not the policy's joined reasons.
_L7_REFUSALS = frozenset({"EgressPolicyDeniedError", "EgressPolicyApprovalRequiredError"})


#: How often one attempt judges the pins again because the definition changed
#: under it (#2522). Each needs one more change since the last. A tool that
#: still changes after that is refused, unsent, when a pin of it is in `block`.
_DEFINITION_CHANGES = 3


def _inbound_trace_meta(ctx: Any) -> dict[str, str]:
    """Read SEP-414 trace keys from the inbound request's ``params._meta``.

    Returns only ``traceparent``/``tracestate`` (``baggage`` is deliberately
    excluded pending cross-tenant scrubbing). Best-effort fault barrier: trace
    context is a convention (SEP-414 MAY), so any failure to read it returns
    ``{}`` and never breaks the call.
    """
    try:
        req_meta = ctx.request_context.meta
        if req_meta is None:
            return {}
        dumped = req_meta.model_dump(exclude_none=True) if hasattr(req_meta, "model_dump") else dict(req_meta)
        return {k: str(v) for k, v in dumped.items() if k in ("traceparent", "tracestate") and isinstance(v, str)}
    except Exception:  # noqa: BLE001 -- fault barrier: trace reading must not break invocation
        return {}


def _call_span_parent(carrier_context: Any) -> dict[str, Any]:
    """Keyword arguments placing a ``batch.call`` span in its trace (#1270).

    A valid ambient span is the parent: ``batch.execute`` in the worker, whose
    context the worker inherited, under the SDK's SERVER span that already
    parented the request on the caller's ``_meta``. The extracted carrier parents
    the span only when there is no valid ambient span, as for a direct executor
    caller. A carrier naming another trace than the ambient span is kept as a
    link rather than dropped. ``None`` means tracing is off: no OTel state is read.
    """
    if carrier_context is None:
        return {}
    from opentelemetry import trace

    ambient = trace.get_current_span().get_span_context()
    if not ambient.is_valid:
        return {"context": carrier_context}
    carried = trace.get_current_span(carrier_context).get_span_context()
    if carried.is_valid and carried.trace_id != ambient.trace_id:
        return {"links": [trace.Link(carried)]}
    return {}


def _retry_outcome(result: RetryResult) -> str:
    """How a retried operation ended, in three words rather than two numbers.

    `exhausted` and `non_retryable` both arrive as "not successful" with an
    error type, and they mean opposite things to whoever is reading: one says
    the upstream kept failing and the budget ran out, the other says the first
    failure was never worth retrying. `retry_sync` records an attempt only when
    it is about to retry, so an empty attempt list on a failure is exactly the
    second case.
    """
    if result.success:
        return Retry.SUCCESS
    return Retry.EXHAUSTED if result.attempts else Retry.NON_RETRYABLE


def _identity_span_attributes() -> dict[str, str]:
    """Identity attributes for the governance enrichment boundary (ADR-029 s4).

    Read once, from the bound identity context and from nothing else. Baggage is
    not a source: anything that forwards a request can write it, so a caller id
    taken from there would be a claim this gateway never authenticated. Unknown
    values are omitted rather than exported empty, so a query on
    ``mcp.caller.tenant_id`` selects the calls that actually had a tenant
    instead of every call ever made.

    Deliberately not ``gen_ai.operation.name=execute_tool`` or
    ``mcp.method.name=tools/call``: those name the upstream call. ADR-029 keeps
    them on the one CLIENT span ``execute_tool <tool>``; repeating them here
    would invite a GenAI-aware backend to count one invocation twice. The
    caller's roles are never set: they go on the audit record only (#1347).

    The caller's own identifiers -- ``mcp.caller.id``, ``mcp.user.id``,
    ``mcp.agent.id`` and ``mcp.session.id`` -- are set only when the operator
    opted in with ``observability.tracing.caller_ids`` (#1580): the #1276
    contract keeps them off spans by default, as ADR-029 s10 records. Type,
    tenant and correlation id are not personal identifiers and always go.
    """
    identity = get_identity_context()
    if identity is None:
        return {}
    caller = identity.caller
    candidates = {
        Caller.TYPE: caller.principal_type,
        Caller.TENANT: caller.tenant_id,
        MCP.CORRELATION_ID: identity.correlation_id,
    }
    if caller_ids_on_spans():
        candidates |= {
            Caller.ID: caller.user_id or caller.agent_id,
            MCP.USER_ID: caller.user_id,
            MCP.AGENT_ID: caller.agent_id,
            MCP.SESSION_ID: caller.session_id,
        }
    return {key: value for key, value in candidates.items() if value}


def _bind_caller_roles(call: CallSpec) -> contextvars.Token[IdentityContext | None] | None:
    """Bind a copy of the caller's identity naming what authorized *call* (#1347), or nothing.

    The copy is this call's: the batch's identity is not changed, so one call's
    role never reaches another's record. Everything the call publishes -- its
    invocation events, a gate's ``ToolCallRefused`` -- reads it from here.
    Nothing reads it onto a span (#1276, #1580).
    """
    identity = get_identity_context()
    if not call.caller_roles or identity is None:
        return None
    return identity_context_var.set(identity.with_roles(call.caller_roles))


def _inbound_meta_dict(ctx: Any) -> dict[str, Any] | None:
    """Return the inbound request's ``params._meta`` as a plain dict, or ``None``.

    Best-effort fault barrier mirroring ``_inbound_trace_meta``: pydantic ``Meta``
    models are dumped, plain mappings are copied, and any failure yields ``None``
    so a missing/malformed ``_meta`` never breaks the call.
    """
    try:
        req_meta = ctx.request_context.meta
        if req_meta is None:
            return None
        if hasattr(req_meta, "model_dump"):
            return dict(req_meta.model_dump(exclude_none=True))
        return dict(req_meta)
    except Exception:  # noqa: BLE001 -- fault barrier: meta reading must not break invocation
        return None


def _is_task_result(result: dict[str, Any]) -> bool:
    """Return True if an upstream ``tools/call`` result is an MCP task handle.

    In either shape an upstream sends one: the current flat ``resultType: "task"``
    result, or the older nested ``{"task": {...}}``. The relay seam's
    :func:`~.relay_seam.upstream_task` decides, so what is captured here is what
    the seam registers (#1405).
    """
    return upstream_task(result) is not None


#: Per worker thread: the approval id the gate granted for the call this thread
#: is running, read at dispatch. Holds no event loop -- see
#: `_run_approval_coroutine`.
_approval_loop_local = threading.local()

_T = TypeVar("_T")


def _run_approval_coroutine(coro: Coroutine[Any, Any, _T]) -> _T:
    """Run one approval-gate coroutine to completion on an event loop of its own.

    The loop is torn down before this returns, however the coroutine ends:
    pending tasks cancelled, async generators closed, the default executor
    shut down and its thread joined, and the loop closed with its selector.
    The default executor is where `ApprovalHoldRegistry.wait_slice` waits,
    through `asyncio.to_thread`.

    Before #1452 the loop was kept per worker thread and closed only at
    interpreter exit. `execute()` builds a new ThreadPoolExecutor per batch,
    so nearly every held call ran on a fresh thread and left its loop behind,
    with the loop's file descriptors and an idle `asyncio_0` thread, for the
    life of the process.

    A loop per run rather than one shared, long-lived loop: the gate's
    coroutines read storage and send deliveries that may block, and every
    hold waits in the loop's default executor. On one shared loop a slow call
    would stall every other held call, and the default executor's worker cap
    would queue their waits past their slices. A loop of its own keeps each
    hold as isolated as it was. The cost is one new selector per run, paid
    only by a call that is actually held for a human, or revalidated after one.

    Cross-loop signalling is unchanged: the hold registry uses
    `threading.Event`, not `asyncio.Event`, because `resolve()` runs on
    FastMCP's main loop while `check()` waits here on a different loop.

    `loop_factory` leaves the thread's current-loop slot alone, as the
    `asyncio.new_event_loop()` this replaces did. `asyncio.run()` would set it
    and then clear it, which a caller on the main thread would notice.
    """
    with asyncio.Runner(loop_factory=asyncio.new_event_loop) as runner:
        return runner.run(coro)


class _LoneCallThreads:
    """Kept worker threads for batches of one call, one call per thread at a time (#2347).

    A batch of one call is every front-door `tools/call`. Each used to build
    a ThreadPoolExecutor and start its thread, then discard both. Here the
    one-thread pool is kept and lent to the next lone call instead.

    `submit` never queues a call behind another: a thread is lent to one call
    until that call's future is done, and when *limit* threads are all lent it
    returns None, and the batch builds a pool of its own as before. So a call
    held for approval, or left running by an abandoned batch (#2097), delays
    no other call. *limit* bounds only how many threads are kept.

    The batch still waits on the call's future from its own thread, so the
    global timeout, the abandonment and fail-fast are what they were. What a
    kept thread carries from one call to the next is its thread-local state;
    context variables are still copied per call by the caller. A stop ends the
    idle ones (`release_idle`).
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._idle: list[ThreadPoolExecutor] = []
        self._threads = 0

    def submit(self, fn: Callable[..., _T], /, *args: Any) -> Future[_T] | None:
        """Run *fn* on a kept thread; None when every one of them is lent."""
        with self._lock:
            if self._idle:
                # The one lent last: its per-thread caches are the warmest.
                thread = self._idle.pop()
            elif self._threads < self._limit:
                thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="hangar-lone-call")
                self._threads += 1
            else:
                return None
        try:
            future = thread.submit(fn, *args)
        except BaseException:
            self._give_back(thread)
            raise
        future.add_done_callback(lambda _done: self._give_back(thread))
        return future

    def _give_back(self, thread: ThreadPoolExecutor) -> None:
        with self._lock:
            self._idle.append(thread)

    def release_idle(self) -> None:
        """End every thread not lent to a call, and wait for it; the next lone call starts one again."""
        with self._lock:
            idle, self._idle = self._idle, []
            self._threads -= len(idle)
        for thread in idle:
            thread.shutdown()


#: As many as anyio's default worker pool, which a front-door call arrives on.
_LONE_CALL_THREADS = 40

_lone_call_threads = _LoneCallThreads(_LONE_CALL_THREADS)


def release_idle_lone_call_threads() -> None:
    """End the kept threads no call is running on. For a stop, and for a test that counts threads."""
    _lone_call_threads.release_idle()


#: Sentinel: "not looked up yet", distinct from a genuine "no such projection".
_UNRESOLVED = object()


def owners_by_member() -> dict[str, tuple[str, ...]]:
    """Each group member's server id, mapped to the ids of every group that owns it.

    The groups are in config order. Read from the ``GROUPS`` that
    ``_gate_resolve_target`` resolves a group id against. ``hangar_call`` and
    the front door both read group ownership from here, so the two cannot
    disagree about which groups govern a member.
    """
    owners: dict[str, tuple[str, ...]] = {}
    for group_id, group in list(GROUPS.items()):
        for member in group.members:
            held = owners.get(member.id, ())
            if group_id not in held:
                owners[member.id] = (*held, group_id)
    return owners


def _groups_owning(server_id: str) -> tuple[str, ...]:
    """The ids of every group *server_id* is a member of.

    A group member is in the server repository like any other server, so a
    caller can name it directly instead of naming its group. The call still
    goes to that member, but the member is governed by each group that owns
    it, on top of its own policy. With several owners, deny wins: a member of
    two groups is refused a tool either group denies, withdraws or pins.
    """
    return owners_by_member().get(server_id, ())


# The HTTP client reads group ownership from here too, before it mirrors a
# tool's `Mcp-Param-*` headers (#2011): the same blocks govern it.
set_group_owners(_groups_owning)


#: What a call refused by tool access is told. A task's follow-up is told the same (#1473).
_TOOL_ACCESS_DENIED = "Tool not available for this mcp_server"
#: The `error_type` of a tool withheld for its header annotations (#2253).
_HEADER_WITHHELD = "ToolHeaderWithheldError"
#: The `error_type` of a tool whose upstream definition cannot be served (#2398, #2399).
_DEFINITION_INVALID = "ToolDefinitionInvalidError"


def _withdrawn_message(tool: str) -> str:
    """What a call of a withdrawn *tool* is told. A task's follow-up is told the same (#1473)."""
    return f"Tool '{tool}' is withdrawn for this tenant"


def _selection(group: Any, tenant_id: str | None, pinned_member: str | None) -> MemberSelection:
    """The member a call to *group* goes to, and why; a pinned retry (#2313) gets its member, if routable, or none."""
    if pinned_member is None:
        return cast(MemberSelection, group.select_member_with_reason(tenant_id))
    member = next((m for m in group.route_candidates(tenant_id) if m.id.value == pinned_member), None)
    return MemberSelection(member, RouteReason.PINNED if member is not None else RouteReason.NO_AVAILABLE_MEMBER)


def _target(mcp_server: str, is_group: bool, target_server_id: str, owning_groups: tuple[str, ...]) -> Target:
    """What a call named, typed for `decide()` (#1784).

    - A call naming a group: the group, and the member ``_gate_resolve_target``
      selected, whose policy is keyed by its SERVER id (#1164). The pipeline
      presets ``target_server_id`` to the id the call named, so the group's own
      id there means no member was selected.
    - A call naming a server: the server, and the groups that own it, read
      with the overlays (#1488).

    `Target.policy_scopes` derives from this the scopes the access gate, the
    approval gate, the re-check after a hold and a task's follow-ups all ask,
    each with the caller's tenant. The approval gate used to ask only the
    named server, with no tenant.
    """
    if is_group:
        member = target_server_id if target_server_id and target_server_id != mcp_server else None
        return Target.group(mcp_server, member_server=member)
    return Target.server(mcp_server, owning_groups=owning_groups)


def _access_caller(tenant_id: str | None) -> AccessCaller:
    """Who asks, for `decide()`: the tenant the gates read, and the identity bound to this call, if any.

    *tenant_id* is the pipeline's, read once before member selection, and is
    not read again here: a task's follow-up carries the tenant that created
    the task and may run with no identity bound (#1473). An empty tenant is no
    tenant, which in a ``front_door`` topology is the resolver's fail-closed
    missing-identity branch. Roles are carried, not consulted (#1763).
    """
    identity = get_identity_context()
    bound = identity.caller if identity is not None else None
    principal = (bound.user_id or bound.agent_id) if bound is not None else None
    roles = frozenset(role for role in bound.roles if role) if bound is not None else frozenset()
    return AccessCaller(principal_id=principal or None, tenant_id=tenant_id or None, roles=roles)


def _resolve_projection(
    proj_registry: Any, mcp_server: str, tool: str, tenant_id: str | None, target_server_id: str
) -> Any:
    """The tool's projection under the id a call named, else under the member it went to (#1040)."""
    resolved = proj_registry.resolve(mcp_server, tool, tenant_id)
    if resolved is None and target_server_id and target_server_id != mcp_server:
        resolved = proj_registry.resolve(target_server_id, tool, tenant_id)
    return resolved


def _upstream_of(server: Any) -> str | None:
    """The identity of the upstream *server* fronts, or None when it cannot say (#1802)."""
    identity = getattr(server, "upstream_identity", None)
    return identity() if callable(identity) else None


@dataclass(frozen=True)
class _Governance:
    """What governs one call, decided against one configuration's overlays (#1431).

    The access, withdrawal, pin and approval gates each act on their part of
    it. They used to read the overlays themselves, one gate after another, so a
    reload that landed between two gates could combine two files. A reload
    that moves a control from `tools.deny_list: [t]` to
    `tool_projection.withdrawn: [t]` let `t` through on the new policy and the
    previous withdrawals, which neither file allows. `_decide_governance`
    makes the whole decision through `read_as_one_set` before a gate acts on
    any of it. The groups that own a member named directly are read in it too
    (#1488): a reload swaps the membership with the overlays, and a member
    moved from one group to another was otherwise governed by the group it
    left, under that group's new policy.
    """

    #: The tenant every overlay was asked for: the caller's.
    tenant_id: str | None
    #: What the call named, as `_gate_resolve_target` resolved it: a group and
    #: the member it selected, or a server and the groups that own it, read
    #: with the overlays. Its `policy_scopes()` are the scopes `decision` asked.
    target: Target
    #: The one decision every surface makes (#1784): tool access over every
    #: scope, deny wins, then withdrawal, then which policy routes the tool to
    #: a human. The access, withdrawal and approval gates each act on their part.
    decision: Decision
    #: The tool's projection as the call resolves it (`_resolve_projection`). None: not in the catalogue.
    projection: Any
    #: ``(id, pin, mode)`` for each pin the call must match: the pins of the
    #: groups of a member named directly, or of the member a group selected,
    #: first, and the pin of the id the call named last. Each carries the id
    #: that declared it and what that id does with a mismatch for this tenant.
    pins: tuple[tuple[str, Any, DigestPolicy], ...]
    #: The L7 egress policy of the server the call is ROUTED to, which the
    #: approval gate routes the call on (`BatchExecutor._l7_approval_rule`).
    #: For a call naming a group, the member `_gate_resolve_target` selected
    #: (#1499). None: that server has none, or it was not looked up.
    l7_policy: Any = None

    @property
    def owning_groups(self) -> tuple[str, ...]:
        """The groups that own the server the call names. Empty for a group, and for a server in no group."""
        return self.target.owning_groups

    @property
    def allowed(self) -> bool:
        """Whether the policy of every scope the target names allows the tool. Deny wins."""
        return self.decision.gate != GATE_TOOL_ACCESS

    @property
    def withdrawn(self) -> bool:
        """Whether the tool is withdrawn for the tenant, asked once access allowed it."""
        return self.decision.withdrawn

    @property
    def approval_policy(self) -> Any:
        """The policy that routes the tool to a human, or None."""
        return self.decision.approval_policy


def _l7_policy_of(servers: Any, mcp_server_id: str) -> Any:
    """The L7 egress policy of the server *servers* holds under *mcp_server_id*, or None."""
    try:
        server = servers.get(mcp_server_id)
    except Exception:  # noqa: BLE001 -- resolution problems belong to the invoke path's own errors
        return None
    return getattr(server, "l7_policy", None)


def _decide_governance(
    resolver: Any,
    proj_registry: Any,
    mcp_server: str,
    tool: str,
    tenant_id: str | None,
    *,
    is_group: bool,
    target_server_id: str,
    servers: Any = None,
) -> _Governance:
    """Decide what governs a call of *tool* on *mcp_server* for *tenant_id*. Run it through `read_as_one_set`.

    It reads the groups that own a member named directly, the policies, the
    withdrawals, the pins and their modes, and the L7 egress policy, and
    changes nothing, so it can be made again when a reload swaps them while it
    runs.

    Args:
        mcp_server: The id the call named: a group or a server.
        is_group: Whether that id names a group, as `_gate_resolve_target` found it.
        target_server_id: The server the call goes to. For a group, the member it selected.
        servers: The server repository the L7 egress policy of the call's
            target server is read from. None: it is not read.
    """
    # Which groups own a member named directly, read with the overlays that
    # govern it: never the previous file's groups with the new file's
    # policies (#1488).
    owning_groups = () if is_group else _groups_owning(mcp_server)
    target = _target(mcp_server, is_group, target_server_id, owning_groups)
    projection = _resolve_projection(proj_registry, mcp_server, tool, tenant_id, target_server_id)
    # Every scope the call goes through that pins the tool, each in its own mode
    # (#2460): the groups of a member named directly, or the member a group
    # selected, and last the id the call named.
    selected = (target_server_id,) if target_server_id and target_server_id != mcp_server else ()
    pins = [
        (scope, pin)
        for scope in (*owning_groups, *selected, mcp_server)
        if (pin := proj_registry.resolve_pin(scope, tool, tenant_id)) is not None
    ]
    return _Governance(
        tenant_id=tenant_id,
        target=target,
        # Access over every scope the target names, then withdrawal under the
        # id named, the member selected and the owning groups, then the policy
        # that asks a human: `decide()`, with the withdrawals read off the same
        # registry the pins are (#1784).
        decision=decide(target, tool, _access_caller(tenant_id), resolver=resolver, withdrawals=proj_registry),
        projection=projection,
        pins=tuple((scope, pin, proj_registry.pin_policy(scope, pin, tenant_id)) for scope, pin in pins),
        # The L7 policy of the server the call is ROUTED to, not of the id it
        # names. A group id is not a server id, so a call naming a group read
        # no policy at all: the member's `requireApproval` rule never reached
        # a human, and the member's own L7 check then refused the call on
        # invoke -- the operator configured "ask" and got "refuse" (#1499).
        # `_gate_resolve_target` has already selected the member, so reading
        # its policy here selects nothing and the decision stays
        # side-effect-free under `read_as_one_set`.
        l7_policy=_l7_policy_of(servers, target_server_id if is_group and target_server_id else mcp_server),
    )


@dataclass(frozen=True)
class _AfterHold:
    """What the re-check after an approval hold reads, against one configuration's overlays (#1431)."""

    #: ``(reason, error type)`` when the policy no longer allows the call, or could not be read.
    policy_refusal: tuple[str, str] | None
    projection: Any = None
    withdrawn: bool = False


def _governance_after_hold(
    resolver: Any,
    proj_registry: Any,
    call: CallSpec,
    tenant_id: str | None,
    *,
    group_id: str | None,
    target_server_id: str,
) -> _AfterHold:
    """Read the policy, the catalogue and the withdrawals after an approval hold. Run it through `read_as_one_set`.

    See `BatchExecutor._revalidate_after_hold` for the arguments.
    """
    # The groups that own a member named directly, as they are now: read with
    # the policies and withdrawals below, as the gate before the hold read
    # them (#1488). A call naming a group has none.
    owning_groups = () if group_id is not None else _groups_owning(call.mcp_server)
    # The same question the gates before the hold asked, through the same
    # `decide()` (#1784): the caller's tenant and the target group are carried,
    # not dropped. Asked without them this was a different question, and in
    # front_door a resolve with no member_id is the fail-closed missing-identity
    # branch, which refused EVERY approved call at dispatch (#1039).
    target = _target(call.mcp_server, group_id is not None, target_server_id, owning_groups)
    try:
        decision = decide(target, call.tool, _access_caller(tenant_id), resolver=resolver, withdrawals=proj_registry)
    except Exception as exc:  # noqa: BLE001 -- fail closed on an unreadable policy or overlay
        return _AfterHold((f"policy could not be re-resolved: {exc}", "ApprovalRevalidationError"))
    if decision.gate == GATE_TOOL_ACCESS:
        return _AfterHold(("tool is no longer allowed by policy", "ToolAccessDenied"))
    # The catalogue as it is now. The pin re-check reads it.
    projection = _resolve_projection(proj_registry, call.mcp_server, call.tool, tenant_id, target_server_id)
    return _AfterHold(None, projection, decision.withdrawn)


def current_tool_access_refusal(
    mcp_server: str, tool: str, tenant_id: str | None, *, target_server_id: str = ""
) -> tuple[str, str] | None:
    """What a new call of *tool* on *mcp_server* would be refused with now, by tool access or withdrawal.

    A relayed task's follow-ups ask this, so a task and a call of its tool get
    one answer (#1473). The questions are the access and withdrawal gates':
    the same scopes, resolver, projection lookup and tenant, in the same
    order, and the same refusal.

    Args:
        mcp_server: The id the call that created the task named: a group or a server.
        tool: The tool that call named.
        tenant_id: The caller's tenant.
        target_server_id: The server the call went to. For a group, the member it selected.

    Returns:
        ``(message, error_type)`` as the call's refusal carries them, or ``None``
        when a call would pass both gates.
    """
    resolver, registry = get_tool_access_resolver(), get_tool_projection_registry()

    def governance() -> _Governance:
        # A group id is not a server id, so this is the choice `_gate_resolve_target` makes.
        is_group = mcp_server in GROUPS
        return _decide_governance(
            resolver, registry, mcp_server, tool, tenant_id, is_group=is_group, target_server_id=target_server_id
        )

    # The gates' one decision, against one configuration's overlays and groups (#1431, #1488).
    decision = read_as_one_set(governance).decision
    if decision.allowed:
        return None
    if decision.withdrawn:
        return _withdrawn_message(tool), "ToolWithdrawnError"
    return _TOOL_ACCESS_DENIED, "ToolAccessDeniedError"


#: What a task update its answers' L7 rules refuse is told: a refused call's first line (#2388).
_L7_DENY_TEXT = "Refused by MCP Hangar (l7): deny"


def current_answer_refusal(target_server_id: str, tool: str, input_responses: Any) -> tuple[str, str] | None:
    """What a ``tasks/update``'s answers would be refused with now, by the validators or the L7 rules (#2388).

    The answers get what a ``tools/call`` retry's answers get (#2342), in the
    order a retry meets them: the configured validators that opt in to
    ``inputResponses``, over the call with no arguments, then the argument
    rules of the L7 policy on the server the task lives on. Enforce refuses;
    Audit records the would-be verdict and allows. Mutators do not run: the
    update is relayed as the caller sent it.

    Args:
        target_server_id: The server the task lives on. For a group, the member its call selected.
        tool: The tool the call that created the task named.
        input_responses: The update's answers.

    Returns:
        ``(message, error_type)``, or ``None`` when the answers may be relayed.
    """
    # Lazily: the package imports this module.
    from . import configured_executor

    correlation_id = uuid.uuid4().hex[:12]
    answers_pass = {"name": tool, "arguments": {}, "inputResponses": input_responses}
    reason = configured_executor().validator_refusal("inputResponses", answers_pass, correlation_id)
    if reason is not None:
        return reason, "ValidatorDenied"
    ctx = get_context()
    server = ctx.get_mcp_server(target_server_id)
    if server is None:
        return None  # nothing to read a policy from; the relay refuses an unknown server itself
    identity = get_identity_context()
    try:
        server.enforce_l7_on_task_answers(
            tool, input_responses, correlation_id, identity.to_dict() if identity is not None else None
        )
    except EgressPolicyDeniedError:
        return _L7_DENY_TEXT, "EgressPolicyDeniedError"
    finally:
        # Nothing else publishes this aggregate's events for an update.
        events = server.collect_events()
        if events:
            try:
                ctx.event_bus.publish_aggregate_events(MCP_SERVER, server.mcp_server_id, events)
            except Exception as e:  # noqa: BLE001 -- fault barrier: the verdict stands whether or not its record is written
                logger.warning("task_answer_events_not_published", error_type=type(e).__name__)
    return None


class _RefusedAtDispatch(ExpectedRefusal):
    """What the process that would run the call serves is refused, as *gate* refuses it (#2522, #2529)."""

    def __init__(self, gate: str, refusal: CallResult) -> None:
        super().__init__(refusal.error_type)
        self.gate = gate
        self.refusal = refusal


@dataclass
class _CallPipeline:
    """Mutable state threaded through the gates of a single batch call.

    A shared object rather than a widening parameter list: the later gates need
    what the earlier ones resolved -- the selected group member, the tool
    projection, the tenant's digest pin -- and passing eleven values down a
    chain of eleven methods is how the 454-line function this replaced came to
    be one function.
    """

    call: CallSpec
    ctx: Any
    call_start: float
    cancel_event: threading.Event
    global_timeout: float
    batch_start_time: float
    caller_tenant_id: str | None
    resolver: Any
    proj_registry: Any
    tracer: Any

    #: Set by _gate_cold_start when the upstream presented a key outside its key
    #: list: the key pin it presented, for the refusal's record (ADR-030 §6).
    observed_peer_spki: str | None = None
    #: Set by _gate_global_timeout, and again by _gate_approval after a grant:
    #: what is left of the call's budget, capped by its own timeout.
    effective_timeout: float = 0.0
    #: Set by _gate_approval when a human granted the call: the seconds it was
    #: held. The budget does not count them (#2271), see `_remaining_budget`.
    held_s: float = 0.0
    #: Set by _gate_resolve_target.
    mcp_server_obj: Any = None
    is_group: bool = False
    group_obj: Any = None
    target_server_id: str = ""
    #: The backend the route was recorded with, or None before one was chosen
    #: (and when none could be): what a refusal's audit record names as
    #: `hangar.route.backend` (#1594). `target_server_id` is preset to the
    #: logical target, so it cannot tell a group with no member from a server.
    route_backend: str | None = None
    #: Decided when a gate first asks: see `governance`.
    _governance: _Governance | None = None
    _projection: Any = _UNRESOLVED
    #: True when a pin exists but the catalogue was not there to check it
    #: against; the cold start populates it and the gate re-runs (#601).
    digest_pin_deferred: bool = False
    #: What the pins were last judged on, for the server to hold the call to (#2522).
    judged: JudgedTool | None = None
    #: True when the header verdict had no schema to judge; re-run after the cold start (#2253).
    header_exposure_deferred: bool = False
    #: True when the target was not READY to judge the tool's definition on; re-run after the cold start.
    definition_deferred: bool = False
    #: Set by _gate_tenant_budget: the token taken from the caller's tenant
    #: budget, given back if a later gate refuses the call (#1445).
    reservation: Reservation | None = None
    #: What the running gate says about its own decision, for its span event
    #: (#1285): ``(outcome, reason, revision)``. Reset before each gate. A gate
    #: that returns None without a note let the call through (`allow`); one
    #: that does not apply, or defers, says so here, because None alone cannot.
    gate_note: tuple[str, str | None, str | None] | None = None
    #: Set by _gate_approval when a human granted the call: the approval to move
    #: to cancelled if the batch is cancelled before the call is dispatched (#1730).
    granted_approval_id: str | None = None

    def note(self, outcome: str, reason: str | None = None, revision: str | None = None) -> None:
        """Say what the running gate decided, beyond the CallResult or None it returns."""
        self.gate_note = (outcome, reason, revision)

    @property
    def governance(self) -> _Governance:
        """What governs this call: one decision, against one configuration's overlays (#1431).

        Made when a gate first asks, after `_gate_resolve_target` chose the
        target, and kept. The access, withdrawal, pin and approval gates each
        act on their part of it, so a reload that lands between two gates
        cannot give them two different files. The groups that own a server
        named directly are read in it, with the overlays (#1488).
        """
        if self._governance is None:
            self._governance = read_as_one_set(
                partial(
                    _decide_governance,
                    self.resolver,
                    self.proj_registry,
                    self.call.mcp_server,
                    self.call.tool,
                    self.caller_tenant_id,
                    is_group=self.is_group,
                    target_server_id=self.target_server_id,
                    servers=getattr(self.ctx, "repository", None),
                )
            )
        return self._governance

    @property
    def owning_groups(self) -> tuple[str, ...]:
        """The groups a server named directly is a member of, as the governance decision read them.

        Empty for a call that names a group, and for a server that is in no group.
        """
        return self.governance.owning_groups

    @property
    def projection(self) -> Any:
        """The tool's projection, as the governance decision resolved it.

        Part of the decision rather than a field set by whichever gate happens
        to run first: both the withdrawal gate and the digest-pin gate need it,
        and making one of them responsible for populating it for the other is
        an ordering dependency that fails silently -- reorder the two and the
        pin check quietly defers instead of running.

        Two ids, because a group has two names (#1040). ``call.mcp_server`` is
        the GROUP id whenever a group is the target -- front_door collapses the
        member so selection stays with the group's strategy, and an egress caller
        names the group directly -- while the registry is keyed by the id that
        STARTED, which is always a member. Resolving only the group id returned
        ``None``, and ``None`` means "unknown tool, do not block": the withdrawal
        gate waved every group-routed call through and the pin gate returned
        before checking anything. The group id is asked first because a
        group-declared withdrawal is the narrower statement (it covers the group
        however a member is selected); the selected member answers otherwise, and
        is also where the discovered schema the pin is validated against lives.
        """
        if self._projection is _UNRESOLVED:
            self._projection = self.governance.projection
        return self._projection

    def reresolve_projection(self) -> Any:
        """Look the projection up again, after a cold start populated it.

        The deferred pin gate needs the answer to a question that had none when
        the decision was made. It asks `_resolve_projection`, the lookup the
        decision makes, rather than the registry itself, because a second copy
        of the two-name lookup is a copy that can be missing the fallback --
        which is what it was: the deferred gate asked the group id alone, found
        nothing for a member that had just started, and refused the first
        pinned call after every gateway boot as unverifiable (#1166).
        """
        self._projection = _resolve_projection(
            self.proj_registry, self.call.mcp_server, self.call.tool, self.caller_tenant_id, self.target_server_id
        )
        return self._projection

    def pins(self) -> tuple[tuple[str, Any, DigestPolicy], ...]:
        """Every pin this call must match: ``(id that declared it, pin, that id's enforcement mode)``.

        The pin of the id the call named comes last. When every pin lets the
        call through, the digest bound to the request is then that one, or the
        selected member's when the group a call names declares none.
        """
        return self.governance.pins

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.call_start) * 1000

    def refuse(self, error: str, error_type: str, *, retry_after_s: float | None = None) -> CallResult:
        """A refusal for this call, timed from its start.

        Every gate built this by hand, eight lines apiece, and the elapsed_ms
        argument is the one an edit forgets.
        """
        return CallResult(
            index=self.call.index,
            call_id=self.call.call_id,
            success=False,
            error=error,
            error_type=error_type,
            elapsed_ms=self.elapsed_ms(),
            retry_after_s=retry_after_s,
        )


def _retry_policy_for(call: Any) -> RetryPolicy | None:
    """The policy this call retries under, or ``None`` for a single attempt.

    The `retry:` section had a loader, a log line confirming what it loaded, and
    no consumer: the executor built `RetryPolicy(max_attempts=call.max_retries)`
    from the `hangar_batch` argument alone, so `backoff`, `initial_delay`,
    `max_delay`, `retry_on` and `jitter*` were always the class defaults and
    `per_mcp_server` applied to nothing (#1162).

    Two rules decide the result:

    * **Config is the ceiling.** An explicit `max_attempts` from the caller can
      lower the attempt count and never raise it. An explicit 1 is exactly one
      attempt, whatever is configured: a caller whose tool is not idempotent has
      to be able to say so (#1678). Left unsaid (`None`), the configured count
      applies. The operator configures how
      hard this gateway is willing to lean on an upstream; a caller asking for
      more attempts than that is asking to be someone else's load problem.
    * **No config means no change.** `RetryPolicy()` is three attempts, so
      treating "nothing configured" as a default policy would turn every batch
      call in every deployment into three -- which is why the store answers
      `None` rather than a policy nobody asked for.
    """
    configured = configured_retry_policy(call.mcp_server)
    caller_attempts: int | None = getattr(call, "max_retries", None)

    if configured is None:
        if caller_attempts is None or caller_attempts <= 1:
            return None
        return RetryPolicy(max_attempts=caller_attempts)

    attempts = configured.max_attempts if caller_attempts is None else min(configured.max_attempts, caller_attempts)
    if attempts <= 1:
        return None
    return replace(configured, max_attempts=attempts)


def _log_call_failure(call: Any, error: Any, error_type: str, elapsed_ms: float, l7: L7Decision | None = None) -> None:
    """Log a failed call, loudly when the failure was a deliberate refusal.

    A policy refusal and an upstream blowing up are not the same class of event
    and were logged the same way: `logger.debug`, which a default deployment
    does not emit, carrying `str(e)` -- the generic caller-facing message, with
    the reason the policy computed left behind in `.details` where only the REST
    middleware ever looked (#1128).

    The refusal is an enforcement decision this gateway made on purpose, so it
    is a warning and it says why. Everything else keeps the debug level: an
    upstream failure is already reported to the caller in the CallResult, and
    raising it here would make a batch of failing calls a log flood.

    An L7 refusal logs the verdict's bounded fields from *l7*, the reading the
    call's span got, and not `reason`: that was the policy's reasons joined into
    free text (#1295, #1276 R7). One refused because its arguments could not be
    inspected is `batch_call_failed`, as its span's outcome is `error`, still at
    warning: the call was refused.
    """
    details = getattr(error, "details", None)
    if error_type in _L7_REFUSALS:
        fields = l7.log_fields() if l7 is not None else {"l7_verdict": None}
    else:
        fields = {"reason": details.get("reason") if isinstance(details, dict) else None}
    evaluator_failed = l7 is not None and l7.evaluator_failed
    refused = error_type in _REFUSED_AT_DISPATCH and not evaluator_failed
    log = logger.warning if refused or evaluator_failed else logger.debug
    log(
        "batch_call_refused" if refused else "batch_call_failed",
        call_id=call.call_id,
        mcp_server=call.mcp_server,
        tool=call.tool,
        error=str(error),
        error_type=error_type,
        policy_id=getattr(error, "policy_id", None),
        elapsed_ms=round(elapsed_ms, 2),
        **fields,
    )


def _refuse_at_dispatch(
    ctx: Any,
    call: CallSpec,
    error: BaseException | None,
    message: str,
    elapsed_ms: float,
    l7: L7Decision | None,
    route_backend: str,
) -> tuple[str, dict[str, Any] | None]:
    """The text and `_meta` of a call that ended at dispatch, publishing `ToolCallRefused` if it was refused.

    The calls refused are the ones `_log_call_failure` logs as `batch_call_refused`.
    One refused because its arguments could not be inspected is not: its
    evaluator broke (ADR-029 s5), as a gate that errs is no refusal either. The
    record names the dispatched server as the route's backend (#1594). A key
    mismatch shares its `ToolInvocationFailed`'s correlation id, which is how
    `why` shows the two as one refusal.
    """
    error_type = type(error).__name__
    named = DISPATCH_REFUSALS.get(error_type)
    if named is None or (l7 is not None and l7.evaluator_failed):
        return message, None
    gate, reason = named
    by_l7 = error_type in _L7_REFUSALS
    details = getattr(error, "details", None)
    event_id = publish_call_refused(
        ctx.event_bus,
        call,
        elapsed_ms,
        get_identity_context(),
        gate=None if by_l7 else gate,
        reason=None if by_l7 else reason,
        l7=l7 if by_l7 else None,
        route_backend=route_backend,
        observed_peer_spki=getattr(error, "observed_peer_spki", None),
        correlation_id=details.get("correlation_id") if isinstance(details, dict) else None,
    )
    shape = shape_refusal(
        gate, reason, server=call.mcp_server, event_id=event_id, retry_after_s=getattr(error, "retry_after", None)
    )
    return f"{shape.text}\n{message}", shape.meta


class BatchExecutor:
    """Executes batch invocations with parallel processing.

    Uses a two-level concurrency model:
    1. ThreadPoolExecutor(max_workers=N) provides per-batch thread management.
       N is the effective batch concurrency: min(user_param, global_limit).
       A batch of one call borrows a kept thread instead (`_LoneCallThreads`).
    2. ConcurrencyManager provides cross-batch, system-wide concurrency control
       via global and per-mcp_server semaphores.

    All calls in a batch are submitted to the thread pool at once. Each worker
    thread acquires global + mcp_server semaphores before executing, providing
    backpressure without sequential chunking. Fast calls release their slots
    immediately, allowing queued calls to proceed without waiting for the
    entire batch wave to complete.
    """

    def __init__(
        self,
        concurrency_manager: ConcurrencyManager | None = None,
        validator_pipeline: ValidatorPipeline | None = None,
        mutator_pipeline: MutatorPipeline | None = None,
    ):
        # The observer names the caller that performs a cold start and links
        # every caller that waits for it to that start (#1279).
        self._single_flight = SingleFlight(cache_results=False, observer=StartupSpanAdapter())
        self._active_batches = 0
        self._active_lock = threading.Lock()
        self._concurrency_manager = concurrency_manager
        # Interceptor validator pipeline. Defaults to a fresh EMPTY pipeline
        # (no validators registered), so it always allows -- preserving current
        # behavior. Fail-closed only takes effect once validators are registered.
        self._validator_pipeline = validator_pipeline if validator_pipeline is not None else ValidatorPipeline()
        # Interceptor mutator pipeline. Defaults to a fresh EMPTY pipeline (no
        # mutators registered), so payloads pass through unchanged -- preserving
        # current behavior. Transforms only take effect once mutators are registered.
        self._mutator_pipeline = mutator_pipeline if mutator_pipeline is not None else MutatorPipeline()

    @property
    def concurrency_manager(self) -> ConcurrencyManager:
        """Get the concurrency manager (lazy-loaded from singleton if not injected)."""
        if self._concurrency_manager is None:
            self._concurrency_manager = get_concurrency_manager()
        return self._concurrency_manager

    def _apply_batch_truncation(
        self, batch_id: str, results: list[CallResult], whole: frozenset[int] = frozenset()
    ) -> list[CallResult]:
        """Apply batch-level truncation if enabled and needed.

        Args:
            batch_id: The batch identifier.
            results: List of call results to potentially truncate.
            whole: Indexes of the calls whose caller takes the whole result
                (``CallSpec.whole_result``, #1453). They are left out of the
                batch budget: never cut, and no continuation is stored for them.

        Returns:
            List of results, potentially with some truncated.
        """
        from ...bootstrap.truncation import get_truncation_manager

        truncation_manager = get_truncation_manager()
        if truncation_manager is None:
            return results

        # Each continuation is cached for the caller this batch runs for, and
        # answers no one else. This runs on the calling
        # thread, under the identity hangar_call bound for the batch, and the
        # continuation tools read the caller the same way.
        owner = ContinuationOwner.of(get_identity_context())
        budgeted = [r for r in results if r.index not in whole]
        if not budgeted:  # every call takes its result whole: nothing to budget
            return results
        # Its own span: truncation can write the cut results to the continuation
        # cache. Counts and a flag only, never a result or a continuation id (#1298).
        with get_tracer(__name__).start_as_current_span("batch.truncate") as span:
            cut = truncation_manager.process_batch(batch_id, budgeted, owner=owner)
            was_truncated = {r.index for r in budgeted if r.truncated}
            newly_cut = [r for r in cut if r.truncated and r.index not in was_truncated]
            span.set_attribute(Shaping.TRUNCATED_COUNT, len(newly_cut))
            span.set_attribute(Shaping.CONTINUATION, any(r.continuation_id for r in newly_cut))
        by_index = {r.index: r for r in cut}
        return [by_index.get(r.index, r) for r in results]

    def _l7_approval_rule(self, call: CallSpec, ctx: Any, *, policy: Any = _UNRESOLVED) -> str | None:
        """The L7 (MCPEgressPolicy) requireApproval verdict for this call.

        Returns the human-readable reason when the target server's enforced L7
        policy routes this tool to approval (#921), else None. Audit mode
        observes and never blocks, so it never asks a human; deny needs no
        gate -- the aggregate refuses it on invoke.

        Args:
            policy: The L7 policy the call's governance decision read, with its
                overlays and groups (#1488). Without it, the policy of the
                server the call names is read now.
        """
        if policy is _UNRESOLVED:
            policy = _l7_policy_of(getattr(ctx, "repository", None), call.mcp_server)
        if policy is None:
            return None

        from mcp_hangar.context import get_routing_headers
        from mcp_hangar.domain.policies.egress_l7 import PolicyMode, ToolAction, evaluate

        if policy.mode is not PolicyMode.ENFORCE:
            return None
        # Same inputs as the aggregate's own evaluation (#1058): a header
        # selector that routes a call to approval there must route it here, or
        # the gate is skipped and the aggregate refuses instead of asking.
        decision = evaluate(
            call.tool, call.arguments or {}, policy, get_routing_headers(), input_responses=call.input_responses
        )
        if decision.action is ToolAction.REQUIRE_APPROVAL:
            return "; ".join(decision.reasons) or "matched a requireApproval rule"
        return None

    def _check_approval_gate(
        self,
        call: CallSpec,
        resolver: Any,
        ctx: Any,
        *,
        tenant_id: str | None = None,
        governance: _Governance | None = None,
        abandoned: threading.Event | None = None,
        caller_gone: threading.Event | None = None,
    ) -> CallResult | None:
        """Check if the tool requires approval and block until resolved.

        Returns None if no approval is needed (continue execution).
        Returns a CallResult if the tool was denied or timed out.

        Args:
            tenant_id: The caller's tenant. Its own approval list applies. In
                front_door, a resolve without it is the fail-closed
                missing-identity branch, which answers deny-all and so never
                asks for approval (#1039).
            governance: The call's governance decision. Its approval policy
                is the one this gate applies, read with the rest of the call's
                governance as one set (#1431). Without it, the named server
                alone is decided here, through the same `decide()`.
            abandoned: The batch's cancel event. An approval that arrives
                after it is set is refused and recorded ``cancelled`` (#1702).
            caller_gone: The caller's own signal that it gave up
                (``CallSpec.caller_gone``, #2279). It abandons the hold too, but
                an approval that reached the record before it still runs.
        """
        # Cleared per call: worker threads are reused across calls, so a stale
        # id from the previous call in this thread must never be revalidated
        # against the current one.
        _approval_loop_local.approval_id = None

        # The approval lists of every scope the access gate asked, each with
        # the caller's tenant: the policy `decide()` found. Before this, only
        # the named server's list was read. A group's list and a tenant's list
        # never held a call, and in front_door no list did.
        policy: Any
        if governance is not None:
            policy = governance.approval_policy
        else:
            policy = decide(
                Target.server(call.mcp_server),
                call.tool,
                _access_caller(tenant_id),
                resolver=resolver,
                withdrawals=get_tool_projection_registry(),
            ).approval_policy

        needs_mrtr_approval = policy is not None

        # The L7 egress policy is the second, independent source of "ask a
        # human" (#921): before this, its requireApproval verdict failed
        # closed in the aggregate and was indistinguishable from deny.
        l7_rule = (
            self._l7_approval_rule(call, ctx)
            if governance is None
            else self._l7_approval_rule(call, ctx, policy=governance.l7_policy)
        )

        if not needs_mrtr_approval and l7_rule is None:
            return None

        # Tool requires approval -- delegate to ApprovalGateService
        gate_service = getattr(ctx, "approval_gate", None)
        if gate_service is None:
            if l7_rule is not None:
                # An L7 requireApproval with nobody to ask stays fail-closed:
                # the aggregate raises EgressPolicyApprovalRequiredError on
                # invoke, exactly as before this wiring. Do NOT return a pass.
                logger.info("approval_gate_not_configured_l7_fails_closed", tool=call.tool, rule=l7_rule)
                return None
            logger.debug("approval_gate_not_configured", tool=call.tool)
            return None

        if not needs_mrtr_approval:
            # L7-only: hand the gate a policy that says exactly what the
            # egress policy said -- this one tool needs a human. Timeout and
            # channel fall back to the deployment defaults the gate already
            # applies for an empty channel.
            from mcp_hangar.domain.value_objects.tool_access_policy import ToolAccessPolicy

            policy = ToolAccessPolicy(approval_list=(call.tool,))
            logger.info("egress_policy_approval_routing", tool=call.tool, rule=l7_rule)

        logger.info(
            "approval_gate_blocking",
            mcp_server=call.mcp_server,
            tool=call.tool,
            call_id=call.call_id,
        )

        try:
            # ApprovalGateService.check() is async; we run it on an event loop
            # of its own, closed when the wait ends. We cannot use the main
            # FastMCP loop because hangar_call() blocks it. See
            # _run_approval_coroutine() for the cross-loop signaling rationale.
            # Bind the caller's tenant and identity onto the approval so the
            # resolve/list surfaces can be scoped to them. Without this, an
            # approver in one tenant can see and resolve another tenant's
            # approvals, because authorization is by permission alone.
            _ident = get_identity_context()
            _caller = _ident.caller if _ident is not None else None
            _tenant_id = _caller.tenant_id if _caller is not None else None
            _requested_by = (_caller.user_id or _caller.agent_id) if _caller is not None else None

            # The hold runs on the clock of a caller that waits from outside,
            # so that caller leaves it out of its own wait (#2271).
            with held_for_approval():
                result = _run_approval_coroutine(
                    gate_service.check(
                        mcp_server_id=call.mcp_server,
                        tool_name=call.tool,
                        arguments=call.arguments,
                        policy=policy,
                        correlation_id=call.call_id,
                        tenant_id=_tenant_id,
                        requested_by=_requested_by,
                        abandoned=abandoned,
                        # Passed only when there is one, so a gate service
                        # that predates it is called as before.
                        **({"caller_gone": caller_gone} if caller_gone is not None else {}),
                        **(
                            {"client_request_id": client_request.request_id, "batch_id": client_request.batch_id}
                            if (client_request := getattr(call, "client_request", None)) is not None
                            else {}
                        ),
                    )
                )
        except (RuntimeError, OSError, ValueError, TimeoutError) as exc:
            # The exception's text can carry anything its source put in it (a
            # store's connection string, a policy engine's echo of the
            # arguments), so WARNING gets its bounded type and DEBUG the text
            # (#1276 R7, #1590). The caller is still told, in the CallResult.
            logger.warning(
                "approval_gate_error",
                tool=call.tool,
                call_id=call.call_id,
                error_type=bounded_error_type(type(exc).__name__),
            )
            logger.debug("approval_gate_error_detail", tool=call.tool, call_id=call.call_id, error=str(exc))
            return CallResult(
                index=call.index,
                call_id=call.call_id,
                success=False,
                error=f"Approval gate error: {exc}",
                error_type="ApprovalGateError",
                elapsed_ms=0,
            )

        if result.approved and result.approval_id is None:
            # not_required -- no approval was needed after detailed check
            _approval_loop_local.approval_id = None
            return None

        if not result.approved:
            return CallResult(
                index=call.index,
                call_id=call.call_id,
                success=False,
                error=result.reason or "Tool execution denied by approval gate",
                error_type=result.error_code or "ApprovalDenied",
                elapsed_ms=0,
            )

        # Approved -- continue execution. The caller revalidates before dispatch;
        # see _revalidate_approval.
        _approval_loop_local.approval_id = result.approval_id
        return None

    def _revalidate_after_hold(
        self,
        call: CallSpec,
        resolver: Any,
        ctx: Any,
        approval_id: str,
        pin: Any,
        proj_registry: Any,
        caller_tenant_id: Any,
        enforce_digest_pin: Any,
        *,
        group_id: str | None = None,
        target_server_id: str = "",
    ) -> CallResult | None:
        """Re-check, after an approval hold, everything decided before it.

        Returns a refusal ``CallResult`` when the approved call may no longer
        run, or ``None`` to proceed.

        Args:
            group_id: The group the call targets, if any -- the same value
                ``_gate_tool_access`` passes. Without it (#1039) this asked the
                resolver a different question than the pre-hold gate did: a
                group's policy was never merged, so a deny added to a group
                during the hold did not refuse the approved call.
            target_server_id: The member a group selected, for the projection
                and pin re-resolve (#1040).

        A member named directly is re-checked against the groups that own it
        now, read with the policy and withdrawals (#1488), as
        ``_gate_tool_access`` asked the groups that owned it then. A deny added
        to one of them during the hold refuses the approved call.
        """

        def _refuse(reason: str, code: str, *, error_type: str | None = None) -> CallResult:
            logger.warning(
                "approval_revalidation_failed",
                approval_id=approval_id,
                mcp_server=call.mcp_server,
                tool=call.tool,
                # A revalidation that raised logs its bounded type here and its
                # text at DEBUG below (#1590); every other reason is fixed text.
                reason="revalidation error" if error_type is not None else reason,
                error_type=error_type,
            )
            if error_type is not None:
                logger.debug("approval_revalidation_failed_detail", approval_id=approval_id, reason=reason)
            return CallResult(
                index=call.index,
                call_id=call.call_id,
                success=False,
                error=f"Approval no longer valid at dispatch: {reason}",
                error_type=code,
                elapsed_ms=0,
            )

        # The record itself: still approved, still inside its window, and still
        # describing these arguments.
        gate_service = getattr(ctx, "approval_gate", None)
        if gate_service is not None and hasattr(gate_service, "revalidate"):
            try:
                reason = _run_approval_coroutine(gate_service.revalidate(approval_id, call.arguments or {}))
            except (RuntimeError, OSError, ValueError, TimeoutError) as exc:
                # Fail closed: an approval we cannot re-verify is not an
                # approval we can act on.
                return _refuse(
                    f"revalidation error: {exc}",
                    "ApprovalRevalidationError",
                    error_type=bounded_error_type(type(exc).__name__),
                )
            if reason is not None:
                return _refuse(reason, "ApprovalNoLongerValid")

        # The effective policy, the catalogue and the withdrawals as they are
        # now, read against one configuration's overlays, never a mix of two
        # (#1431). Acted on in the order the gates before the hold act on them.
        now = read_as_one_set(
            partial(
                _governance_after_hold,
                resolver,
                proj_registry,
                call,
                caller_tenant_id,
                group_id=group_id,
                target_server_id=target_server_id,
            )
        )

        # Effective policy, re-resolved. A tool moved to deny during the hold
        # must not execute on the pre-change decision.
        if now.policy_refusal is not None:
            return _refuse(*now.policy_refusal)

        # Withdrawal, re-checked with the scopes `_gate_withdrawal` uses and
        # refused with the outcome it gives. A tool withdrawn while the call
        # waited for a human used to run once approved, although this re-check
        # was documented to cover it.
        if now.withdrawn:
            logger.warning(
                "approval_revalidation_failed",
                approval_id=approval_id,
                mcp_server=call.mcp_server,
                tool=call.tool,
                reason="tool withdrawn during the hold",
            )
            return self._withdrawn_refusal(call, ctx, caller_tenant_id, 0.0)

        # The pinned tool digest, re-verified against the catalogue as it is
        # now. The pre-gate check spoke for a schema that may since have moved.
        # The pins, and the mode each is enforced in, are the ones the call
        # was approved under: one decision, made before the hold.
        if pin is not None and now.projection is not None:
            rejection: CallResult | None = enforce_digest_pin(now.projection, pin)
            if rejection is not None:
                return rejection

        return None

    def _check_validators(self, call: CallSpec) -> CallResult | None:
        """Run the interceptor ValidatorPipeline against this tool call.

        Fail-closed but behavior-preserving: with the default empty pipeline no
        validators run, so this always returns None (proceed). Once validators
        are registered, an enforced denial short-circuits the call BEFORE the
        approval gate and invoke.

        Returns None if the call is allowed (continue execution). Returns a
        CallResult if a validator denied the call.
        """
        payload = {"name": call.tool, "arguments": call.arguments or {}}
        passes: list[tuple[Part, dict[str, Any]]] = [("arguments", payload)]
        # A retry's answers get a pass of their own, for the validators that
        # opted in, over the request as sent upstream (#2342).
        if call.input_responses is not None:
            passes.append(("inputResponses", {**payload, "inputResponses": call.input_responses}))
        for part, body in passes:
            reason = self.validator_refusal(part, body, call.call_id)
            if reason is not None:
                return CallResult(
                    index=call.index,
                    call_id=call.call_id,
                    success=False,
                    error=reason,
                    error_type="ValidatorDenied",
                    elapsed_ms=0,
                )
        return None

    def validator_refusal(self, part: Part, payload: dict[str, Any], correlation_id: str) -> str | None:
        """Why the validators refuse one pass over a ``tools/call`` payload, or None when they allow it.

        A pass over ``inputResponses`` runs only the validators that opted in
        (#2342); a task update's answers take the same pass (#2388).
        """
        ctx = ValidationContext(
            method="tools/call", direction="request", payload=payload, correlation_id=correlation_id, part=part
        )
        result = self._validator_pipeline.execute(ctx)
        return None if result.allowed else (result.reason or "Denied by validator")

    def _mutate(
        self,
        method: str,
        direction: Literal["request", "response"],
        payload: dict[str, Any],
        correlation_id: str,
        part: Part = "arguments",
    ) -> dict[str, Any]:
        """Run the interceptor MutatorPipeline over a tool-call payload.

        Behavior-preserving: with the default empty pipeline no mutators run, so
        the payload is returned unchanged. Once mutators are registered, the
        applicable ones transform the payload in priority order and the
        (possibly changed) payload is returned.
        """
        ctx = MutationContext(
            method=method,
            direction=direction,
            payload=payload,
            correlation_id=correlation_id,
            part=part,
        )
        started = time.perf_counter()
        result = self._mutator_pipeline.execute(ctx)
        # Only a pipeline with a mutator for this method is observed: otherwise
        # none ran, and an event on every call saying so would be noise (#1298).
        if self._mutator_pipeline.has_mutators_for(method, part):
            record_mutation(direction, result.changed, round((time.perf_counter() - started) * 1000, 3))
        return result.payload

    def _mutated_upstream_input(self, call: CallSpec) -> dict[str, Any] | None:
        """What a retry sends upstream besides its arguments, its answers through the opted-in mutators (#2342)."""
        answers = call.input_responses
        if call.upstream_input is None or not isinstance(answers, dict):
            return call.upstream_input
        mutated = self._mutate("tools/call", "request", answers, call.call_id, part="inputResponses")
        return {**call.upstream_input, "inputResponses": mutated}

    def execute(  # noqa: C901 -- baseline CC=17; split before extending
        self,
        batch_id: str,
        calls: list[CallSpec],
        max_concurrency: int,
        global_timeout: float,
        fail_fast: bool,
        request_ctx: Any | None = None,
    ) -> BatchResult:
        """Execute batch of calls in parallel.

        All calls are submitted to the thread pool immediately. Concurrency is
        controlled by two mechanisms:
        - ThreadPoolExecutor max_workers: caps threads for this batch
        - ConcurrencyManager semaphores: caps in-flight calls globally and per-mcp_server

        The effective per-batch thread count is min(max_concurrency, global_limit)
        when the global limit is set, ensuring we don't create more threads than
        the system-wide limit allows.

        Args:
            batch_id: Unique batch identifier.
            calls: List of call specifications.
            max_concurrency: Maximum parallel workers for this batch.
            global_timeout: Global timeout for entire batch.
            fail_fast: Abort on first error if True.
            request_ctx: The real FastMCP request ``Context`` (when invoked over an
                MCP transport), used solely to read the inbound ``params._meta``
                for trace context and protocol negotiation. ``None`` on the
                stdio / no-request path, in which case both default (empty trace /
                supported protocol version) exactly as before. Distinct from the
                ApplicationContext returned by ``get_context()``, which has no
                ``request_context`` and is still used for the event/command buses.

        Returns:
            BatchResult with all call results.
        """
        ctx = get_context()

        start_time = time.perf_counter()
        cancel_event = threading.Event()
        results: list[CallResult | None] = [None] * len(calls)
        succeeded = 0
        failed = 0
        cancelled = 0

        # Determine effective thread pool size:
        # - Capped by the per-batch max_concurrency (user/default)
        # - Also capped by global concurrency limit (no point creating more
        #   threads than the global semaphore will allow through)
        cm = self.concurrency_manager
        global_limit = cm.global_limit
        if global_limit > 0:
            effective_workers = min(max_concurrency, global_limit)
        else:
            effective_workers = max_concurrency

        tracer = get_tracer(__name__)

        abandon_signal: Future[None] | None = None
        abandoned = False

        # Track active batches for metrics
        with self._active_lock:
            self._active_batches += 1
            BATCH_CONCURRENCY_GAUGE.set(self._active_batches)

        # Stateless negotiation (SEP-2575): the client conveys its protocolVersion
        # and capabilities per request in params._meta (no initialize handshake).
        # Read them once at ingress and publish to a request-scoped contextvar that
        # batch worker threads inherit via copy_context(). Additive: no gating here.
        # Over streamable-HTTP the inbound _meta lives on the FastMCP request_ctx
        # (the ApplicationContext has no request_context), so read from request_ctx;
        # when it is None (stdio / no request) the helper yields None and negotiation
        # falls back to the default supported version -- unchanged behavior.
        negotiation_token = set_current_protocol_negotiation(read_protocol_negotiation(_inbound_meta_dict(request_ctx)))

        # The same request's SEP-2243 routing headers, for an L7 policy that
        # selects on Mcp-Param-* (#1058). Bound here rather than only on the
        # front door so a selector is never silently inert on this surface --
        # a policy that reports enforcing while a rule cannot fire is the
        # failure this module already refuses for secret-pattern groups.
        # Only headers the front door recorded as checked are bound; nothing
        # records any for `hangar_call`, which declares no x-mcp-header (#1597).
        routing_token = bind_routing_headers(request_ctx)

        # Both bindings are this call's, so both tokens are reset in the finally
        # below, the way the identity binding is (see hangar_call). A caller that
        # reaches execute() on a context it keeps -- rather than through the
        # asyncio.to_thread copy both surfaces used to take -- would otherwise
        # hand the next call the headers this one routed on (#1503).
        try:
            # Completes if an HTTP stop runs out of its bound while this batch
            # is in flight: the batch then returns without waiting for its
            # calls (#2097).
            abandon_signal = track_batch(cancel_event)
            if abandon_signal is None:
                raise batch_abandoned_error(batch_id)
            with tracer.start_as_current_span("batch.execute") as batch_span:
                batch_span.set_attribute("batch.id", batch_id)
                batch_span.set_attribute("batch.call_count", len(calls))
                batch_span.set_attribute("batch.max_concurrency", max_concurrency)
                batch_span.set_attribute("batch.timeout", global_timeout)
                batch_span.set_attribute("batch.fail_fast", fail_fast)
                batch_span.set_attribute("batch.effective_workers", effective_workers)

                # Emit batch requested event
                mcp_servers = list(set(c.mcp_server for c in calls))
                ctx.event_bus.publish(
                    BatchInvocationRequested(
                        batch_id=batch_id,
                        call_count=len(calls),
                        mcp_servers=mcp_servers,
                        max_concurrency=max_concurrency,
                        timeout=global_timeout,
                        fail_fast=fail_fast,
                    )
                )

                logger.debug(
                    "batch_dispatch_start",
                    batch_id=batch_id,
                    call_count=len(calls),
                    effective_workers=effective_workers,
                    global_limit=global_limit if global_limit > 0 else "unlimited",
                    mcp_server_count=len(mcp_servers),
                )

                # Execute calls in thread pool — all submitted at once, semaphores
                # provide backpressure (not sequential chunking).
                # copy_context() snapshots the calling thread's contextvars
                # (identity_context_var, OTel trace context, structlog ctx, …)
                # so each worker inherits the per-request context rather than
                # getting the default empty context that ThreadPoolExecutor
                # would otherwise provide.
                # IMPORTANT: each call gets its own copy — a Context object
                # cannot be entered by more than one thread simultaneously.
                # Not a `with`: leaving one waits for every call, and an
                # abandoned batch must not wait for the upstream (#2097).
                # A lone call, which is every front-door `tools/call`, borrows
                # a kept thread instead of starting a pool of its own (#2347).
                executor: ThreadPoolExecutor | None = None
                futures: dict[Future[CallResult], int] = {}

                def submit_to(submit: Callable[..., Future[CallResult] | None], call: CallSpec) -> Any:
                    return submit(
                        contextvars.copy_context().run,
                        self._execute_call,
                        call,
                        cancel_event,
                        global_timeout,
                        start_time,
                        request_ctx,
                    )

                try:
                    lone = submit_to(_lone_call_threads.submit, calls[0]) if len(calls) == 1 else None
                    if lone is not None:
                        futures = {lone: calls[0].index}
                    else:
                        executor = ThreadPoolExecutor(max_workers=effective_workers)
                        futures = {submit_to(executor.submit, call): call.index for call in calls}

                    # The abandonment signal is waited on with the calls, so
                    # the loop ends once every call is in -- at once for none.
                    left = len(futures)
                    waited: list[Future[Any]] = [*futures, abandon_signal] if futures else []
                    try:
                        for future in as_completed(waited, timeout=global_timeout):
                            if future is abandon_signal:
                                abandoned = True
                                logger.warning("batch_abandoned_on_shutdown", batch_id=batch_id)
                                break
                            left -= 1
                            index = futures[future]
                            try:
                                result = future.result()
                                results[index] = result

                                # Emit per-call event
                                ctx.event_bus.publish(
                                    BatchCallCompleted(
                                        batch_id=batch_id,
                                        call_id=result.call_id,
                                        call_index=result.index,
                                        mcp_server_id=calls[index].mcp_server,
                                        tool_name=calls[index].tool,
                                        success=result.success,
                                        elapsed_ms=result.elapsed_ms,
                                        error_type=result.error_type,
                                    )
                                )

                                if result.success:
                                    succeeded += 1
                                else:
                                    failed += 1
                                    if fail_fast:
                                        logger.debug(
                                            "batch_fail_fast_triggered",
                                            batch_id=batch_id,
                                            failed_index=index,
                                        )
                                        cancel_event.set()
                                        BATCH_CANCELLATIONS_TOTAL.inc(reason="fail_fast")
                                        break

                            except Exception as e:  # noqa: BLE001 -- fault-barrier: future exception handling for batch result collection
                                # Future raised exception
                                call = calls[index]
                                results[index] = CallResult(
                                    index=index,
                                    call_id=call.call_id,
                                    success=False,
                                    error=str(e),
                                    error_type=type(e).__name__,
                                    elapsed_ms=(time.perf_counter() - start_time) * 1000,
                                )
                                failed += 1

                                if fail_fast:
                                    cancel_event.set()
                                    BATCH_CANCELLATIONS_TOTAL.inc(reason="fail_fast")
                                    break

                            if not left:
                                break

                    except TimeoutError:
                        # Global timeout exceeded. It does not cancel the batch:
                        # each call keeps its own clock, which stops while the
                        # call is held for approval (#2271). A call not yet past
                        # the budget gate reads `batch_timeout`; a call held for
                        # approval reads its approval outcome, and one approved
                        # inside its window runs with the budget it had when the
                        # hold began. Leaving the pool below waits for it. Only
                        # fail_fast and a stop's abandonment set `cancel_event`;
                        # only they abandon a hold, which records the approval
                        # `cancelled` at once and refuses it (#1702, #2272).
                        logger.warning(
                            "batch_global_timeout",
                            batch_id=batch_id,
                            timeout=global_timeout,
                        )
                        BATCH_CANCELLATIONS_TOTAL.inc(reason="timeout")
                finally:
                    # Every call is waited for, as leaving the `with` did, unless
                    # the batch is abandoned meanwhile. A call still running then
                    # keeps its thread until the upstream answers or its server is
                    # stopped.
                    abandoned = abandoned or wait_unless_abandoned(futures, abandon_signal)
                    if executor is not None:
                        executor.shutdown(wait=not abandoned, cancel_futures=abandoned)
                    elif abandoned:
                        # What `cancel_futures` does for a pool of the batch's
                        # own: a call that has not started never starts.
                        for future in futures:
                            future.cancel()

                # After the ThreadPoolExecutor context manager exits (shutdown(wait=True)),
                # some futures may have completed after as_completed timed out (e.g.
                # approval-gated calls that were waiting for human decision).  Collect
                # those results before marking anything as cancelled.
                for future, index in futures.items():
                    if results[index] is not None:
                        continue  # already collected
                    if future.done():
                        try:
                            result = future.result(timeout=0)
                            results[index] = result
                            if result.success:
                                succeeded += 1
                            else:
                                failed += 1
                        except Exception as e:  # noqa: BLE001
                            results[index] = CallResult(
                                index=index,
                                call_id=calls[index].call_id,
                                success=False,
                                error=str(e),
                                error_type=type(e).__name__,
                                elapsed_ms=(time.perf_counter() - start_time) * 1000,
                            )
                            failed += 1

                # Fill in cancelled/timed out calls
                for i, r in enumerate(results):
                    if r is None:
                        call = calls[i]
                        results[i] = CallResult(
                            index=i,
                            call_id=call.call_id,
                            success=False,
                            error="Cancelled" if cancel_event.is_set() else "Timeout",
                            error_type="CancellationError" if cancel_event.is_set() else "TimeoutError",
                            elapsed_ms=(time.perf_counter() - start_time) * 1000,
                        )
                        cancelled += 1

                elapsed_ms = (time.perf_counter() - start_time) * 1000
                success = failed == 0 and cancelled == 0

                # Determine result status for metrics
                if success:
                    result_status = "success"
                elif succeeded > 0:
                    result_status = "partial"
                else:
                    result_status = "failure"

                # Record metrics
                BATCH_CALLS_TOTAL.inc(result=result_status)
                BATCH_SIZE_HISTOGRAM.observe(len(calls))
                BATCH_DURATION_SECONDS.observe(elapsed_ms / 1000)

                # Emit completion event
                ctx.event_bus.publish(
                    BatchInvocationCompleted(
                        batch_id=batch_id,
                        total=len(calls),
                        succeeded=succeeded,
                        failed=failed,
                        elapsed_ms=elapsed_ms,
                        cancelled=cancelled,
                    )
                )

                # DEBUG: a front-door call is a batch of one, recorded by its call line (#2395).
                logger.debug(
                    "batch_completed",
                    batch_id=batch_id,
                    total=len(calls),
                    succeeded=succeeded,
                    failed=failed,
                    cancelled=cancelled,
                    elapsed_ms=round(elapsed_ms, 2),
                )

                # Record batch outcome on span
                batch_span.set_attribute("batch.succeeded", succeeded)
                batch_span.set_attribute("batch.failed", failed)
                batch_span.set_attribute("batch.cancelled", cancelled)
                batch_span.set_attribute("batch.result", result_status)
                batch_span.set_attribute("batch.elapsed_ms", round(elapsed_ms, 2))

                # Apply batch-level truncation if enabled
                if abandoned:
                    raise batch_abandoned_error(batch_id)

                final_results = [r for r in results if r is not None]
                final_results = self._apply_batch_truncation(
                    batch_id, final_results, frozenset(c.index for c in calls if c.whole_result)
                )

                return BatchResult(
                    batch_id=batch_id,
                    success=success,
                    total=len(calls),
                    succeeded=succeeded,
                    failed=failed,
                    elapsed_ms=elapsed_ms,
                    results=final_results,
                    cancelled=cancelled,
                )

        finally:
            if abandon_signal is not None:
                untrack_batch(abandon_signal)
            release_routing_headers(routing_token)
            reset_current_protocol_negotiation(negotiation_token)
            with self._active_lock:
                self._active_batches -= 1
                BATCH_CONCURRENCY_GAUGE.set(self._active_batches)

    def _execute_call(
        self,
        call: CallSpec,
        cancel_event: threading.Event,
        global_timeout: float,
        batch_start_time: float,
        request_ctx: Any | None = None,
    ) -> CallResult:
        """Execute a single call within the batch.

        Acquires global and per-mcp_server concurrency slots via the
        ConcurrencyManager before performing the actual invocation.
        This ensures system-wide and per-mcp_server backpressure even
        when multiple batches run concurrently.

        Handles:
        - Cooperative cancellation
        - Two-level concurrency control (global + per-mcp_server)
        - Single-flight cold starts
        - Circuit breaker checks
        - Response truncation
        - Retry with exponential backoff

        Args:
            call: Call specification.
            cancel_event: Event to check for cancellation.
            global_timeout: Global batch timeout.
            batch_start_time: When batch started (for remaining time calculation).
            request_ctx: The real FastMCP request ``Context`` (or ``None`` on the
                stdio / no-request path), used to read the inbound ``params._meta``
                for W3C trace context. Distinct from the ApplicationContext returned
                by ``get_context()``.

        Returns:
            CallResult for this call.
        """
        roles_token = _bind_caller_roles(call)
        try:
            return self._execute_call_traced(call, cancel_event, global_timeout, batch_start_time, request_ctx)
        finally:
            if roles_token is not None:
                identity_context_var.reset(roles_token)

    def _execute_call_traced(
        self,
        call: CallSpec,
        cancel_event: threading.Event,
        global_timeout: float,
        batch_start_time: float,
        request_ctx: Any | None,
    ) -> CallResult:
        """`_execute_call` under the call's own span, with the caller's roles bound."""
        ctx = get_context()
        call_start = time.perf_counter()

        # Extract W3C TraceContext for distributed tracing. Per SEP-414 it travels
        # in the inbound request's params._meta (un-prefixed traceparent/tracestate);
        # fall back to the legacy call.metadata field. _meta wins when both present.
        # The inbound _meta lives on the FastMCP request_ctx (the ApplicationContext
        # has no request_context); when request_ctx is None the helper yields {} and
        # only call.metadata is used -- the pre-bridge default, unchanged.
        metadata = call.metadata or {}
        carrier_context = extract_trace_context({**metadata, **_inbound_trace_meta(request_ctx)})

        # Create a span for this batch call under its local parent. The carrier
        # only parents it when nothing local does; see _call_span_parent.
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span(
            f"batch.call.{call.tool}",
            **_call_span_parent(carrier_context),
        ) as span:
            span.set_attribute(McpServer.ID, call.mcp_server)
            span.set_attribute(GenAI.TOOL_NAME, call.tool)
            span.set_attribute("batch.call.id", call.call_id)
            for key, value in _identity_span_attributes().items():
                span.set_attribute(key, value)
            result = self._execute_call_inner(
                call,
                cancel_event,
                global_timeout,
                batch_start_time,
                ctx,
                call_start,
            )
            # The inner call handles failures as data (CallResult), so the span
            # never sees an exception. Settle its status explicitly: a failure is
            # ERROR, so failing tool calls are filterable as error traces instead
            # of looking successful, while a refusal the gateway made on purpose
            # stays UNSET (ADR-029 s5). The error's class names it either way;
            # its message can hold what the tool returned, so it stays off the
            # span (GHSA-qwq2-7g49-jxc6).
            if not result.success:
                settle_failed_call(span, result.error_type)
            return result

    def _execute_call_inner(
        self,
        call: CallSpec,
        cancel_event: threading.Event,
        global_timeout: float,
        batch_start_time: float,
        ctx: Any,
        call_start: float,
    ) -> CallResult:
        """Inner execution logic for a single batch call (runs inside trace span).

        Separated from _execute_call so the span wraps the full call lifecycle.

        The body is a chain of gates. Each returns a ``CallResult`` to refuse the
        call or ``None`` to hand it to the next, and they share the mutable
        ``_CallPipeline`` below because the later ones need what the earlier ones
        resolved -- the selected group member, the tool projection, the tenant's
        digest pin.

        Their ORDER is load-bearing rather than incidental: the refusal a caller
        receives decides what it does next, so swapping two gates silently
        changes the answer. ``_GATES`` is that order, and
        tests/unit/test_batch_gate_precedence.py arranges pairs of them to fail
        at once and asserts which one wins.
        """
        pipeline = _CallPipeline(
            call=call,
            ctx=ctx,
            call_start=call_start,
            cancel_event=cancel_event,
            global_timeout=global_timeout,
            batch_start_time=batch_start_time,
            # Read the caller's tenant first: a group's member selection may be
            # tenant-aware (per-tenant canary / version routing, #275). The
            # identity is set by IdentityMiddleware and carried into this worker
            # thread via copy_context() (PR #239).
            caller_tenant_id=(identity.caller.tenant_id if (identity := get_identity_context()) is not None else None),
            resolver=get_tool_access_resolver(),
            proj_registry=get_tool_projection_registry(),
            tracer=get_tracer(__name__),
        )

        refusal = self._run_gates(pipeline)
        if refusal is not None:
            _observe_call(refusal, refused_by_gate=True)
            return refusal

        # The slot of the tenant's execution budget (#1445), taken after every
        # gate -- a call held for approval, or waiting on a cold start, holds
        # none -- and before the execution slot, so a tenant at its limit never
        # queues for one. Its token was taken by `_gate_tenant_budget`.
        admitted = self._enforce_tenant_budget(pipeline)
        if isinstance(admitted, CallResult):
            _observe_gate("tenant_budget", pipeline, admitted)
            _report_gate_refusal(pipeline, "tenant_budget", admitted)
            _observe_call(admitted, refused_by_gate=True)
            return admitted
        try:
            result = self._dispatch(pipeline)
            _observe_call(result, refused_by_gate=False)
            return result
        except _RefusedAtDispatch as e:
            # The same refusal the gate gives after a start it made itself.
            _observe_gate(e.gate, pipeline, e.refusal)
            _report_gate_refusal(pipeline, e.gate, e.refusal)
            _observe_call(e.refusal, refused_by_gate=True)
            return e.refusal
        finally:
            # On every path: a result, a relayed task handle, an exception. A
            # worker thread cannot be cancelled, so a call its batch gave up on
            # releases here too, once its invoke returns.
            admitted.release()

    def _run_gates(self, p: "_CallPipeline") -> CallResult | None:
        """Run `_GATES` in order: the first refusal, or None when every gate lets the call through.

        A token `_gate_tenant_budget` took is given back when a gate after it
        refuses the call, or raises: a call stopped there never ran.
        """
        passed = False
        try:
            for gate in _GATES:
                p.gate_note = None
                refusal = gate(self, p)
                # `hangar.gate.name` is the stage without its `_gate_` prefix,
                # so a stage added to `_GATES` takes its name by the same rule.
                name = gate.__name__.removeprefix("_gate_")
                _observe_gate(name, p, refusal)
                if refusal is not None:
                    _report_gate_refusal(p, name, refusal)
                    return refusal
            passed = True
            return None
        finally:
            if not passed and p.reservation is not None:
                p.reservation.refund()

    def _enforce_tenant_budget(self, p: "_CallPipeline") -> Grant | CallResult:
        """Take the call's slot from its tenant's budget, or refuse the call (#1445).

        Refuses at once: it never waits for a slot, and never retries. A call
        refused here after an approval hold names the approval in its log line:
        its tenant's slots were all taken when it was dispatched, and running
        it again needs a new approval. See `tenant_admission.py`.
        """
        if p.reservation is not None:
            granted = p.reservation.grant()
        else:  # not reached while `_gate_tenant_budget` is a gate: take both rather than neither
            granted = get_tenant_admission().admit(p.caller_tenant_id)
        if isinstance(granted, Grant):
            return granted
        # Read after the approval gate, which clears it for every call.
        return self._refuse_over_budget(p, granted, approval_id=getattr(_approval_loop_local, "approval_id", None))

    def _refuse_over_budget(
        self, p: "_CallPipeline", refusal: Refusal, *, approval_id: str | None = None
    ) -> CallResult:
        """Log, count and build the refusal of a call its tenant's budget does not admit."""
        # A warning when a human's approval is spent on a call that does not run.
        log = logger.warning if approval_id is not None else logger.info
        log(
            "tenant_quota_exceeded",
            mcp_server_id=p.call.mcp_server,
            tool=p.call.tool,
            tenant_id=p.caller_tenant_id,
            budget=refusal.budget,
            reason=refusal.reason,
            approval_id=approval_id,
        )
        TENANT_QUOTA_REFUSALS_TOTAL.inc(budget=refusal.budget, reason=refusal.reason)
        p.note(Gate.DENY, refusal.reason)
        return p.refuse(_TENANT_QUOTA_MESSAGES[refusal.reason], "TenantQuotaExceeded")

    def _dispatch(self, pipeline: "_CallPipeline") -> CallResult:
        """Run a call every gate let through: the execution slot, the invoke, the relay and the group's health."""
        call = pipeline.call
        # Acquire concurrency slots (global + per-mcp_server) before invocation.
        # This is where backpressure happens: if the global or mcp_server semaphore
        # is full, this thread blocks until a slot frees up. Crucially, the call
        # starts as soon as ANY slot is freed -- it does not wait for an entire
        # batch wave to complete (unlike sequential chunking).
        #
        # The span measures only that wait (#1273). The slots are held by
        # `permit`, which outlives the span, so the invoke and its retries run
        # under the call span and the slots are released only once they return.
        cm = self.concurrency_manager
        with ExitStack() as permit:
            with pipeline.tracer.start_as_current_span("concurrency.acquire") as conc_span:
                conc_span.set_attribute(McpServer.ID, call.mcp_server)
                wait_s = permit.enter_context(cm.acquire(call.mcp_server))
                conc_span.set_attribute("concurrency.wait_ms", round(wait_s * 1000, 2))
            if wait_s > 0.01:
                logger.debug(
                    "concurrency_slot_wait",
                    call_id=call.call_id,
                    mcp_server=call.mcp_server,
                    wait_ms=round(wait_s * 1000, 2),
                )

            result = self._invoke_with_retry(
                call,
                pipeline.cancel_event,
                pipeline.effective_timeout,
                pipeline.call_start,
                pipeline.ctx,
                pipeline.target_server_id,
                pipeline=pipeline,
            )

        relayed = self._relay_upstream_task(pipeline, result)
        if relayed is not None:
            return relayed

        # Feed the group's circuit and member rotation with what the outcome says
        # about the member (failover on the call path, #275). A failure the
        # caller caused is not the member's (#1409).
        failed = result.member_outcome or MemberOutcome.UNHEALTHY
        self._report_member(pipeline, MemberOutcome.HEALTHY if result.success else failed)
        return result

    # -- gates ---------------------------------------------------------------
    #
    # Each returns None to let the call through, or a CallResult to refuse it.
    # Registered in _GATES at the bottom of this module, which is the order they
    # run in.

    def _gate_cancelled_before_execution(self, p: "_CallPipeline") -> CallResult | None:
        # A call whose budget is spent is the `global_timeout` gate's to refuse,
        # so it reads `batch_timeout` even when the batch was cancelled as well
        # (#1587).
        if p.cancel_event.is_set() and _remaining_budget(p) > 0:
            # elapsed_ms is 0.0 rather than measured: nothing ran.
            return CallResult(
                index=p.call.index,
                call_id=p.call.call_id,
                success=False,
                error="Cancelled before execution",
                error_type="CancellationError",
                elapsed_ms=0.0,
            )
        return None

    def _gate_global_timeout(self, p: "_CallPipeline") -> CallResult | None:
        """Refuse if the batch's budget is already spent, and set what is left."""
        remaining_global = _remaining_budget(p)
        if remaining_global <= 0:
            return CallResult(
                index=p.call.index,
                call_id=p.call.call_id,
                success=False,
                error="Global timeout exceeded",
                error_type="TimeoutError",
                elapsed_ms=0.0,
            )
        p.effective_timeout = _call_timeout(p, remaining_global)
        return None

    def _gate_resolve_target(self, p: "_CallPipeline") -> CallResult | None:
        """Resolve the call to a concrete backend, selecting a group member if needed.

        For a group the member is selected NOW (tenant-aware when a canary policy
        is set) so the rest of the pipeline -- cold-start, circuit breaker,
        dispatch -- targets a real backend. Policy, withdrawal and digest-pin
        checks below still key on the logical group id.

        A server named directly is dispatched to as itself and never through a
        group's selection. When it is a group member, the policy, withdrawal
        and pin gates below apply its groups' too. Before that, naming a member
        bypassed its group. Which groups own it is read by the governance
        decision, with the overlays, not here (#1488).

        Choosing a group's member is not part of that decision: a selection
        advances the group's strategy, so it is made once. The governance of a
        call naming a group, the group's scope and the selected member's,
        reads no membership.

        The route -- which backend, and why -- is recorded from that one
        selection, never reconstructed (#1286). A server named directly, a
        group member included, is `standalone`: no group selected it.
        """
        p.mcp_server_obj = p.ctx.get_mcp_server(p.call.mcp_server)
        p.target_server_id = p.call.mcp_server
        if p.mcp_server_obj:
            p.route_backend = p.call.mcp_server
            record_route(p.call.mcp_server, RouteReason.STANDALONE.value)
            return None

        p.group_obj = GROUPS.get(p.call.mcp_server)
        if p.group_obj:
            p.is_group = True
            selection = _selection(p.group_obj, p.caller_tenant_id, p.call.pinned_member)
            if selection.member is None:
                record_route(None, selection.reason.value)
                return p.refuse(f"No available member in group '{p.call.mcp_server}'", "NoAvailableMemberError")
            p.mcp_server_obj = selection.member
            p.target_server_id = selection.member.id.value
            p.route_backend = p.target_server_id
            record_route(p.target_server_id, selection.reason.value)
        elif not p.ctx.mcp_server_exists(p.call.mcp_server):
            return p.refuse(f"McpServer '{p.call.mcp_server}' not found", "McpServerNotFoundError")
        else:
            p.route_backend = p.call.mcp_server
            record_route(p.call.mcp_server, RouteReason.STANDALONE.value)
        return None

    def _gate_tool_access(self, p: "_CallPipeline") -> CallResult | None:
        """Tool access policy, checked BEFORE starting the server or executing."""
        with p.tracer.start_as_current_span("policy.check_access") as policy_span:
            policy_span.set_attribute(McpServer.ID, p.call.mcp_server)
            policy_span.set_attribute("gen_ai.tool.name", p.call.tool)
            policy_span.set_attribute("policy.is_group", p.is_group)
            if p.is_group:
                p.group_obj = GROUPS.get(p.call.mcp_server)
            # Every scope the target names, each with the caller's tenant.
            # For a group: the group, and the policy of the member
            # `_gate_resolve_target` selected, keyed by its SERVER id (#1164).
            # For a server: its own policy, plus each group that owns it when
            # it is a member named directly. Deny wins. Decided with the
            # withdrawals and pins, as one set (#1431), through `decide()`.
            allowed = p.governance.allowed
            policy_span.set_attribute("policy.allowed", allowed)

        if allowed:
            return None
        # debug: the refusal is reported by `batch_call_refused`.
        logger.debug(
            "tool_access_denied",
            mcp_server_id=p.call.mcp_server,
            tool=p.call.tool,
            reason="tool_not_in_access_policy",
            owning_groups=list(p.owning_groups),
        )
        TOOL_ACCESS_DENIED_TOTAL.inc(mcp_server=p.call.mcp_server, tool=p.call.tool, reason="tool_not_in_access_policy")
        return p.refuse(_TOOL_ACCESS_DENIED, "ToolAccessDeniedError")

    def _gate_withdrawal(self, p: "_CallPipeline") -> CallResult | None:
        """Tool withdrawal status, checked BEFORE backend invoke (#231).

        Guarantee: per-process-after-reload (registry is config-reload-driven;
        runtime mutation is #235). Rejection is envelope-level; protocol-clean
        -32601 is #232. Semantics: projection is None -> registry unpopulated ->
        do NOT block (safe default). Only an explicit is_withdrawn_for() == True
        causes rejection.

        A group member named directly is also refused a tool withdrawn on any
        group that owns it, for every tenant or for this caller's. This mirrors
        the front door's ``_withdrawal_scopes``, which asks under the member id
        and every group that owns it, and is fail-closed. Before this, a
        withdrawal declared on a group did not hold against a call naming a
        member of that group.
        """
        if not p.governance.withdrawn:
            if p.projection is None:
                p.note(Gate.SKIP, "no_projection")
            return None
        return self._withdrawn_refusal(p.call, p.ctx, p.caller_tenant_id, p.elapsed_ms())

    def _withdrawn_refusal(self, call: CallSpec, ctx: Any, tenant_id: str | None, elapsed_ms: float) -> CallResult:
        """The refusal of a withdrawn tool, logged and published.

        The withdrawal gate and the re-check after an approval hold give this
        same outcome.
        """
        # debug: the refusal is reported by `batch_call_refused`.
        logger.debug("tool_withdrawn_rejected", mcp_server_id=call.mcp_server, tool=call.tool, tenant_id=tenant_id)
        ctx.event_bus.publish(ToolWithdrawnRejected(tenant_id=tenant_id, mcp_server=call.mcp_server, tool=call.tool))
        return CallResult(
            index=call.index,
            call_id=call.call_id,
            success=False,
            error=_withdrawn_message(call.tool),
            error_type="ToolWithdrawnError",
            elapsed_ms=elapsed_ms,
        )

    def _enforce_digest_pins(self, p: "_CallPipeline", definition: Any) -> CallResult | None:
        """Validate the tool's *definition* against every pin in ``p.pins()``. The first refusal wins.

        Usually that is a single pin, the call's own. A call naming a group
        member also carries each pin its groups declare for the tool, and a
        call naming a group the pin of the member it selected (#2460). Each pin
        is enforced in the mode set on the id that declared it, read with the
        pin (#1431).
        """
        for scope, pin, policy in p.pins():
            refusal = self._enforce_digest_pin(p, definition, scope, pin, policy)
            if refusal is not None:
                return refusal
        bound = any(pin.upstream is not None for _scope, pin, _policy in p.pins())
        p.judged = JudgedTool(definition, _upstream_of(p.mcp_server_obj) if bound else None)
        # Bind the pins to the request context, so that if this call returns a task
        # handle, the task's result is held to each of them (#320, ADR-033 §4). Each
        # batch call runs in its own contextvars.copy_context() (see execute()), so
        # this set is confined to the current call.
        pins = tuple((scope, pin) for scope, pin, _policy in p.pins())
        set_current_tool_pin(CurrentToolPin(mcp_server=p.call.mcp_server, tool_name=p.call.tool, pins=pins))
        return None

    def _enforce_digest_pin(
        self, p: "_CallPipeline", definition: Any, scope: str, pin: Any, policy: DigestPolicy
    ) -> CallResult | None:
        """Validate *definition* against the tenant's *pin*; a CallResult means reject.

        *policy* is what *scope*, the id that declared the pin, does with a
        mismatch, read with it. The refusal does not say what changed: that is
        text the upstream wrote, and it goes into the event only (ADR-033 §3).
        """
        try:
            digest_result = DigestValidator(policy).validate_tool(
                definition,
                p.call.mcp_server,
                p.call.call_id,
                tenant_id=p.caller_tenant_id,
                # The upstream that serves the call -- the member a group selected, not
                # the group -- so a pin bound to another upstream does not hold (#1802).
                upstream=_upstream_of(p.mcp_server_obj) if pin.upstream is not None else None,
                approved=partial(p.proj_registry.approved, scope, pin),
            )
            blocked = digest_result.blocked
            event = digest_result.event
        except Exception:  # noqa: BLE001 -- a malformed projection schema must not 500 the call path
            # Cannot compute/verify the digest: fail closed under block, else allow.
            logger.warning(
                "tool_digest_pin_unverifiable",
                mcp_server_id=p.call.mcp_server,
                tool=p.call.tool,
                tenant_id=p.caller_tenant_id,
            )
            blocked = policy.enforcement == DigestEnforcement.BLOCK
            event = None
            # The check broke: `error`, whether or not the mode refuses the call.
            p.note(Gate.ERROR, "digest_unverifiable", pin.sha256)
        if event is not None:
            if event.change and event.change["class"]:
                record_pin_change_class(event.change["class"])
            p.ctx.event_bus.publish(event)
        if blocked:
            # debug: the refusal is reported by `batch_call_refused`.
            logger.debug(
                "tool_digest_pin_rejected",
                mcp_server_id=p.call.mcp_server,
                tool=p.call.tool,
                tenant_id=p.caller_tenant_id,
            )
            # "for this tenant" was true while a pin could only be declared for
            # one, and became a small lie once an all-tenants pin could refuse a
            # caller who carries no tenant at all (#902).
            if p.gate_note is None or p.gate_note[0] != Gate.ERROR:
                p.note(Gate.DENY, "digest_mismatch", pin.sha256)
            return p.refuse(
                f"Tool '{p.call.tool}' schema does not match its pinned digest",
                "ToolDigestMismatchError",
            )
        if p.gate_note is None or p.gate_note[0] == Gate.ALLOW:
            p.note(Gate.ALLOW, revision=pin.sha256)
        return None

    def _gate_digest_pin(self, p: "_CallPipeline") -> CallResult | None:
        """Per-tenant digest pin enforcement (#233).

        If the caller's tenant pinned this tool to an approved digest, validate
        the backend's current schema against it and enforce per the server's
        configured mode. No pin -> unchanged behavior.

        NOTE: the withdrawal check above takes precedence -- a withdrawn tool is
        rejected before reaching here, so no mismatch event fires for a tool that
        is both withdrawn and pinned.

        A pinned tool whose projection is not in the registry yet cannot be
        checked here. That is the state of every backend that has not started in
        this process: the catalogue is populated by the McpServerStarted handler,
        and the cold start happens LATER in this pipeline. Left as-is, the first
        call after a gateway boot skipped the pin entirely -- one unvalidated
        call per boot per server, and gateway restarts are routine in Kubernetes
        (#601). So the check is deferred and re-run by
        _gate_deferred_digest_pin once the cold start has populated the
        catalogue.

        The pins are the governance decision's (`_decide_governance`): the one
        on the id the call named, the one on the member a group selected, and
        those of the groups of a member named directly.
        """
        if not p.pins():
            p.note(Gate.SKIP, "no_pin")
            return None
        if p.projection is None:
            p.digest_pin_deferred = True
            p.note(Gate.DEFERRED, "catalogue_not_loaded")
            return None
        return self._enforce_digest_pins(p, p.projection.schema)

    def _gate_header_exposure(self, p: "_CallPipeline") -> CallResult | None:
        """Refuse a tool the flat projection withholds for its ``x-mcp-header`` annotations (#2253).

        The verdict is `header_verdicts.withholding_verdict`, the one the flat
        projection lists by: an invalid annotation (#1056), then the
        `header_exposure` block of the server, else of each group that owns it
        (#1057). It judges the projection, the schema the upstream served.
        A tool not in the catalogue yet is judged after the cold start, by
        `_gate_deferred_header_exposure`, as the digest pin is (#601).
        """
        if p.projection is None:
            p.header_exposure_deferred = True
            p.note(Gate.DEFERRED, "catalogue_not_loaded")
            return None
        return self._refuse_withheld_header(p, p.projection)

    @staticmethod
    def _refuse_withheld_header(p: "_CallPipeline", projection: Any) -> CallResult | None:
        verdict = withholding_verdict(projection, owners_by_member().get(projection.mcp_server, ()))
        if verdict is None:
            return None
        # debug: the refusal is reported by `batch_call_refused`; the verdict's
        # own reason was logged by `header_verdicts`, as the flat path logs it.
        logger.debug("tool_header_verdict_rejected", mcp_server_id=p.call.mcp_server, tool=p.call.tool)
        p.note(Gate.DENY, verdict.code)
        return p.refuse(f"Tool '{p.call.tool}' is withheld for its header annotations", _HEADER_WITHHELD)

    def _gate_circuit_breaker(self, p: "_CallPipeline") -> CallResult | None:
        """Circuit breaker / health degradation of the resolved target.

        A DEAD target is judged by why it died and by its backoff, not by its
        failure count: see `_refuse_dead_target`.

        A refusal of a group member counts as that member's failure, as a
        failed invocation does. Otherwise a member whose restart keeps failing
        stays in rotation and keeps drawing calls, and the group never fails
        over (#1361).
        """
        if not p.mcp_server_obj:
            p.note(Gate.SKIP, "target_not_loaded")
            return None
        if p.mcp_server_obj.state.value == "dead":
            return self._report_refusal(p, self._refuse_dead_target(p))
        health = getattr(p.mcp_server_obj, "health", None)
        if not (health is not None and health.should_degrade()):
            return None
        BATCH_CIRCUIT_BREAKER_REJECTIONS_TOTAL.inc(mcp_server=p.target_server_id)
        refusal = p.refuse("Circuit breaker open (too many consecutive failures)", "CircuitBreakerOpen")
        return self._report_refusal(p, refusal)

    def _refuse_dead_target(self, p: "_CallPipeline") -> CallResult | None:
        """Refuse a call a DEAD target may not take now; None lets the call start it.

        A capability block is not revived by a call: only a deliberate start
        revives it. Any other dead target is judged by its backoff, not by the
        failure count that got it there. Judged by the count, every call to it
        was refused, and a call is one of the things that revive a dead server
        (#1361). Inside the backoff the call is refused and told how long to
        wait; after it, the cold-start gate starts the server.
        """
        if getattr(p.mcp_server_obj, "dead_reason_snapshot", None) in DEAD_NOT_REVIVED_BY_CALLS:
            return p.refuse(
                "A capability block is not revived by a call; start it explicitly", "CannotStartMcpServerError"
            )
        health = getattr(p.mcp_server_obj, "health", None)
        if health is None or health.can_retry():
            return None
        BATCH_CIRCUIT_BREAKER_REJECTIONS_TOTAL.inc(mcp_server=p.target_server_id)
        return p.refuse(
            f"Circuit breaker open (too many consecutive failures); retry in {health.time_until_retry():.1f}s",
            "CircuitBreakerOpen",
            retry_after_s=health.time_until_retry(),
        )

    @classmethod
    def _report_refusal(
        cls, p: "_CallPipeline", refusal: CallResult | None, cause: BaseException | None = None
    ) -> CallResult | None:
        """Report a refused group member to its group, as a failed invocation is (#1361).

        The refusal's code decides what it says about the member, or *cause*,
        the error behind it, when there is one: a start the command bus refused
        for its rate limit is Hangar's refusal, not the member failing (#1409).
        """
        if refusal is not None:
            cls._report_member(p, member_outcome(cause if cause is not None else refusal.error_type))
        return refusal

    @staticmethod
    def _report_member(p: "_CallPipeline", outcome: MemberOutcome) -> None:
        """Tell a group what *outcome* says about the member that took the call (#1409).

        Then drain it, so what the group made of the outcome -- a member out of
        rotation, the circuit opened -- reaches a subscriber on this call rather
        than on whenever somebody next edits the group (#1410).
        """
        if not (p.is_group and p.group_obj is not None):
            return
        if outcome is MemberOutcome.HEALTHY:
            p.group_obj.report_success(p.target_server_id)
        elif outcome is MemberOutcome.UNHEALTHY:
            p.group_obj.report_failure(p.target_server_id)
        else:
            # UNJUDGED: the group was told nothing, so it recorded nothing.
            return
        publish_group_events(p.ctx.event_bus, p.group_obj)

    @staticmethod
    def _refused_start(p: "_CallPipeline", e: CannotStartMcpServerError) -> CallResult:
        """A call's start the server refused, coded as `_refuse_dead_target` codes the same condition."""
        if e.reason == START_REFUSED_NOT_REVIVED_BY_CALLS:
            return p.refuse(
                "A capability block is not revived by a call; start it explicitly", "CannotStartMcpServerError"
            )
        if e.reason.startswith(START_REFUSED_IN_BACKOFF):
            BATCH_CIRCUIT_BREAKER_REJECTIONS_TOTAL.inc(mcp_server=p.target_server_id)
            return p.refuse(
                f"Circuit breaker open (too many consecutive failures); retry in {e.time_until_retry:.1f}s",
                "CircuitBreakerOpen",
                retry_after_s=e.time_until_retry,
            )
        return p.refuse(f"Failed to start mcp_server: {e}", "McpServerStartError")

    def _gate_validators(self, p: "_CallPipeline") -> CallResult | None:
        """Interceptor validators, fail-closed BEFORE prompting for approval.

        Ordered ahead of the approval gate so a validator denial short-circuits
        without blocking on a human decision. Empty pipeline (default) allows.
        """
        denied = self._check_validators(p.call)
        if denied is None:
            return None
        denied.elapsed_ms = p.elapsed_ms()
        return denied

    def _gate_tenant_budget(self, p: "_CallPipeline") -> CallResult | None:
        """Whether the caller's tenant has a budget, and a token for this call (#1445).

        After the policy gates, so a call they refuse spends nothing. Before
        the approval hold and the cold start, so a caller with no budget, or
        over its rate, neither asks a human to approve a call that cannot run
        nor starts a stopped server. The token goes back if a later gate
        refuses the call (`_run_gates`); the slot is taken last, by
        `_enforce_tenant_budget`.

        Being before the cold start puts it before the deferred pin check
        (#601), which needs the catalogue a cold start fills. On a server that
        has not started, a caller refused here is told `TenantQuotaExceeded`,
        not a pin mismatch, and nothing starts. Pinned by
        tests/unit/test_batch_gate_precedence.py.
        """
        reserved = get_tenant_admission().reserve(p.caller_tenant_id)
        if isinstance(reserved, Refusal):
            return self._refuse_over_budget(p, reserved)
        p.reservation = reserved
        return None

    def _gate_approval(self, p: "_CallPipeline") -> CallResult | None:
        """Human approval gate, plus the re-check of everything it paused.

        The policy is configured via the server config and applied to the
        ToolAccessResolver; this uses the resolver's effective policy
        (mcp_server-specific or _global fallback).
        """
        with p.tracer.start_as_current_span("approval_gate.check") as approval_span:
            approval_span.set_attribute(McpServer.ID, p.call.mcp_server)
            approval_span.set_attribute("gen_ai.tool.name", p.call.tool)
            hold_started = time.perf_counter()
            approval_result = self._check_approval_gate(
                p.call,
                p.resolver,
                p.ctx,
                tenant_id=p.caller_tenant_id,
                governance=p.governance,
                abandoned=p.cancel_event,
                caller_gone=p.call.caller_gone,
            )
            if approval_result is not None:
                approval_span.set_attribute("approval.result", approval_result.error_type or "denied")
                approval_result.elapsed_ms = p.elapsed_ms()
                return approval_result

            # Re-establish validity after the hold. The gate blocks for up to
            # `approval_timeout_seconds` (300 by default), and every check that
            # preceded it -- effective policy, tool withdrawal, the pinned tool
            # digest -- was evaluated against the world as it was *before* that
            # pause. Config reload is a supported live operation, so withdrawing
            # a tool or tightening a policy while a decision is pending left the
            # held call to dispatch on the superseded decision.
            granted_id = getattr(_approval_loop_local, "approval_id", None)
            p.granted_approval_id = granted_id
            if granted_id is not None:
                # The hold is outside the budget (#2271): the upstream gets what
                # was left when the hold began, not what the wall clock left.
                p.held_s = time.perf_counter() - hold_started
                p.effective_timeout = _call_timeout(p, _remaining_budget(p))
                # Any pin stands for "there is something to re-verify". The
                # callback re-verifies all of them, the group pins of a member
                # named directly included.
                pins = p.pins()
                refusal = self._revalidate_after_hold(
                    p.call,
                    p.resolver,
                    p.ctx,
                    granted_id,
                    pins[-1][1] if pins else None,
                    p.proj_registry,
                    p.caller_tenant_id,
                    lambda projection, _pin: self._enforce_digest_pins(p, projection.schema),
                    group_id=p.call.mcp_server if p.is_group else None,
                    target_server_id=p.target_server_id,
                )
                if refusal is not None:
                    # A pin re-verified in the callback wrote its own note; the
                    # refusal's error_type is what the approval gate says.
                    p.gate_note = None
                    approval_span.set_attribute("approval.result", "revalidation_failed")
                    refusal.elapsed_ms = p.elapsed_ms()
                    return refusal
            label = None
            if approval_span.is_recording():
                # Only while someone will read it: without a gate the label
                # costs a second L7 evaluation of the arguments.
                label = self._approval_pass_label(p, granted_id)
                approval_span.set_attribute("approval.result", label)
            # The label is reused, never recomputed, for the gate's event. Not
            # recording, there is no span to record it on.
            p.note(Gate.SKIP if label == "not_required" else Gate.ALLOW, label)
        return None

    def _approval_pass_label(self, p: "_CallPipeline", granted_id: str | None) -> str:
        """What a pass through the approval gate was, for its span (#1274).

        Read-only, and it never raises: the label reports the decision already
        made above and must not take part in it.
        """
        if granted_id is not None:
            return "approved"  # granted by a human, then revalidated
        if getattr(p.ctx, "approval_gate", None) is not None:
            return "not_required"
        try:
            # An L7 requireApproval with nobody to ask passes the gate and is
            # refused by the aggregate at dispatch (see _check_approval_gate).
            l7_rule = self._l7_approval_rule(p.call, p.ctx, policy=p.governance.l7_policy)
        except Exception:  # noqa: BLE001 -- a span label must never decide the call
            return "not_required"
        return "unavailable" if l7_rule is not None else "not_required"

    def _l7_refuses_without_a_start(self, p: "_CallPipeline") -> bool:
        """Whether the target's enforced L7 policy will refuse this call, so starting it would be for nothing.

        True for a deny, and for a requireApproval nobody granted: the aggregate
        raises on both before it wakes the server. Audit mode never refuses, and
        a call with a pin check still to run is left to start, because that check
        reads the catalogue the start publishes (#601). Read-only: the verdict the
        aggregate reaches is the one recorded. The arguments are the call's own;
        a mutator that rewrites them after this point can only make the aggregate
        allow what this predicted a refusal for, and the aggregate then starts the
        server itself.
        """
        if p.digest_pin_deferred:
            return False
        try:
            policy = p.governance.l7_policy
            if policy is None:
                return False
            from mcp_hangar.context import get_routing_headers
            from mcp_hangar.domain.policies.egress_l7 import PolicyMode, ToolAction, evaluate

            if policy.mode is not PolicyMode.ENFORCE:
                return False
            headers = get_routing_headers()
            action = evaluate(
                p.call.tool, p.call.arguments or {}, policy, headers, input_responses=p.call.input_responses
            ).action
        except Exception:  # noqa: BLE001 -- a prediction must never decide the call: start as before
            return False
        if action is ToolAction.DENY:
            return True
        return action is ToolAction.REQUIRE_APPROVAL and getattr(_approval_loop_local, "approval_id", None) is None

    def _gate_cold_start(self, p: "_CallPipeline") -> CallResult | None:
        """Single-flight cold start of the resolved target.

        A DEAD target starts here too. A call is one of the things that revive
        a dead server (#1361), and starting it here rather than inside the
        invocation is what re-runs a deferred digest pin. It is judged again
        first: the approval gate can hold a call for minutes after the
        circuit-breaker gate let it through. A group member that is refused,
        or fails to start, counts as that member's failure. A start Hangar
        itself refused, for the command bus's rate limit, does not (#1409).
        """
        if not (p.mcp_server_obj and p.mcp_server_obj.state.value in ("cold", "dead")):
            p.note(Gate.SKIP, "not_cold")
            return None
        if p.mcp_server_obj.state.value == "dead":
            refusal = self._refuse_dead_target(p)
            if refusal is not None:
                return self._report_refusal(p, refusal)
        if self._l7_refuses_without_a_start(p):
            # The aggregate refuses this call before it reaches ensure_ready, with
            # the event and the record a refusal carries. Starting the server here
            # first made a denied call spawn it and run initialize and tools/list
            # upstream (#1708).
            p.note(Gate.SKIP, "l7_refuses")
            return None
        with p.tracer.start_as_current_span("mcp_server.cold_start") as cs_span:
            # The target the caller named; the member a group selected is the backend (#1286).
            cs_span.set_attribute(McpServer.ID, p.call.mcp_server)
            cs_span.set_attribute(Route.BACKEND, p.target_server_id)
            try:
                self._single_flight.do(
                    p.target_server_id,
                    lambda: p.ctx.command_bus.send(
                        StartMcpServerCommand(mcp_server_id=p.target_server_id, deliberate=False)
                    ),
                )
                cs_span.set_attribute("cold_start.result", "success")
            except CannotStartMcpServerError as e:
                # The server's own check refused the start after this gate's
                # passed: each draws the backoff's jitter afresh, or the server
                # was blocked in between. Not a failed start (#1446).
                cs_span.set_attribute("cold_start.result", "refused")
                return self._report_refusal(p, self._refused_start(p, e))
            except UpstreamPeerKeyMismatchError as e:
                # The upstream's TLS key is not in its key list (ADR-030 §5): a
                # refusal with its own reason, so no handled failure on the span.
                cs_span.set_attribute("cold_start.result", "refused")
                p.observed_peer_spki = e.observed_peer_spki
                refusal = p.refuse(str(e), "UpstreamPeerKeyMismatchError")
                return self._report_refusal(p, refusal, cause=e)
            except Exception as e:  # noqa: BLE001 -- fault-barrier: mcp_server start failure must return error result, not crash batch
                cs_span.set_attribute("cold_start.result", "error")
                record_handled_failure(cs_span, e)
                refusal = p.refuse(f"Failed to start mcp_server: {e}", "McpServerStartError")
                return self._report_refusal(p, refusal, cause=e)
        if p.judged is not None:
            # The pins were judged on what an earlier process served. Judge
            # them again if the one started now serves something else (#2522).
            started = p.reresolve_projection()
            p.digest_pin_deferred = started is None or started.schema != p.judged.definition
        return None

    def _judge_what_is_served(self, p: "_CallPipeline", definition: Any) -> None:
        """Judge the pins on the *definition* the server refused to run the call on (#2522).

        The server was started, or listed again, after the last pin gate. Nothing
        was sent yet. Returns when the pins let the call through, with
        ``p.judged`` set for the next try.

        Raises:
            _RefusedAtDispatch: A pin refuses it.
        """
        p.gate_note = None
        # A reload may have replaced the server since its target was resolved.
        p.mcp_server_obj = p.ctx.get_mcp_server(p.target_server_id) or p.mcp_server_obj
        refusal = self._enforce_digest_pins(p, definition)
        if refusal is not None:
            raise _RefusedAtDispatch("deferred_digest_pin", refusal)

    def _send_what_was_judged(self, p: "_CallPipeline", send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """*send* the call, judging it again when the server serves another definition than the gates judged.

        Raises:
            _RefusedAtDispatch: A pin refuses what is served now (#2522), or the
                definition cannot be served, with a pin or without one (#2529).
        """
        try:
            for _ in range(_DEFINITION_CHANGES):
                try:
                    return send()
                except ToolDefinitionChangedError as changed:
                    if p.judged is None:
                        raise
                    self._judge_what_is_served(p, changed.definition)
            if all(policy.enforcement != DigestEnforcement.BLOCK for _scope, _pin, policy in p.pins()):
                p.judged = None  # no pin of this call refuses anything: send it whatever is served
            return send()
        except ToolDefinitionInvalidError as invalid:
            p.gate_note = None
            raise _RefusedAtDispatch("deferred_definition", self._invalid_definition_refusal(p)) from invalid

    def _gate_deferred_digest_pin(self, p: "_CallPipeline") -> CallResult | None:
        """Run the pin check the cold start made possible (#601), or made stale (#2522).

        The cold start published McpServerStarted, so the tool catalogue exists
        now. Still missing afterwards means the tool never appeared in the
        catalogue at all, which for a PINNED tool is unverifiable -> fail closed
        under BLOCK, matching how an uncomputable digest is treated inside the
        gate.
        """
        if not p.digest_pin_deferred:
            p.note(Gate.SKIP, "not_deferred")
            return None
        late_projection = p.reresolve_projection()
        if late_projection is not None:
            return self._enforce_digest_pins(p, late_projection.schema)
        if all(policy.enforcement != DigestEnforcement.BLOCK for _scope, _pin, policy in p.pins()):
            p.note(Gate.ALLOW, "digest_unverifiable")
            p.judged = JudgedTool({})
            return None
        p.note(Gate.DENY, "digest_unverifiable")
        # debug: the refusal is reported by `batch_call_refused`.
        logger.debug(
            "tool_digest_pin_unresolvable",
            mcp_server_id=p.call.mcp_server,
            tool=p.call.tool,
            tenant_id=p.caller_tenant_id,
        )
        return p.refuse(
            f"Tool '{p.call.tool}' is pinned for this tenant but its schema could not be verified",
            "ToolDigestMismatchError",
        )

    def _gate_deferred_header_exposure(self, p: "_CallPipeline") -> CallResult | None:
        """Run the header verdict the cold start made possible (#2253).

        Still no schema afterwards fails closed when a `header_exposure` block
        that withholds governs the server: its verdict cannot be known. With
        none, the only verdict left is the annotation check, which needs a
        schema to say anything; the call goes through as before.
        """
        if not p.header_exposure_deferred:
            p.note(Gate.SKIP, "not_deferred")
            return None
        late_projection = p.reresolve_projection()
        if late_projection is not None:
            return self._refuse_withheld_header(p, late_projection)
        server = p.target_server_id or p.call.mcp_server
        if not can_withhold(server, owners_by_member().get(server, ())):
            p.note(Gate.SKIP, "no_projection")
            return None
        p.note(Gate.DENY, "schema_unknown")
        return p.refuse(
            f"Tool '{p.call.tool}' is withheld: its header annotations could not be checked", _HEADER_WITHHELD
        )

    def _gate_definition(self, p: "_CallPipeline") -> CallResult | None:
        """Refuse a tool whose upstream definition cannot be served (#2398, #2399).

        The projection registry leaves such a tool out of every listing and
        keeps why. Without this gate a call of it went through: a tool with no
        projection reads as "not discovered yet, do not block". It holds in
        every enforcement mode, pinned or not (ADR-033). Asked here only of a
        READY server, whose verdict is its current listing's, so the call is
        refused before an approval is asked for it. Any other server is asked by
        `_gate_deferred_definition` after the cold start: a stopped server's
        verdict is its last run's, and refusing on it would refuse a tool the
        upstream has since fixed with a call that never starts the server.
        """
        state = getattr(getattr(p.mcp_server_obj, "state", None), "value", None)
        if state != "ready":
            p.definition_deferred = True
            p.note(Gate.DEFERRED, "catalogue_not_loaded")
            return None
        return self._refuse_invalid_definition(p)

    def _gate_deferred_definition(self, p: "_CallPipeline") -> CallResult | None:
        """Run the definition check the cold start made current (#2398, #2399)."""
        if not p.definition_deferred:
            p.note(Gate.SKIP, "not_deferred")
            return None
        return self._refuse_invalid_definition(p)

    @staticmethod
    def _refuse_invalid_definition(p: "_CallPipeline") -> CallResult | None:
        server = p.target_server_id or p.call.mcp_server
        if p.proj_registry.invalid_definition(server, p.call.tool) is None:
            return None
        return BatchExecutor._invalid_definition_refusal(p)

    @staticmethod
    def _invalid_definition_refusal(p: "_CallPipeline") -> CallResult:
        server = p.target_server_id or p.call.mcp_server
        # debug: the refusal is reported by `batch_call_refused`; the verdict by `tool_definition_withheld`.
        logger.debug("tool_definition_invalid_rejected", mcp_server_id=server, tool=p.call.tool)
        return p.refuse(
            f"Tool '{p.call.tool}' is withheld: its definition from the upstream could not be validated",
            _DEFINITION_INVALID,
        )

    def _gate_cancelled_after_cold_start(self, p: "_CallPipeline") -> CallResult | None:
        # The budget is the call's own clock (#2271): the batch's deadline does
        # not set the cancel event, and a hold does not spend the budget.
        if not p.cancel_event.is_set() and _remaining_budget(p) > 0:
            return None
        self._cancel_granted_approval(p)
        return p.refuse("Cancelled after cold start", "CancellationError")

    @staticmethod
    def _cancel_granted_approval(p: "_CallPipeline") -> None:
        """Record a granted approval as cancelled when its call is cancelled before dispatch (#1730).

        The grant was published when the hold ended; a call refused after that
        did not run, and the trail must not read as a grant that took effect.
        A failure to record it is logged and does not change the refusal.
        """
        if p.granted_approval_id is None:
            return
        gate_service = getattr(p.ctx, "approval_gate", None)
        if gate_service is None or not hasattr(gate_service, "cancel_after_grant"):
            return
        try:
            _run_approval_coroutine(gate_service.cancel_after_grant(p.granted_approval_id))
        except Exception as exc:  # noqa: BLE001 -- the call is already refused; this only annotates the trail
            logger.warning(
                "approval_cancel_after_grant_failed",
                approval_id=p.granted_approval_id,
                error_type=bounded_error_type(type(exc).__name__),
            )

    def _relay_upstream_task(self, p: "_CallPipeline", result: CallResult) -> CallResult | None:
        """Upstream MCP task handle (ADR-014 P3).

        Two mutually exclusive outcomes, both an EARLY return BEFORE the
        group-health block (a task creation is NOT a healthy-member outcome, so
        report_success must not fire for it):

         - Relay kill-switch ON (the governed task store is wired on the app ctx,
           which happens ONLY when config.relay_tasks_enabled is True): CAPTURE
           the request context into the CallResult and return it as a success.
           This worker performs NO store write -- per ADR-014 D4 the actual
           register + TaskCreated emit runs on the MAIN LOOP at the relay seam
           (relay_seam.py), before the handle reaches the client.
         - Kill-switch OFF (store absent): byte-identical to the ADR-008
           relay-only stance -- a clean TaskRelayNotSupported rejection, so the
           client never gets an untracked, unusable handle.

        The store's mere presence on ctx is the kill-switch: the factory wires
        governed_task_store ONLY under `HAS_NATIVE_TASKS and relay_tasks_enabled`
        (see fastmcp_server/factory._enable_governed_tasks), and the real
        ApplicationContext field defaults to None. Reading it here needs no
        config plumbing into the worker.
        """
        if not (result.success and isinstance(result.result, dict) and _is_task_result(result.result)):
            return None
        if getattr(p.ctx, "governed_task_store", None) is not None:
            logger.debug(
                "upstream_task_result_captured_for_relay",
                mcp_server=p.call.mcp_server,
                tool=p.call.tool,
                call_id=p.call.call_id,
            )
            return CallResult(
                index=p.call.index,
                call_id=p.call.call_id,
                success=True,
                result=result.result,
                elapsed_ms=result.elapsed_ms,
                relay_capture=RelayCapture(
                    identity=get_identity_context(),
                    pin=get_current_tool_pin(),
                    target_server_id=p.target_server_id,
                    correlation_id=p.call.call_id,
                    upstream=result.result,
                    logical_mcp_server=p.call.mcp_server,
                    tool=p.call.tool,
                    # Read inside `batch.call.<tool>`: the span this call's task links back to.
                    origin_traceparent=current_traceparent(),
                ),
            )
        logger.warning(
            "upstream_task_result_rejected",
            mcp_server=p.call.mcp_server,
            tool=p.call.tool,
            call_id=p.call.call_id,
        )
        return CallResult(
            index=p.call.index,
            call_id=p.call.call_id,
            success=False,
            error=(
                "Upstream returned an MCP task handle; Hangar does not yet relay "
                "or govern task results (relay-only, ADR-008). The task is not "
                "tracked, so the handle is unusable."
            ),
            error_type="TaskRelayNotSupported",
            elapsed_ms=result.elapsed_ms,
        )

    def _invoke_with_retry(
        self,
        call: CallSpec,
        cancel_event: threading.Event,
        effective_timeout: float,
        call_start: float,
        ctx: Any,
        target_server_id: str | None = None,
        *,
        pipeline: "_CallPipeline",
    ) -> CallResult:
        """Perform the tool invocation, optionally with retries.

        This method runs while concurrency slots are held. It contains the
        actual I/O (command bus send) and retry logic extracted from
        _execute_call for clarity.

        Args:
            call: Call specification.
            cancel_event: Event to check for cancellation.
            effective_timeout: Timeout for this call.
            call_start: Monotonic time when the call started.
            ctx: Application context.
            pipeline: The call's state, for its pins.

        Returns:
            CallResult for this call.

        Raises:
            _RefusedAtDispatch: The server started since the gates, and what it serves now is refused.
        """

        # Define the invocation operation for retry
        tracer = get_tracer(__name__)

        # Dispatch to the resolved target: the selected group member when
        # call.mcp_server is a group, otherwise the server itself.
        dispatch_server_id = target_server_id or call.mcp_server

        # Interceptor mutators (request): transform the outgoing arguments payload
        # once, before dispatch (and before any retry). Empty pipeline (default)
        # returns the arguments unchanged, preserving current behavior.
        mutated_arguments = self._mutate("tools/call", "request", call.arguments or {}, call.call_id)
        mutated_upstream_input = self._mutated_upstream_input(call)

        # Which attempt is running, so each `command.send` span says which one it
        # is (#1287). A list, not an int, because `do_invoke` closes over it.
        attempt_index = [0]
        # The L7 verdict of the latest attempt (#1295): a refusal is never
        # retried, so the last attempt's verdict is the call's.
        l7_holder = [L7VerdictHolder()]

        def do_invoke() -> dict[str, Any]:
            attempt_index[0] += 1
            return self._send_what_was_judged(pipeline, send)

        def send() -> dict[str, Any]:
            with tracer.start_as_current_span("command.send.InvokeToolCommand") as cmd_span:
                cmd_span.set_attribute(McpServer.ID, call.mcp_server)
                cmd_span.set_attribute(Route.BACKEND, dispatch_server_id)
                cmd_span.set_attribute("gen_ai.tool.name", call.tool)
                cmd_span.set_attribute("command.timeout", effective_timeout)
                cmd_span.set_attribute(Retry.INDEX, attempt_index[0])
                command = InvokeToolCommand(
                    mcp_server_id=dispatch_server_id,
                    tool_name=call.tool,
                    arguments=mutated_arguments,
                    timeout=effective_timeout,
                    # A granted (and revalidated) approval converts the L7
                    # requireApproval verdict in the aggregate (#921); None
                    # when nothing was granted, and deny still wins inside.
                    l7_approval_id=getattr(_approval_loop_local, "approval_id", None),
                    progress_token=call.progress_token,
                    # What the caller named, so the call's audit record is
                    # keyed on the group and not the member (#1594).
                    logical_target=call.mcp_server,
                    upstream_input=mutated_upstream_input,
                    judged=pipeline.judged,
                )
                l7_holder[0] = L7VerdictHolder()
                with holding_l7_verdict(l7_holder[0]):
                    result = ctx.command_bus.send(command)
                cmd_span.set_attribute("command.result", "success")
                return cast(dict[str, Any], result)

        # Execute with retry, under whichever policy applies (#1162).
        retry_result: RetryResult | None = None
        policy = _retry_policy_for(call)
        if policy is not None:
            with tracer.start_as_current_span("invoke_with_retry") as retry_span:
                retry_span.set_attribute("retry.max_attempts", policy.max_attempts)
                retry_span.set_attribute("retry.backoff", str(policy.backoff))
                retry_span.set_attribute(McpServer.ID, call.mcp_server)
                retry_span.set_attribute("gen_ai.tool.name", call.tool)
                retry_result = retry_sync(
                    operation=do_invoke,
                    policy=policy,
                    mcp_server=call.mcp_server,
                    operation_name=call.tool,
                    # One event per retried failure, carrying the reason and the
                    # backoff about to be waited out. `retry_sync` calls this
                    # before it sleeps, so the delay recorded is the one taken.
                    on_retry=lambda index, error, delay: record_retry_attempt(
                        Retry.LAYER_EXECUTOR, index, type(error).__qualname__, delay
                    ),
                )
                retry_span.set_attribute("retry.attempts", retry_result.attempt_count)
                retry_span.set_attribute("retry.success", retry_result.success)
                retry_span.set_attribute(Retry.OUTCOME, _retry_outcome(retry_result))
            l7 = _l7_decision(l7_holder[0])
            if retry_result.success:
                result = retry_result.result
            else:
                if isinstance(retry_result.final_error, _RefusedAtDispatch):
                    raise retry_result.final_error
                # All retries exhausted
                elapsed_ms = (time.perf_counter() - call_start) * 1000
                error_type = type(retry_result.final_error).__name__ if retry_result.final_error else "UnknownError"
                error_msg = str(retry_result.final_error) if retry_result.final_error else "Unknown error"

                _log_call_failure(call, retry_result.final_error, error_type, elapsed_ms, l7)
                error_msg, refusal_meta = _refuse_at_dispatch(
                    ctx, call, retry_result.final_error, error_msg, elapsed_ms, l7, dispatch_server_id
                )

                return CallResult(
                    index=call.index,
                    call_id=call.call_id,
                    success=False,
                    error=error_msg,
                    error_type=error_type,
                    elapsed_ms=elapsed_ms,
                    member_outcome=member_outcome(retry_result.final_error),
                    upstream_result=_upstream_result_of(retry_result.final_error),
                    upstream_missing_capability=_missing_capability_of(retry_result.final_error),
                    l7_evaluator_failed=l7 is not None and l7.evaluator_failed,
                    refusal_meta=refusal_meta,
                    retry_metadata=RetryMetadata(
                        attempts=retry_result.attempt_count,
                        retries=[a.error_type for a in retry_result.attempts],
                        total_time_ms=retry_result.total_time_s * 1000,
                    ),
                )
        else:
            # No retry - direct execution
            try:
                result = do_invoke()
            except _RefusedAtDispatch:
                raise
            except Exception as e:  # noqa: BLE001 -- fault-barrier: tool invocation failure must return error result, not crash batch
                elapsed_ms = (time.perf_counter() - call_start) * 1000
                error_type = type(e).__name__
                l7 = _l7_decision(l7_holder[0])

                _log_call_failure(call, e, error_type, elapsed_ms, l7)
                error_msg, refusal_meta = _refuse_at_dispatch(ctx, call, e, str(e), elapsed_ms, l7, dispatch_server_id)

                return CallResult(
                    index=call.index,
                    call_id=call.call_id,
                    success=False,
                    error=error_msg,
                    error_type=error_type,
                    elapsed_ms=elapsed_ms,
                    member_outcome=member_outcome(e),
                    upstream_result=_upstream_result_of(e),
                    upstream_missing_capability=_missing_capability_of(e),
                    l7_evaluator_failed=l7 is not None and l7.evaluator_failed,
                    refusal_meta=refusal_meta,
                )
            else:
                _l7_decision(l7_holder[0])

        # Build retry metadata if retries were used
        retry_meta = None
        if retry_result:
            retry_meta = RetryMetadata(
                attempts=retry_result.attempt_count,
                retries=[a.error_type for a in retry_result.attempts],
                total_time_ms=retry_result.total_time_s * 1000,
            )

        if is_input_required(result) and not call.relays_input_required:
            return _input_required_unsupported(call, call_start, retry_meta)

        # Interceptor mutators (response): transform the returned result payload
        # after a successful invoke, before building the success CallResult.
        # Empty pipeline (default) returns it unchanged. A result over the read
        # limit never gets here: the transport failed the call with
        # `ResponseTooLarge` before it was held (#1613).
        result = self._mutate("tools/call", "response", cast(dict[str, Any], result), call.call_id)

        elapsed_ms = (time.perf_counter() - call_start) * 1000

        logger.debug(
            "batch_call_completed",
            call_id=call.call_id,
            mcp_server=call.mcp_server,
            tool=call.tool,
            success=True,
            elapsed_ms=round(elapsed_ms, 2),
            retry_attempts=retry_result.attempt_count if retry_result else 1,
        )

        return CallResult(
            index=call.index,
            call_id=call.call_id,
            success=True,
            result=result,
            elapsed_ms=elapsed_ms,
            retry_metadata=retry_meta,
            served_by=dispatch_server_id,
        )


def _input_required_unsupported(call: CallSpec, call_start: float, retry_meta: RetryMetadata | None) -> CallResult:
    """The result of a call whose upstream asked for input its caller cannot be handed (#2429).

    Nothing of the upstream's answer is kept: its ``requestState`` is of no use
    without a retry. The member answered, so it is healthy.
    """
    elapsed_ms = (time.perf_counter() - call_start) * 1000
    _log_call_failure(call, INPUT_REQUIRED_UNSUPPORTED_TEXT, INPUT_REQUIRED_UNSUPPORTED, elapsed_ms)
    return CallResult(
        index=call.index,
        call_id=call.call_id,
        success=False,
        error=INPUT_REQUIRED_UNSUPPORTED_TEXT,
        error_type=INPUT_REQUIRED_UNSUPPORTED,
        elapsed_ms=elapsed_ms,
        member_outcome=MemberOutcome.HEALTHY,
        retry_metadata=retry_meta,
    )


def _upstream_result_of(error: BaseException | None) -> dict[str, Any] | None:
    """The result an upstream sent with ``isError: true``, as the aggregate kept it (#1900).

    Relayed untouched: Hangar neither adds to nor rewrites what the upstream said,
    and never replaces an upstream's remediation hint with one of its own. A
    failure Hangar raises itself carries Hangar's reason in ``error``, not here.
    """
    details = getattr(error, "details", None)
    if not isinstance(details, dict) or not details.get("is_error"):
        return None
    result = details.get("result")
    return result if isinstance(result, dict) else None


def _missing_capability_of(error: BaseException | None) -> dict[str, Any] | None:
    """The upstream's ``-32021`` the aggregate kept, for the front door to judge (#2315)."""
    details = getattr(error, "details", None)
    kept = details.get("missing_capability") if isinstance(details, dict) else None
    return kept if isinstance(kept, dict) else None


def _remaining_budget(p: _CallPipeline) -> float:
    """What is left of the call's share of the batch budget, in seconds; zero or less when it is spent.

    The time the call was held for approval is not counted (#2271): a human's
    decision does not spend the budget its upstream call runs on.
    """
    return p.global_timeout - (time.perf_counter() - p.batch_start_time - p.held_s)


def _call_timeout(p: _CallPipeline, remaining: float) -> float:
    """The upstream call's timeout: what is left of the budget, capped by the call's own timeout."""
    return min(p.call.timeout, remaining) if p.call.timeout is not None else remaining


def _gate_decision(p: _CallPipeline, refusal: CallResult | None) -> tuple[str, str | None, str | None]:
    """What a gate decided: outcome, bounded reason, revision.

    One computation for both sinks. The span event and the log line have to say
    the same thing about the same gate (ADR-029 s5), and they did not while each
    derived it for itself: the span read `hangar.gate.outcome=deny` while the log
    read `batch_call_failed`, or said nothing at all.
    """
    if p.gate_note is not None:
        return p.gate_note
    if refusal is not None:
        error_type = refusal.error_type or ""
        outcome = Gate.ERROR if error_type in _GATE_ERRORS else Gate.DENY
        return outcome, GATE_REASONS.get(error_type), None
    return Gate.ALLOW, None, None


def _l7_decision(holder: L7VerdictHolder) -> L7Decision | None:
    """The L7 verdict of the call's last attempt, bounded and set on its span (#1295). Never raises.

    One reading for both sinks, as `_gate_decision` is for a gate: the span's
    `hangar.l7.*` and the refusal's log line come from this value, and nothing
    classifies the call again or evaluates the policy a second time.
    """
    try:
        decision = bounded_l7_decision(holder.verdict)
        if decision is not None:
            record_l7_decision(decision)
        return decision
    except Exception:  # noqa: BLE001 -- fault barrier: telemetry must not break a call
        logger.debug("l7_observation_failed")
        return None


def _log_gate_outcome(p: _CallPipeline, gate: str, refusal: CallResult) -> None:
    """Log the gate that stopped this call: one line, at the level it deserves.

    A refusal is an enforcement decision taken on purpose, so it is a warning and
    it names the gate and the bounded reason the span carries. `_log_call_failure`
    said that only for the two L7 error types it knew, and only on the invoke
    path, which a refused call never reaches: a gate refusal was left to whatever
    line the gate wrote for itself, under its own name and at its own level, so
    "which calls were refused yesterday" had no single answer (ADR-029 s5).

    A refusal carries no free text (#1581). `refusal.error` is the message the
    caller is told, and a gate fills it from text it does not bound: an
    approver's own reason, a validator's reason, the server name the caller
    typed. The data-handling contract allows a log line identifiers and bounded
    codes (#1276), and `reason` and `error_type` already say why.

    A gate that broke rather than refused keeps `batch_call_failed` at debug, as
    the invoke path does for a failure, and keeps `error` there: what broke is
    in the exception text, and the contract forbids upstream text at INFO and
    above only. The redaction and length processors still apply to it.
    """
    outcome, reason, _revision = _gate_decision(p, refusal)
    refused = outcome == Gate.DENY
    fields: dict[str, Any] = {} if refused else {"error": refusal.error}
    log = logger.warning if refused else logger.debug
    log(
        "batch_call_refused" if refused else "batch_call_failed",
        call_id=p.call.call_id,
        mcp_server=p.call.mcp_server,
        tool=p.call.tool,
        tenant_id=p.caller_tenant_id,
        gate=gate,
        reason=reason,
        error_type=refusal.error_type,
        elapsed_ms=round(refusal.elapsed_ms, 2),
        **fields,
    )


def publish_call_refused(
    event_bus: Any,
    call: CallSpec,
    elapsed_ms: float,
    identity: IdentityContext | None,
    *,
    gate: str | None = None,
    reason: str | None = None,
    l7: L7Decision | None = None,
    route_backend: str | None = None,
    observed_peer_spki: str | None = None,
    correlation_id: str | None = None,
) -> str:
    """Publish the one `ToolCallRefused` audit exports for a refused call (#1582). Never raises.

    Called where the refusal is logged, from the same bounded decision: a gate's
    name and reason from `_gate_decision`, or the L7 verdict from `_l7_decision`.
    Nothing here reads the refusal's message, which carries text the gate was
    handed (an approver's reason, a validator's), so no free text reaches the
    record. A publish that fails is logged, and the call is still refused.

    Returns the event's id, which the caller is told (ADR-029 s12.2). An event
    that could not be built still has an id to return, naming no record.
    """
    event_id = str(uuid.uuid4())
    try:
        event = ToolCallRefused(
            mcp_server_id=call.mcp_server,
            tool_name=call.tool,
            correlation_id=correlation_id or call.call_id,
            identity_context=identity.to_dict() if identity is not None else None,
            gate=gate,
            gate_reason=reason,
            l7_verdict=l7.verdict if l7 is not None else None,
            l7_mode=l7.mode if l7 is not None else None,
            l7_rule_kind=l7.rule_kind if l7 is not None else None,
            l7_policy_id=l7.policy_id if l7 is not None else None,
            elapsed_ms=round(elapsed_ms, 2),
            route_backend=route_backend,
            observed_peer_spki=observed_peer_spki,
        )
        event_id = event.event_id
        event_bus.publish(event)
    except Exception as e:  # noqa: BLE001 -- fault barrier: the refusal stands whether or not its record is written
        logger.warning("tool_call_refused_not_published", call_id=call.call_id, error_type=type(e).__name__)
    return event_id


def _publish_gate_refusal(p: _CallPipeline, gate: str, refusal: CallResult) -> None:
    """Publish `ToolCallRefused` for a gate that said `deny`; a gate that broke (`error`) is no refusal.

    A refusal of a tool its caller may see is then shaped for that caller, with
    the event's id (ADR-029 s12).
    """
    outcome, reason, _revision = _gate_decision(p, refusal)
    if outcome == Gate.DENY:
        event_id = publish_call_refused(
            p.ctx.event_bus,
            p.call,
            refusal.elapsed_ms,
            get_identity_context(),
            gate=gate,
            reason=reason,
            route_backend=p.route_backend,
            observed_peer_spki=p.observed_peer_spki,
        )
        if disposition(gate, reason) == Disposition.SHAPED:
            shape = shape_refusal(
                gate, reason, server=p.call.mcp_server, event_id=event_id, retry_after_s=refusal.retry_after_s
            )
            # The first line is bounded; the gate's own message stays below it (ADR-029 s12.2).
            refusal.error = f"{shape.text}\n{refusal.error}"
            refusal.refusal_meta = shape.meta


def _report_gate_refusal(p: _CallPipeline, gate: str, refusal: CallResult) -> None:
    """Log and audit a refusal by *gate*, in `_run_gates` or after it, from one `_gate_decision` (#1629)."""
    _log_gate_outcome(p, gate, refusal)
    _publish_gate_refusal(p, gate, refusal)


def _observe_gate(name: str, p: _CallPipeline, refusal: CallResult | None) -> None:
    """Record what gate *name* decided, from its own note or its result (#1285). Never raises.

    Reads the verdict the gate already returned; it evaluates nothing, so a
    telemetry failure cannot change a decision.
    """
    try:
        outcome, reason, revision = _gate_decision(p, refusal)
        record_gate_decision(name, outcome, reason, revision, refused=refusal is not None)
    except Exception:  # noqa: BLE001 -- fault barrier: telemetry must not break a gate
        logger.debug("gate_observation_failed", gate=name)


def _observe_call(result: CallResult, *, refused_by_gate: bool) -> None:
    """Set the call's `hangar.call.outcome` from its result (#1285). Never raises."""
    try:
        error_type = result.error_type or ""
        if result.success:
            outcome = Gate.ALLOW
        elif error_type in _GATE_ERRORS or result.l7_evaluator_failed:
            # An L7 refusal of arguments it could not inspect: the verdict is a
            # denial, but the evaluator broke (#1295, ADR-029 s5).
            outcome = Gate.ERROR
        elif refused_by_gate or error_type in _REFUSED_AT_DISPATCH:
            outcome = Gate.DENY
        else:
            outcome = Gate.ERROR
        record_call_outcome(outcome)
    except Exception:  # noqa: BLE001 -- fault barrier: telemetry must not break a call
        logger.debug("call_observation_failed")


def format_result_dict(result: CallResult) -> dict[str, Any]:
    """Format a CallResult into a response dictionary.

    Args:
        result: The call result to format.

    Returns:
        Dictionary suitable for JSON serialization.
    """
    d: dict[str, Any] = {
        "index": result.index,
        "call_id": result.call_id,
        "success": result.success,
        "result": result.result,
        "error": result.error,
        "error_type": result.error_type,
        "elapsed_ms": round(result.elapsed_ms, 2),
    }

    if result.truncated:
        d["truncated"] = True
        d["truncated_reason"] = result.truncated_reason
        d["original_size_bytes"] = result.original_size_bytes

    if result.continuation_id:
        d["continuation_id"] = result.continuation_id

    if result.retry_metadata:
        d["retry_metadata"] = result.retry_metadata.to_dict()

    if result.upstream_result is not None:
        # As the upstream sent it (#1900), but for a state this path cannot send back (#2429).
        asks = is_input_required(result.upstream_result)
        d["upstream_result"] = {k: v for k, v in result.upstream_result.items() if not (asks and k == "requestState")}

    if result.refusal_meta is not None:
        d["_meta"] = result.refusal_meta

    return d


#: The order the gates run in. This IS the precedence contract -- which gate
#: answers decides what the caller does next, so reordering two lines here
#: changes behaviour. tests/unit/test_batch_gate_precedence.py pins it by
#: arranging pairs to fail at once and asserting which one wins.
_GATES = (
    BatchExecutor._gate_cancelled_before_execution,
    BatchExecutor._gate_global_timeout,
    BatchExecutor._gate_resolve_target,
    BatchExecutor._gate_tool_access,
    BatchExecutor._gate_withdrawal,
    BatchExecutor._gate_definition,
    BatchExecutor._gate_digest_pin,
    BatchExecutor._gate_header_exposure,
    BatchExecutor._gate_circuit_breaker,
    BatchExecutor._gate_validators,
    BatchExecutor._gate_tenant_budget,
    BatchExecutor._gate_approval,
    BatchExecutor._gate_cold_start,
    BatchExecutor._gate_deferred_definition,
    BatchExecutor._gate_deferred_digest_pin,
    BatchExecutor._gate_deferred_header_exposure,
    BatchExecutor._gate_cancelled_after_cold_start,
)
