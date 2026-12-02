"""Shared MCP protocol context for the outbound path.

Near-leaf module, so both the domain startup handshake and the transport clients
can use these without crossing layer boundaries or risking an import cycle. The
two internal modules it does reach are themselves leaves: ``tasks_wire``, for the
Tasks extension id, and ``context`` (imported inside the one function that needs
it), for the request-scoped fact the outbound forwarding is derived from.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
from typing import Any

from .tasks_wire import EXTENSION_ID as TASKS_EXTENSION_ID

# MCP protocol version Hangar advertises to upstream MCP servers. Targets the
# 2026-07-28 revision; a legacy upstream downgrades in its initialize response.
SUPPORTED_PROTOCOL_VERSION = "2026-07-28"

# INBOUND server identity: the ``serverInfo.name`` Hangar reports to its own
# clients, on every surface that carries one (``initialize`` and the SEP-2575
# ``server/discover`` result). One constant because the two used to disagree --
# the never-called factory said "mcp-hangar" while the shipped ``serve --http``
# path said "mcp-registry", so a client saw a different server depending on
# which surface it asked (#560).
#
# It lived in ``fastmcp_server/config.py`` until #956 emptied that file of
# everything else. Its counterpart is directly below, which is where the old
# comment pointed anyway.
HANGAR_SERVER_NAME = "mcp-hangar"

# OUTBOUND client identity, and the counterpart to the INBOUND
# ``HANGAR_SERVER_NAME`` above that #560 unified. This said
# ``mcp-registry / 1.0.0`` -- a product name that has not existed for a long
# time, at a literal version that never moved off 1.0.0 while the gateway
# sending it was 2.5.2. It is what an upstream operator has in their logs when
# working out who is calling them, and it rides `_meta` on EVERY modern request
# (see ``inject_protocol_meta``), not only the handshake.
#
# Read from package metadata rather than restated, so it cannot drift again.
# Resolved once at import: the installed version does not change under a
# running process, and the same PackageNotFoundError fallback as
# ``mcp_hangar.__init__`` keeps a source checkout working.
HANGAR_CLIENT_NAME = "mcp-hangar"


def _package_version() -> str:
    try:
        return version("mcp-hangar")
    except PackageNotFoundError:  # pragma: no cover -- source checkout without an install
        return "0.0.0.dev"


# clientInfo Hangar presents to upstream servers.
HANGAR_CLIENT_INFO = {"name": HANGAR_CLIENT_NAME, "version": _package_version()}

# Reverse-DNS _meta keys per the MCP spec namespace (SEP-2575 stateless model).
_META_PROTOCOL_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
_META_CLIENT_INFO_KEY = "io.modelcontextprotocol/clientInfo"
# The spec key for client capabilities. It is `clientCapabilities`, NOT
# `capabilities`: the SDK's inbound ladder requires
# `_meta["io.modelcontextprotocol/clientCapabilities"]` on every modern request,
# and `io.modelcontextprotocol/capabilities` appears nowhere in `mcp_types`.
# Hangar read the latter, so `read_protocol_negotiation` returned empty
# capabilities for every well-formed request -- silently, because nothing
# consumed them until now.
_META_CLIENT_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"

# The key Hangar used to read. Kept only so a caller that copied the old
# (non-spec) spelling is still understood; the spec key wins.
_META_CAPABILITIES_KEY_LEGACY = "io.modelcontextprotocol/capabilities"

# The Tasks extension identifier, as declared under `clientCapabilities.extensions`,
# is `tasks_wire.EXTENSION_ID` and is imported above. It was restated here as well,
# so the wire contract had two definitions that nothing held in step (#1492).


def inject_protocol_meta(
    params: dict[str, Any], *, modern_envelope: bool = True, method: str | None = None
) -> dict[str, Any]:
    """Return ``params`` with Hangar's protocol context merged into ``params._meta``.

    A stateless upstream (SEP-2575) has no initialize handshake, so the protocol
    version + client info must travel in every request's ``_meta`` instead. This
    returns a new dict and does not mutate the caller's ``params``; existing
    ``_meta`` keys are preserved and caller-set protocol keys win (set-if-absent).

    ``modern_envelope=False`` omits those keys, and that is not an optimisation.
    From ``mcp==2.0.0`` the SDK enforces era separation: a connection that
    negotiated a legacy version at ``initialize`` rejects **every** subsequent
    request carrying the 2026-07-28 envelope with ``-32600`` ("this connection
    serves the handshake protocol era"). Hangar stamped the envelope
    unconditionally, so against any SDK-built legacy upstream discovery failed,
    the cold start never completed, and the batch timed out -- a hang rather than
    an error. The beta tolerated it; the stable release does not.

    Trace context is separate and always injected by the caller, so an upstream
    that ignores ``_meta`` is unaffected either way.

    Also forwards the **caller's** Tasks declaration, per request, when Hangar can
    honestly stand behind it -- see :func:`forwardable_client_capabilities`. That
    is what makes the governed relay reachable at all: SEP-2663 leaves
    augmentation to the upstream and gates it on the *caller* having declared the
    extension, so an upstream that follows the spec never mints a task for a
    client that declared nothing. Hangar is that client on the wire.

    *method* is the request's: the caller's input capabilities go only on a
    ``tools/call`` or ``prompts/get`` whose answer is relayed to it (#2313).
    """
    meta = dict(params.get("_meta") or {})
    if not modern_envelope:
        # `_meta` still has to EXIST: it is also the trace-context carrier, and
        # the caller injects into it immediately after this returns. Only the
        # protocol keys are withheld -- the era gate is about those, not about
        # `_meta` as such.
        return {**params, "_meta": meta}

    meta.setdefault(_META_PROTOCOL_VERSION_KEY, SUPPORTED_PROTOCOL_VERSION)
    meta.setdefault(_META_CLIENT_INFO_KEY, dict(HANGAR_CLIENT_INFO))

    # Always present, `{}` when Hangar declares nothing (#2009): the key is
    # required on every modern request, and a stateless upstream answers a
    # request without it -32602. Roots, sampling and elicitation are declared
    # only as the caller's own, where the caller is handed the upstream's
    # InputRequiredResult (#2313); Hangar answers no input request itself.
    meta.setdefault(
        _META_CLIENT_CAPABILITIES_KEY,
        {**(forwardable_client_capabilities() or {}), **_caller_input_capabilities(method)},
    )
    return {**params, "_meta": meta}


#: Whether the ADR-014 governed task relay is actually serving in this process.
#:
#: A boot-time fact, written once by the single seam that activates the relay
#: (``fastmcp_server.task_relay_wiring.enable_governed_task_relay``), so the two
#: cannot disagree. This module used to answer the question by importing
#: ``server.context`` and reading ``ctx.governed_task_store`` -- a leaf protocol
#: module reaching three layers up into delivery for application state.
_task_relay_wired = False


def set_task_relay_wired(wired: bool) -> None:
    """Record whether the governed task relay is serving. Called by the wiring seam."""
    global _task_relay_wired
    _task_relay_wired = wired


def is_task_relay_wired() -> bool:
    """Whether Hangar can honestly stand behind a forwarded Tasks declaration."""
    return _task_relay_wired


#: The requests whose answer the front door relays to the caller, input requests included (#2313).
_INPUT_RELAYED_METHODS = frozenset({"tools/call", "prompts/get"})


def _caller_input_capabilities(method: str | None) -> dict[str, Any]:
    """The caller's input capabilities (#2313), only on the request whose answer goes back to it, never a refresh."""
    if method not in _INPUT_RELAYED_METHODS:
        return {}
    from .context import caller_input_capabilities_var

    return dict(caller_input_capabilities_var.get() or {})


def forwardable_client_capabilities() -> dict[str, Any] | None:
    """The caller's declared capabilities Hangar may relay upstream, or ``None``.

    Deliberately **not** a passthrough of whatever the caller declared, and not a
    blanket claim either. Two conditions must both hold, and each excludes a
    concrete way of lying:

    * **The caller can poll a task.** It speaks a revision that has ``tasks/*``
      and it declared the Tasks extension. A connection-level claim would let an
      upstream mint a task for a client that never asked for one -- and that
      client is then answered ``-32021`` on ``tasks/get``, holding a handle it
      cannot use. Per-request tracking keeps the two ends consistent; SEP-2663
      provides exactly this opt-in for the purpose.
    * **Hangar's relay is actually wired.** With the kill-switch off there is no
      governed store and no ``tasks/*`` surface, so claiming the capability would
      promise governance that is not running.

    **One reading of the caller's negotiation, not two (#1492).** The first
    condition is ``caller_polls_tasks_var``: the fact the task relay's server
    middleware reads off the request context once, when it wraps the request, and
    binds for its duration. The same bound fact decides whether a task the
    upstream answers with may be handed to this caller, so what Hangar asks an
    upstream for and what Hangar can then hand over cannot disagree -- and a task
    is no longer solicited for a caller the relay seam would have to refuse.
    This used to re-read the caller's declaration out of the negotiation the
    executor parses from ``params._meta``, which is the SDK's parse of that same
    wire field, one frame later.

    A path the middleware never wrapped declares nothing, which is the same
    fail-closed direction the seam takes: that path is handed no task either.

    Fault-barriered: any failure yields ``None``, which degrades to the previous
    behaviour (declare nothing) rather than breaking an invoke.
    """
    try:
        from .context import caller_polls_tasks_var

        if not caller_polls_tasks_var.get():
            return None

        if not is_task_relay_wired():
            return None
    except Exception:  # noqa: BLE001 -- never break an invoke over a capability read
        return None

    return {"extensions": {TASKS_EXTENSION_ID: {}}}


#: JSON-RPC code for "the upstream rejected our transport session". Matches what
#: the SDK client reports for the same condition (`INVALID_REQUEST` +
#: "Session terminated"), so a caller already handling the SDK's shape handles
#: ours.
SESSION_TERMINATED_CODE = -32600

#: Machine-readable discriminator carried in that error's ``data``. Callers must
#: key on this rather than the message, which is prose. Lives here, in the leaf
#: protocol module, so the domain layer can recognise the condition without
#: importing a transport client.
SESSION_TERMINATED_REASON = "mcp_session_terminated"

#: JSON-RPC code a 2026-07-28 upstream answers a protocol version it does not
#: serve with, naming the ones it does in ``data.supported`` (SEP-2575).
UNSUPPORTED_PROTOCOL_VERSION_CODE = -32022
