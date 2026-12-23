"""A tool access policy set or cleared on one replica applies on every replica (#2172, #2178).

`ToolAccessPolicySet` carries the two lists and not the approval fields, so as in
the fleet projection the event is the notification and the row is the content.
The handler stores the policy before it publishes, and each peer reads the row
back and applies it as the startup replay does. A group's policy is keyed by the
group's id, so a member a peer's change just added is governed by it as soon as
both have arrived, in either order.

A projection: every replica needs it, and it publishes nothing. Idempotent, as
the tail requires: applying one row twice is applying it once. This replica's
own events are skipped, because the handler applied the policy before publishing.

A clear is read the same way: no row means the scope holds what a restart puts
there, the file's policy when the file declares one. Either event with no row
behind it is a clear, so a set and a clear arriving in either order settle on
the row.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from mcp_hangar.domain.events import DomainEvent, ToolAccessPolicyCleared, ToolAccessPolicySet
from mcp_hangar.domain.events.producer import current_instance_id
from mcp_hangar.domain.services.tool_access_resolver import ToolAccessResolver, get_tool_access_resolver
from mcp_hangar.domain.value_objects.tool_access_policy import ToolAccessPolicy
from mcp_hangar.logging_config import get_logger

logger = get_logger(__name__)


#: The scopes whose target is one server, so a row can name the server it was written for (#2331):
#: a server's own, and a group member's, which is a server (#2337).
_SERVER_SCOPES = ("provider", "mcp_server", "member")


def bound_server_id(scope: str, target_id: str) -> str | None:
    """The id of the server a row of *scope*/*target_id* is written for, or None for a group's row (#2337).

    A member's target is ``group_id:member_id``, and a member is the server of
    its id. A group has no upstream, so its row names no server.
    """
    if scope == "member":
        _, _, member_id = target_id.partition(":")
        return member_id or target_id
    return target_id if scope in _SERVER_SCOPES else None


def server_stamp(mcp_server: Any) -> str:
    """The server a stored row of its scope is bound to (#2331).

    Its upstream (`McpServer.upstream_identity`): the same across restarts,
    replicas and edits that keep the upstream, and different when another
    upstream takes the id.
    """
    return f"upstream:{mcp_server.upstream_identity()}"


def current_server_stamp(mcp_server_id: str) -> str | None:
    """The stamp of whichever server holds *mcp_server_id* now, or None: what a REST write is stamped with."""
    from mcp_hangar.server.state import get_runtime, get_runtime_mcp_servers

    mcp_server = get_runtime().repository.get(mcp_server_id)
    if mcp_server is None:
        mcp_server = get_runtime_mcp_servers().get_mcp_server(mcp_server_id)
    return None if mcp_server is None else server_stamp(mcp_server)


def declared_server_stamp(mcp_server_id: str, servers: Mapping[str, Any] | None = None) -> str | None:
    """The stamp of the server the file declares under *mcp_server_id*, or None when it declares none.

    A row is checked only against a server the file declares, whose policy the
    file then supplies. A server made over REST, hot-loaded or discovered keeps
    its row as before. *servers* are the ones a reload is putting in force.
    """
    if servers is not None:
        mcp_server = servers.get(mcp_server_id)
    else:
        from mcp_hangar.server.config import declared_server

        mcp_server = declared_server(mcp_server_id)
    return None if mcp_server is None else server_stamp(mcp_server)


def declared_row_stamp(scope: str, target_id: str, servers: Mapping[str, Any] | None = None) -> str | None:
    """The stamp a row of *scope*/*target_id* must carry to apply to what the file declares, or None (#2337)."""
    mcp_server_id = bound_server_id(scope, target_id)
    return None if mcp_server_id is None else declared_server_stamp(mcp_server_id, servers)


def _lifted_patterns(declared: ToolAccessPolicy, row: ToolAccessPolicy) -> list[str]:
    """The deny and approval patterns the file declares that *row* does not."""
    return sorted(
        (set(declared.deny_list) - set(row.deny_list)) | (set(declared.approval_list) - set(row.approval_list))
    )


def apply_stored_policy(
    resolver: ToolAccessResolver,
    scope: str,
    target_id: str,
    stored: ToolAccessPolicy,
    *,
    stamp: str | None = None,
    stamp_now: str | None = None,
    superseded: bool = False,
) -> None:
    """Enforce a stored policy, keeping the approval gate of an older row that cannot carry one (#915).

    A row of a server's scope governs only the server it was written for
    (#2331): *stamp* names that server, *stamp_now* the one the file declares
    under the id now.
    A row written for another server is skipped, and the scope holds what it
    would with no row. A row that names no server, written before rows were
    stamped or for an id no server held, may only narrow what the file
    declares for the id. So may a group's row, which names no server (#2337).

    A *superseded* row is an earlier server's: a new one was created over REST
    under its id since (#2237). It is skipped where the file declares no server
    under the id. Where the file does, *stamp* decides as above.
    """
    declared = resolver.declared_policy(scope, target_id)
    if scope in _SERVER_SCOPES and stamp is not None and stamp_now is not None and stamp != stamp_now:
        resolver.clear_stored_policy(scope, target_id)
        logger.warning(
            "tap_stored_policy_skipped_for_another_server",
            scope=scope,
            target_id=target_id,
            detail="the row was written for an earlier server under this id and stays stored for a replica running it",
        )
        return
    if superseded and scope in _SERVER_SCOPES and stamp_now is None:
        resolver.clear_stored_policy(scope, target_id)
        logger.info("tap_stored_policy_skipped_as_superseded", scope=scope, target_id=target_id)
        return
    if stamp is None and declared is not None:
        # The merge keeps the file's approval list, so nothing is carried after it.
        resolver.set_stored_policy(scope, target_id, ToolAccessPolicy.merge(declared, stored))
        if scope not in _SERVER_SCOPES:
            kept = _lifted_patterns(declared, stored)
            widens_allow = bool(declared.allow_list) and not set(stored.allow_list) <= set(declared.allow_list)
            if kept or widens_allow:
                logger.warning(
                    "tap_stored_group_policy_narrowed",
                    scope=scope,
                    target_id=target_id,
                    kept_patterns=kept,
                    kept_allow_list=widens_allow,
                    detail="a group's row only narrows the policy the file declares for the group",
                    hint="widen the group's policy in the configuration file",
                )
            return
        logger.warning(
            "tap_stored_policy_unstamped_narrowed",
            scope=scope,
            target_id=target_id,
            detail="the row names no server, so it only narrows the policy the file declares",
            hint="set the policy again over REST, or clear it",
        )
        return
    policy = stored
    if not stored.approval_list:
        in_force = resolver.get_configured_policy(scope, target_id)
        if in_force is not None and in_force.approval_list:
            policy = ToolAccessPolicy.with_access_lists(stored.allow_list, stored.deny_list, carrying_from=in_force)
            logger.info(
                "tap_replay_carried_approval_gate",
                scope=scope,
                target_id=target_id,
                reason="stored_row_predates_approval_columns",
            )
    if declared is not None:
        lifted = _lifted_patterns(declared, policy)
        if lifted:
            logger.warning(
                "tap_stored_policy_lifts_declared_patterns", scope=scope, target_id=target_id, patterns=lifted
            )
    resolver.set_stored_policy(scope, target_id, policy)


class ToolAccessPolicyProjection:
    """Applies a peer's stored tool access policy, or its clearing, to this replica's resolver."""

    def __init__(self, tap_store: Any, instance_id: str | None = None) -> None:
        """Bind to the policy store the replicas share, as this replica or this process."""
        self._tap_store = tap_store
        self._instance_id = instance_id or current_instance_id()

    def handle(self, event: DomainEvent) -> None:
        """Read back the policy a peer stored or cleared and enforce it here."""
        if not isinstance(event, (ToolAccessPolicySet, ToolAccessPolicyCleared)):
            return
        if event.produced_by == self._instance_id:
            return
        try:
            stored = self._tap_store.get_policy(event.scope, event.target_id)
            stamp = self._tap_store.get_server_stamp(event.scope, event.target_id) if stored is not None else None
            superseded = stored is not None and self._tap_store.is_superseded(event.scope, event.target_id)
        except Exception as error:  # noqa: BLE001 -- fault-barrier: one unreadable row must not stall the tail
            logger.warning(
                "tool_access_policy_row_unreadable",
                scope=event.scope,
                target_id=event.target_id,
                error=str(error),
                detail="a peer changed the policy but the row could not be read; the local policy is unchanged",
            )
            return
        resolver = get_tool_access_resolver()
        if stored is None:
            # Cleared, by this event or since: the scope falls back as a restart would (#2178).
            if resolver.clear_stored_policy(event.scope, event.target_id):
                logger.info("tool_access_policy_cleared_applied", scope=event.scope, target_id=event.target_id)
            return
        apply_stored_policy(
            resolver,
            event.scope,
            event.target_id,
            stored,
            stamp=stamp,
            stamp_now=declared_row_stamp(event.scope, event.target_id),
            superseded=superseded,
        )
        logger.info("tool_access_policy_applied", scope=event.scope, target_id=event.target_id)
