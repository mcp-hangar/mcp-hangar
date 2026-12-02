"""Front-door proxy for an upstream's prompts (#1024, split from #889).

Carries ``prompts/list`` and ``prompts/get`` through the gateway in
``front_door`` mode, the way the flat tool projection carries tools:

* ``prompts/list`` aggregates per tenant across the tenant's OWN projected
  upstreams -- the logical servers that appear in its flat tool map. Another
  tenant's upstreams are never consulted, so another tenant's prompts are
  never served.
* Naming follows the tool convention (``_build_flat_map``): the flat name is
  the bare prompt name, and a name collision across two different logical
  servers drops BOTH entries with a warning -- an ambiguously-routed
  ``prompts/get`` could fetch from the wrong backend. Members of one group
  are one logical server (#857), so they never collide with each other.
* ``prompts/get`` resolves the flat name to the owning upstream and forwards
  via the thin ``relay_request`` transport (no cold start), mirroring
  :mod:`resource_link_read_through`. An unknown name answers a generic
  not-found without leaking whether it exists for someone else.
* ``completion/complete`` for a ``ref/prompt`` resolves through the same map
  and forwards to the same upstream (#1026). Registering it is what advertises
  the ``completions`` capability at all -- nothing registered a handler before,
  so the gateway answered method-not-found while an upstream (the reference
  server among them) had argument completions to offer. ``ref/resource`` is not
  served: a projected ``hangar://`` URI is a gateway name no upstream would
  recognise, so it answers like an unknown reference.

Governed since #1028: every prompt goes through ``is_governed_allowed`` with
``kind="prompt"`` -- the same resolver, withdrawal overlays and front-door
fail-closed branch the tools surface uses, keyed ``(mcp_server, kind, name)``.
Because ``prompts/get`` rebuilds the map, the filter is the list projection and
the fetch-time re-check at once, and a denied prompt answers exactly like one
that does not exist.

Registration must run AFTER ``withdraw_unserved_capabilities``: that pass pops
the prompt handlers nothing serves, and registering real handlers afterwards is
exactly what brings the ``prompts`` capability back (#888, "derived, not
inverted").
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from mcp_types import INTERNAL_ERROR

from mcp_hangar._sdk_compat import INVALID_PARAMS, lowlevel_server, make_mcp_error

logger = logging.getLogger(__name__)

#: JSON-RPC method-not-found, as an upstream reports "I do not do completions".
METHOD_NOT_FOUND = -32601

#: Where :func:`_relay` names the server that answered, beside the JSON-RPC response.
_SERVED_BY = "hangar_served_by"


def _completion_target(tenant_id: str | None, ref: Any) -> str | None:
    """The upstream that owns the prompt *ref* names, for this tenant.

    ``None`` for anything this tenant cannot complete: an unknown or denied
    prompt, and any reference that is not ``ref/prompt`` -- ``ref/resource``
    completion is not served here, because a projected ``hangar://`` URI is a
    gateway name the upstream would not recognise (#1027 territory, not this).

    Resolved from the same map ``prompts/get`` uses, rebuilt per request, so a
    prompt that has since been denied stops completing at the same moment it
    stops being fetchable.
    """
    if getattr(ref, "type", None) != "ref/prompt":
        return None
    name = getattr(ref, "name", None)
    if not isinstance(name, str):
        return None
    owner = _build_prompt_map(tenant_id).get(name)
    return owner[0] if owner is not None else None


def _completion_params(params: Any) -> dict[str, Any]:
    """The ``completion/complete`` params to forward, rebuilt rather than copied.

    The caller's ``_meta`` is deliberately not among them: it carries the
    caller's own envelope (progress token, trace state), which the relay mints
    for itself. The flat prompt name IS the upstream's own name (#1024), so the
    reference passes through as it arrived.
    """
    forwarded = {
        "ref": params.ref.model_dump(by_alias=True, exclude_none=True, mode="json"),
        "argument": params.argument.model_dump(by_alias=True, exclude_none=True, mode="json"),
    }
    if params.context is not None:
        forwarded["context"] = params.context.model_dump(by_alias=True, exclude_none=True, mode="json")
    return forwarded


def _upstream_ids(tenant_id: str | None) -> list[str]:
    """The logical upstream ids this tenant's flat tool map projects.

    The tenant's "own upstreams" are exactly the servers its tool projection
    resolves to -- the same policy- and withdrawal-filtered set the flat tool
    surface serves, with group members collapsed to their group (#857).

    ponytail: an upstream with prompts but zero visible tools for this tenant
    is invisible here; give prompts their own projection when that case is real.
    """
    from .flat_tool_projection import _build_governed_map, _member_to_group

    group_of = _member_to_group()
    return list(
        dict.fromkeys(group_of.get(server, server) for server, _tool in _build_governed_map(tenant_id).values())
    )


#: The relayed methods that list: answered by a member a call may be routed
#: to, without selecting one (#1784).
_LISTINGS = frozenset({"prompts/list", "resources/list", "resources/templates/list"})


def _caller_tenant() -> str | None:
    from ..context import get_identity_context

    identity = get_identity_context()
    return identity.caller.tenant_id if identity is not None else None


def _member_answering(group: Any, method: str, pinned: str | None = None) -> Any:
    """The member of *group* that answers *method* for the caller, chosen as a call chooses it (#1784).

    A listing is answered by a member a call for this tenant may be routed to
    that is already running: nothing is selected, so the strategy does not
    advance and no member is started for a listing (decision 1 on #1763), and
    any such member will do, since the listing's decision holds for each of
    them. A fetch is a call: it selects a member as a tool call does, for this
    tenant, so the member that answers is one the decision was made on.
    """
    from ..domain.value_objects.mcp_server import McpServerState

    tenant_id = _caller_tenant()
    if pinned is not None:
        # A SEP-2322 retry: the member that issued its state, or none (#2313).
        return next((m for m in group.route_candidates(tenant_id) if m.id.value == pinned), None)
    if method in _LISTINGS:
        running = (m for m in group.route_candidates(tenant_id) if m.state_snapshot is McpServerState.READY)
        return next(running, None)
    return group.select_member_for(tenant_id)


def _relay(mcp_server_id: str, method: str, params: dict[str, Any], pinned: str | None = None) -> dict[str, Any]:
    """Forward a prompt request to the owning upstream (a group via a member, *pinned* if set); name who answered."""
    from ..server.context import get_context

    ctx = get_context()
    server = ctx.get_mcp_server(mcp_server_id)
    if server is None:
        group = ctx.get_group(mcp_server_id)
        server = _member_answering(group, method, pinned) if group else None
    if server is None:
        return {"error": {"code": INVALID_PARAMS, "message": "upstream unavailable"}}
    return {**server.relay_request(method, params), _SERVED_BY: server.id.value}


def _build_prompt_map(tenant_id: str | None) -> dict[str, tuple[str, dict[str, Any]]]:
    """Build flat_name -> (owning logical server, prompt definition) for *tenant_id*.

    Aggregated live from the tenant's upstreams; an upstream that fails to
    answer (not live, no prompts capability) contributes nothing rather than
    failing the whole list.

    ponytail: sequential per-request relay to every upstream, no cache; add a
    prompt projection (discovery-time, like tools) if list latency matters.
    """
    from functools import partial

    from ..domain.services.governance_overlays import read_as_one_set
    from .flat_tool_projection import is_governed_allowed

    flat: dict[str, tuple[str, dict[str, Any]]] = {}
    collisions: set[str] = set()

    for server_id in _upstream_ids(tenant_id):
        try:
            response = _relay(server_id, "prompts/list", {})
        except Exception:  # noqa: BLE001 -- one dead upstream must not empty the list
            logger.debug("prompt_list_relay_failed mcp_server=%s", server_id, exc_info=True)
            continue
        prompts = (response.get("result") or {}).get("prompts")
        if not isinstance(prompts, list):
            continue
        for prompt in prompts:
            if not (isinstance(prompt, dict) and isinstance(prompt.get("name"), str)):
                continue
            name = prompt["name"]
            # Governance (#1028): a prompt denied or withdrawn for this tenant
            # is dropped here, which is both the list filter and -- because
            # `prompts/get` rebuilds this map -- the fetch-time re-check. Made
            # against one configuration's overlays, never a mix of two (#1431).
            if not read_as_one_set(partial(is_governed_allowed, server_id, name, kind="prompt", tenant_id=tenant_id)):
                continue
            if name in collisions:
                continue
            if name in flat:
                existing_server, _ = flat[name]
                if existing_server == server_id:
                    continue  # duplicate within one logical server: keep the first
                flat.pop(name)
                collisions.add(name)
                logger.warning(
                    "flat_prompt_name_collision flat_name=%s server_a=%s server_b=%s",
                    name,
                    existing_server,
                    server_id,
                )
                continue
            flat[name] = (server_id, prompt)

    return flat


def maybe_register_prompt_proxy(mcp: Any) -> bool:
    """Install the prompts proxy in ``front_door`` mode on the SDK v2 surface.

    Returns whether the handlers were installed. Must run after
    ``withdraw_unserved_capabilities`` -- see module docstring.
    """
    from ..domain.services.tool_access_resolver import is_front_door

    if not is_front_door():
        return False

    low = lowlevel_server(mcp)
    if hasattr(low, "list_tools"):  # SDK v1 surface: no prompt proxy
        return False

    from mcp_types import (
        CompleteRequestParams,
        CompleteResult,
        GetPromptRequestParams,
        GetPromptResult,
        ListPromptsResult,
        PaginatedRequestParams,
    )
    from mcp_types.methods import is_input_required

    from ..context import caller_input_capabilities_var, get_identity_context

    # Every handler below reaches an upstream for the caller, so each refuses a
    # suspended session first (GHSA-fhwh-fmq2-7m5c). Lazily, like the rest.
    from ..server.session_guard import refuse_request_if_session_suspended
    from . import input_required_relay as mrtr
    from .asgi import bind_caller_identity, release_caller_identity
    from .flat_tool_projection import projected_list_cache_hints
    from .resource_link_read_through import project_result_uris

    def _group(server_id: str) -> Any:
        from ..server.context import get_context

        return get_context().get_group(server_id)

    def _tenant() -> str | None:
        identity = get_identity_context()
        return identity.caller.tenant_id if identity is not None else None

    async def _list(ctx: Any, params: Any) -> Any:
        token = bind_caller_identity(ctx)
        try:
            refuse_request_if_session_suspended("prompt", ctx)
            tenant_id = _tenant()
            prompt_map = await asyncio.to_thread(_build_prompt_map, tenant_id)
            return ListPromptsResult.model_validate(
                {
                    "prompts": [prompt for _server, prompt in prompt_map.values()],
                    **projected_list_cache_hints(),
                }
            )
        finally:
            release_caller_identity(token)

    async def _get(ctx: Any, params: Any) -> Any:
        token = bind_caller_identity(ctx)
        try:
            refuse_request_if_session_suspended("prompt", ctx)
            name = params.name
            tenant_id = _tenant()
            # Rebuilt per request, same TOCTOU stance as the flat tool call:
            # what was shown is fetchable, what was not stays unknown.
            prompt_map = await asyncio.to_thread(_build_prompt_map, tenant_id)
            if name not in prompt_map:
                raise make_mcp_error(INVALID_PARAMS, f"Unknown prompt: {name}")
            server_id, _prompt = prompt_map[name]
            # A SEP-2322 retry reaches its issuer, for its caller, or nowhere (#2313).
            upstream_input, issuer = mrtr.retry_input(ctx, low)
            pinned = mrtr.pinned_member(issuer, server_id, _group(server_id)) if issuer else None
            relaying = mrtr.relays_to(ctx, low)
            caps = caller_input_capabilities_var.set(mrtr.input_capabilities(ctx) if relaying else None)
            try:
                # The pin only when there is one, so `_relay` keeps its three-argument call.
                relay_params = {**(upstream_input or {}), "name": name, "arguments": params.arguments or {}}
                response = await asyncio.to_thread(
                    _relay, server_id, "prompts/get", relay_params, *((pinned,) if pinned else ())
                )
            finally:
                caller_input_capabilities_var.reset(caps)
            if "error" in response:
                error = response["error"]
                raise make_mcp_error(error.get("code", INVALID_PARAMS), error.get("message", "prompt error"))
            result = response.get("result") or {}
            # A prompt message may embed a resource_link too: same front-door
            # URI rewrite as a tool result, or the client gets a URI the
            # gateway cannot resolve (#1025).
            project_result_uris(tenant_id, server_id, result)
            if is_input_required(result):
                if not relaying:
                    # 2025-11-25 has no InputRequiredResult (#2313's recorded decision).
                    raise make_mcp_error(INTERNAL_ERROR, mrtr.UNSUPPORTED_TEXT)
                return mrtr.relayed(dict(result), response.get(_SERVED_BY) or server_id)
            return GetPromptResult.model_validate(result)
        finally:
            release_caller_identity(token)

    async def _complete(ctx: Any, params: Any) -> Any:
        """Complete a prompt argument against the upstream that owns the prompt (#1026)."""
        token = bind_caller_identity(ctx)
        try:
            refuse_request_if_session_suspended("completion", ctx)
            tenant_id = _tenant()
            server_id = await asyncio.to_thread(_completion_target, tenant_id, params.ref)
            if server_id is None:
                # One answer for "no such prompt", "not yours" and "not a
                # prompt reference": a client must not be able to tell them
                # apart, or the error becomes an existence oracle.
                raise make_mcp_error(INVALID_PARAMS, "Unknown completion reference")
            response = await asyncio.to_thread(_relay, server_id, "completion/complete", _completion_params(params))
            error = response.get("error")
            if error is not None:
                if error.get("code") == METHOD_NOT_FOUND:
                    # The prompt exists; this upstream just has no completions
                    # for it. An empty completion is the spec's answer to that.
                    return CompleteResult.model_validate({"completion": {"values": []}})
                raise make_mcp_error(error.get("code", INVALID_PARAMS), error.get("message", "completion error"))
            return CompleteResult.model_validate(response.get("result") or {})
        finally:
            release_caller_identity(token)

    low.add_request_handler("prompts/list", PaginatedRequestParams, _list)
    low.add_request_handler("prompts/get", GetPromptRequestParams, _get)
    # Registering this is what advertises `completions` at all -- the SDK
    # derives the capability from the handler, and nothing registered one
    # before, so the gateway answered method-not-found (#888, #1026).
    low.add_request_handler("completion/complete", CompleteRequestParams, _complete)
    logger.info("prompt_proxy_registered (topology_mode=front_door)")
    return True
