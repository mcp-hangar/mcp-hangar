"""An upstream's ``InputRequiredResult`` relayed to a front-door caller, and its retry back (SEP-2322, #2313).

The caller is handed the upstream's ``requestState`` inside an envelope naming
the issuing server (for a group, the member), the caller's tenant and
principal. The SDK's ``RequestStateBoundary``, which ``MCPServer`` installs,
seals it (AES-GCM, bound to tool name and arguments) and verifies it on the
retry, so a retry reaches its issuer, for its caller, or nothing; every
mismatch is the boundary's frozen ``-32602``. Without a boundary nothing is
relayed and every state is refused. The key is per process: a retry on another
replica, or after a restart, is refused. A state is not single-use within its TTL.

A ``tools/call`` retry passes every gate again (access, withdrawal, pins,
digest, approval). No argument-level control reads ``inputResponses`` yet
(#2342), so a call carrying them is refused before dispatch where an L7 egress
policy, in either mode, governs a server it may reach. A 2025-11-25 caller,
whose revision has no ``InputRequiredResult``, gets an error that says so
(decision on #2313).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, cast

from mcp_hangar._sdk_compat import INVALID_PARAMS, is_modern_protocol_version, make_mcp_error

from ..context import get_identity_context
from ..negotiation import read_protocol_negotiation

#: The SDK boundary's frozen refusal: one text for every reason.
REFUSED = "Invalid or expired requestState"

#: The client capabilities an upstream's input requests need.
INPUT_CAPABILITIES = ("sampling", "elicitation", "roots")

#: The log reason, and the text, of a tool call refused because its upstream
#: asked for input a 2025-11-25 caller cannot be handed (#2313).
UNSUPPORTED = "input_required_unsupported"
UNSUPPORTED_TEXT = (
    "The upstream needs input from the client to answer this call, and protocol revision 2025-11-25 "
    "cannot carry that request through this gateway. Call it with protocol revision 2026-07-28."
)

#: The log reason, and the text, of a retry refused because an L7 egress policy
#: governs a server it may reach and no L7 rule reads ``inputResponses`` yet.
UNINSPECTED = "input_responses_uninspected"
UNINSPECTED_TEXT = (
    "This tool is governed by an egress policy that does not inspect inputResponses yet, "
    "so a call that carries them is refused and did not reach the upstream."
)

_ENVELOPE = "io.mcp-hangar/requestState"
_VERSION = 1


def boundary_installed(low: Any) -> bool:
    """Whether the SDK seals and verifies ``requestState`` on this server."""
    from mcp.server.request_state import RequestStateBoundary

    return any(isinstance(m, RequestStateBoundary) for m in getattr(low, "middleware", None) or ())


def relays_to(mcp_ctx: Any, low: Any) -> bool:
    """Whether this caller is handed an upstream's ``InputRequiredResult``: it speaks 2026-07-28, sealed."""
    return is_modern_protocol_version(getattr(mcp_ctx, "protocol_version", None)) and boundary_installed(low)


def _wire_params(mcp_ctx: Any) -> Mapping[str, Any]:
    """The request's params as the boundary left them: the wire form, ``requestState`` verified."""
    params = getattr(mcp_ctx, "params", None)
    return params if isinstance(params, Mapping) else {}


def input_capabilities(mcp_ctx: Any) -> dict[str, Any]:
    """The input capabilities the caller declared, to be declared upstream as its own."""
    meta = _wire_params(mcp_ctx).get("_meta")
    declared = read_protocol_negotiation(meta if isinstance(meta, Mapping) else None).capabilities
    return {key: declared[key] for key in INPUT_CAPABILITIES if key in declared}


def _caller() -> list[str | None]:
    identity = get_identity_context()
    caller = identity.caller if identity is not None else None
    if caller is None:
        return [None, None]
    return [caller.tenant_id, caller.user_id or caller.agent_id]


def _refused() -> Exception:
    return cast(Exception, make_mcp_error(INVALID_PARAMS, REFUSED))


def retry_input(mcp_ctx: Any, low: Any) -> tuple[dict[str, Any] | None, str | None]:
    """What a retry sends upstream, and the server whose state it carries.

    ``(None, None)`` for a call that is no retry. A retry without a state goes
    where any call goes, with its answers as sent. One with a state is refused
    unless the boundary verified it and its envelope names this caller. An
    explicit ``inputResponses`` that is not a JSON object (including ``null``,
    which the SDK's optional model field accepts as ``None``) is refused
    ``-32602`` before the call reaches the executor or upstream (#2356).
    """
    params = _wire_params(mcp_ctx)
    if "inputResponses" in params:
        answers = params["inputResponses"]
        if not isinstance(answers, Mapping):
            raise cast(Exception, make_mcp_error(INVALID_PARAMS, "Invalid inputResponses: expected an object"))
    else:
        answers = None
    state = params.get("requestState")
    if state is None:
        return ({"inputResponses": answers} if answers is not None else None), None
    if not boundary_installed(low):
        raise _refused()
    try:
        envelope = json.loads(state)
        kind, version, server = envelope["k"], envelope["v"], envelope["u"]
        tenant, principal, upstream_state = envelope["t"], envelope["p"], envelope["s"]
    except (TypeError, ValueError, KeyError):
        raise _refused() from None
    if kind != _ENVELOPE or version != _VERSION or [tenant, principal] != _caller():
        raise _refused()
    if not isinstance(server, str) or not isinstance(upstream_state, str):
        raise _refused()
    forwarded = {"requestState": upstream_state}
    if answers is not None:
        forwarded["inputResponses"] = answers
    return forwarded, server


def pinned_member(server: str | None, target: str, group: Any) -> str | None:
    """The member of group *target* a retry must reach, or None; refused unless *target* routes to *server*."""
    if server is None or server == target:
        return None
    if group is None or group.get_member(server) is None:
        raise _refused()
    return server


def relayed(result: dict[str, Any], served_by: str) -> Any:
    """*result* as the caller's ``InputRequiredResult``, its state in the envelope; else *result* unchanged."""
    from mcp_types import InputRequiredResult
    from mcp_types.methods import is_input_required
    from pydantic import ValidationError

    if not is_input_required(result):
        return result
    state = result.get("requestState")
    if state is not None and not isinstance(state, str):
        return result
    answer = result
    if state is not None:
        tenant, principal = _caller()
        envelope = {"k": _ENVELOPE, "v": _VERSION, "u": served_by, "t": tenant, "p": principal, "s": state}
        answer = {**result, "requestState": json.dumps(envelope, separators=(",", ":"))}
    try:
        return InputRequiredResult.model_validate(answer)
    except ValidationError:
        return result


def carries_answers(upstream_input: dict[str, Any] | None) -> bool:
    """Whether a call carries ``inputResponses`` to the upstream."""
    return bool(upstream_input) and "inputResponses" in (upstream_input or {})


def answers_uninspected(target: Any, group: Any, pinned: str | None) -> bool:
    """Whether the pinned member, else any member of *group*, else *target* has an L7 egress policy."""
    if group is not None:
        servers = [m.mcp_server for m in group.members if pinned is None or m.mcp_server.id.value == pinned]
    else:
        servers = [target]
    return any(getattr(server, "l7_policy", None) is not None for server in servers)
