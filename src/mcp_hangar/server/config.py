"""Configuration loading and mcp_server registration.

Uses ApplicationContext for dependency injection (DIP).

Configuration mutates the shared runtime repository and group registry during
startup so the rest of the server observes the same mcp_server state.
"""

import copy
import functools
import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar, cast

import yaml

from ..application.ports.config_loader import IConfigLoader, PreparedServers
from ..domain.contracts.persistence import StoredGroups, peer_key_name_conflicts
from ..domain.exceptions import ConfigurationError, ConfigurationUnavailableError
from ..domain.model import LoadBalancerStrategy, McpServer, McpServerGroup, McpServerMode
from ..domain.security.hot_load_trust import HotLoadTrust, parse_hot_load_trust, set_hot_load_trust
from ..domain.security.input_validator import validate_mcp_server_id
from ..domain.security.ssrf import TrustedNetwork, parse_trusted_networks, set_trusted_networks
from ..domain.services.governance_overlays import swapping
from ..domain.value_objects.capabilities import McpServerCapabilities
from ..domain.value_objects.config import MaxConsecutiveFailures
from ..domain.value_objects.mcp_server import RESERVED_MCP_SERVER_IDS, reserved_mcp_server_id_message
from ..domain.value_objects.peer_identity import PeerIdentity, max_connection_age
from ..domain.value_objects.tool_digest import (
    UNREADABLE_PIN_SHA256,
    DescriptionChanges,
    DigestEnforcement,
    DigestParts,
    ToolDigest,
)
from ..grpc_fork import operator_environ
from ..logging_config import get_logger
from ..metrics import remove_group_series
from ..response_limit import parse_max_response_bytes, resolve_max_response_bytes, set_default_max_response_bytes
from .bootstrap.group_circuit_metric import observe_group_circuit
from .config_schema import ConfigSchemaError, strict_mode, validate_config
from .state import GROUPS, get_group_rebalance_saga, get_runtime
from .tools.batch.concurrency import DEFAULT_GLOBAL_CONCURRENCY, DEFAULT_PROVIDER_CONCURRENCY, get_concurrency_manager
from .tools.batch.tenant_admission import TenantLimits, configure_tenant_limits, parse_tenant_limits

if TYPE_CHECKING:
    from ..application.read_models.tool_projection import ToolProjectionRegistry
    from ..domain.policies.header_exposure import HeaderExposurePolicy
    from ..domain.services.tool_access_resolver import PolicyKind, ToolAccessResolver
    from ..domain.value_objects.ui_resource import UiResourcePolicy

logger = get_logger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")


def _mcp_server_repository():
    """Return the shared mcp_server repository."""
    return get_runtime().repository


def _new_policies() -> "ToolAccessResolver":
    from ..domain.services.tool_access_resolver import ToolAccessResolver

    return ToolAccessResolver()


def _new_projections() -> "ToolProjectionRegistry":
    from ..application.read_models.tool_projection import ToolProjectionRegistry

    return ToolProjectionRegistry()


@dataclass
class _StagedConfig:
    """One configuration's servers, groups and governance overlays, before any of them is in effect.

    `load_config` builds everything here, then `commit` puts it in force in an
    order that leaves no gap a concurrent call could fall into (#1424). The
    governance overlays -- the tool-access policies, group policies included,
    the withdrawals and pins, and the `header_exposure` blocks -- then the
    servers and the groups they govern, with each group's membership, are
    swapped in as one set, so a decision read through `read_as_one_set` sees
    all of them or none (#1431, #1488). A reload used to clear the policy set
    and register it again server by server, so a call that arrived in between
    was resolved against no policies at all, and a server was in the
    repository before its policy was registered.
    """

    policies: "ToolAccessResolver" = field(default_factory=_new_policies)
    projections: "ToolProjectionRegistry" = field(default_factory=_new_projections)
    header_exposure: "dict[str, HeaderExposurePolicy]" = field(default_factory=dict)
    servers: dict[str, McpServer] = field(default_factory=dict)
    groups: dict[str, McpServerGroup] = field(default_factory=dict)
    #: The spec each server in `servers` was built from: a top-level entry, or
    #: a group's inline member entry.
    specs: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: What each server in `servers` was built with: the `McpServer` arguments
    #: its spec gives, every default applied. A later reload keeps the running
    #: server only when it would build it with the same ones (#1426).
    built_with: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The REST endpoint's stored policies, read when a reload is prepared so
    #: that a store that cannot be read refuses the reload. None: no store.
    stored_policies: list[Any] | None = None
    #: The stored rows' L7 policies of the servers this configuration builds,
    #: read when a reload is prepared; put on a server the reload adds (#2332).
    stored_l7_policies: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Each server's and group's `max_concurrency`, put on the concurrency
    #: manager by `commit` and not before, so a reload refused after a server
    #: was built leaves every limit as it was (#1432).
    concurrency_limits: dict[str, int] = field(default_factory=dict)

    def keeps(self, mcp_server_id: str, running: Any) -> bool:
        """Whether this configuration keeps *running* as that server, rather than replacing it."""
        return self.servers.get(mcp_server_id) is running

    def commit(self, *, replace: bool) -> None:
        """Put this configuration in force. Nothing here fails on the file: `build_config` checked it.

        Args:
            replace: Whether it replaces the previous configuration, which is
                what a reload does, or adds to it, which is what a first load
                does. See `ToolAccessResolver.adopt_config_policies` for what
                happens to a policy a runtime caller set.
        """
        from ..application.read_models.tool_projection import get_tool_projection_registry, projection_changed
        from ..domain.policies.header_exposure import adopt_header_exposure_policies
        from ..domain.services import get_tool_access_resolver
        from ..infrastructure.persistence.recovery_service import carry_stored_l7_policy

        # Function-local, as the rest are: `server.bootstrap` imports this module.
        from .bootstrap.logs import ensure_log_buffer

        # Outside the resolver lock: this may wait on a database.
        stored = _stored_policies_now(self.stored_policies) if replace else None
        stamps_now = _stamps_now(stored, self.servers) if stored is not None else {}
        resolver = get_tool_access_resolver()
        projections = get_tool_projection_registry()
        # Before the servers, so a new server's first call is held to its own
        # limit. In place: a call running on a limit keeps its slot (#1432).
        # Before the swap, too: no decision reads a limit, and its lock is then
        # not taken while the swap is in progress.
        get_concurrency_manager().set_mcp_server_limits(self.concurrency_limits, replace=replace)

        repository = _mcp_server_repository()
        # Every overlay, every server and every group's membership in one swap
        # (#1431, #1488). Swapped one after another, a decision reading two of
        # them could take the new policies with the previous file's
        # withdrawals, or with the previous file's groups: a state neither file
        # declares. A member moved from a group that denies a tool to one that
        # allows it was governed by the group it left, under that group's new
        # policy. A server carries its L7 egress policy, so the policy a call
        # is routed on is swapped here with it.
        #
        # Each lock below is taken and released on its own, never while
        # another is held, and nothing here waits on a decision: see
        # `governance_overlays` for why no lock-order edge is added.
        departed: list[str] = []
        with swapping():
            with resolver.locked():
                resolver.adopt_config_policies(self.policies, replace=replace)
                if stored is not None:
                    # What startup does after the file: the REST endpoint's stored
                    # policies go over it, so a reload and a restart agree on a
                    # scope both define. Under the same lock, so no call is resolved
                    # against the file's policy on that scope in between; from rows
                    # already read, so nothing waits on the store while it is held.
                    _replay_stored_rows(stored, stamps_now)
            projections.adopt_config_overlays(self.projections, replace=replace)
            adopt_header_exposure_policies(self.header_exposure, replace=replace)

            # A server this configuration keeps is the running object (#1470),
            # put back under its own id. One it rebuilt is a new object, built
            # from the file alone, and what no file declares is carried onto it
            # here rather than dropped (#1498).
            for mcp_server_id, mcp_server in self.servers.items():
                running = repository.get(mcp_server_id)
                if running is not None and running is not mcp_server:
                    _carry_runtime_state(mcp_server_id, running, mcp_server)
                elif running is None:
                    # No running object to carry a policy from: the file dropped
                    # it and declares it again, or declares it for the first
                    # time over a stored row. A restart reads the row's policy,
                    # and so does this (#2332).
                    carry_stored_l7_policy(mcp_server_id, mcp_server, self.stored_l7_policies.get(mcp_server_id))
                # A server this configuration ADDS has no predecessor to carry a
                # buffer from, and bootstrap's pass runs once, at boot: it had
                # none at all, so its output reached no log the API reads
                # (#1502). Attached before the server is in the repository, so
                # the aggregate lock this takes is on an object no other thread
                # can reach; the buffer registry's own lock is a leaf that
                # nothing holds while waiting on the swap.
                if ensure_log_buffer(mcp_server_id, mcp_server):
                    logger.info("log_buffer_attached_to_mcp_server", mcp_server_id=mcp_server_id)
                repository.add(mcp_server_id, mcp_server)
            if replace:
                # While `_BUILT_FROM` still holds the previous configuration's
                # servers: it is cleared on the next line.
                _release_departed_log_buffers(set(self.servers), repository)
                _BUILT_FROM.clear()
            _BUILT_FROM.update(
                {sid: (self.built_with[sid], server) for sid, server in self.servers.items() if sid in self.built_with}
            )
            declared_groups = {sid: frozenset(str(m.id) for m in group.members) for sid, group in self.groups.items()}
            if replace:
                # Before the new groups are visible, so a call sees a group with
                # the members added over REST or without the swap at all.
                departed = _carry_runtime_groups(self.groups, repository)
            GROUPS.update(self.groups)
            if replace:
                # Replaced, never cleared first: the front door finds a member's
                # group only in GROUPS, so while it was empty a member was checked
                # as a standalone server and its group's deny list, access policies
                # and withdrawals did not apply (#1424).
                for group_id in departed:
                    del GROUPS[group_id]
                _DECLARED_GROUPS.clear()
            _DECLARED_GROUPS.update(declared_groups)
        projection_changed()

        for group_id in departed:
            # A reload removes a group without `GroupDeleted`, the event the
            # group API's removal drops the series on (#1564). Left behind, a
            # group removed with its circuit open read as open for good. After
            # the swap, as below; a late transition of the removed group does
            # not write the series back, since its writer checks GROUPS.
            remove_group_series(group_id)
        for group in self.groups.values():
            # After the group is in GROUPS, which the gauge's writer checks
            # (#1357). After the swap: this takes the group's lock and writes
            # a metric, and neither is governance.
            observe_group_circuit(group)


#: Each server a configuration built, with the `McpServer` arguments it was
#: built with. A reload keeps the running server only when the file would build
#: it with the same ones (#1424, #1426).
_BUILT_FROM: dict[str, tuple[dict[str, Any], McpServer]] = {}


#: Each group a configuration declared, with the members it names. A group in
#: `GROUPS` and not here was created over REST. A member of a declared group not
#: in its set was added over REST. `_BUILT_FROM` does this for servers (#2169).
_DECLARED_GROUPS: dict[str, frozenset[str]] = {}


def _server_of_member(member_id: str, repository: Any) -> McpServer | None:
    """The server a member of that id holds, or None when it cannot be a member.

    None when its server is gone from the fleet, so no member dangles, or came
    back key-pinned, which cannot be in a group (ADR-030 §8).
    """
    server = repository.get(member_id)
    return None if server is None or isinstance(getattr(server, "_peer_identity", None), PeerIdentity) else server


def _carry_runtime_groups(staged: dict[str, McpServerGroup], repository: Any) -> list[str]:
    """Keep what the REST group API made, and return the groups a reload removes (#2169).

    A group is rebuilt from the file alone, and the file is not the only source
    of what a group holds, as `_carry_runtime_state` says of a server. What
    applied to a server through its group goes on applying.

    - The file declares the group: it is replaced, and takes each member the
      running copy has that the file neither names nor named before. One the
      file used to name was removed by the file.
    - The previous file declared it and this one does not: it is removed, with
      any member added over REST. The servers stay.
    - No file declared it: it stays, the same object. Each member follows its
      server to the copy this reload built, or leaves if it has none.
    """
    departed: list[str] = []
    for group_id, running in list(GROUPS.items()):
        replacement = staged.get(group_id)
        declared = _DECLARED_GROUPS.get(group_id)
        if replacement is None and declared is not None:
            departed.append(group_id)
            continue
        for member in running.members:
            if replacement is not None and (member.id in (declared or ()) or replacement.get_member(member.id)):
                continue
            server = _server_of_member(str(member.id), repository)
            if replacement is not None:
                if server is not None:
                    replacement.keep_member(member, server)
            elif server is None:
                running.remove_member(member.id)
            elif not member.vacant:
                running.replace_member_server(member.id, server)
    return departed


def restore_stored_groups(stored: StoredGroups, repository: Any, groups: dict[str, McpServerGroup] = GROUPS) -> None:
    """Put back what the group API made, by the rules `_carry_runtime_groups` keeps it (#2172).

    Over the groups the file built, so the file wins: a stored group it declares
    is the file's and takes the stored members it does not name, and a member row
    under no group is of a group the file dropped. Neither joins
    `_DECLARED_GROUPS`, so a reload after this keeps them as it keeps any other.

    A row a file claimed (#2171) is the file's, not the group API's: a group row
    whose group the file in force does not declare is skipped, and its member
    rows are then under no group, and a member row whose member the file does
    not name in that group is skipped. Each stays in place for a peer whose
    file still declares them.

    A group restored from its row takes only the member rows of its own
    `generation` (#2231): a create over a row a file claimed starts a new one,
    and the members the earlier group of that id left are not the new group's.
    A group the file declares takes them, as before.
    """
    restored: list[McpServerGroup] = []
    generation_of: dict[str, int] = {}
    with swapping():
        for record in stored.groups:
            if record.claimed_by_file and declared_group_members(record.group_id) is None:
                logger.warning(
                    "recovery_skipped_group_row_a_file_claimed",
                    group_id=record.group_id,
                    detail=(
                        "the configuration file no longer declares this group; declare it in the file again, "
                        "or create it with POST /api/groups, to restore it"
                    ),
                )
                continue
            if record.group_id not in groups:
                strategy = _parse_strategy(record.strategy, record.group_id)
                group = McpServerGroup(record.group_id, strategy, record.min_healthy, description=record.description)
                group.collect_events()  # This is no creation: nothing goes on the log.
                groups[record.group_id] = group
                restored.append(group)
                generation_of[record.group_id] = record.generation
        for row in stored.members:
            member_group, server = groups.get(row.group_id), _server_of_member(row.member_id, repository)
            if member_group is None or member_group.get_member(row.member_id) is not None:
                continue
            if row.claimed_by_file and row.member_id not in (declared_group_members(row.group_id) or ()):
                logger.warning(
                    "recovery_skipped_member_row_a_file_claimed",
                    group_id=row.group_id,
                    member_id=row.member_id,
                    detail=(
                        "the configuration file no longer names this member in the group; name it in the file "
                        "again, or add it with POST /api/groups/{group_id}/members, to restore it"
                    ),
                )
                continue
            if row.group_id in generation_of and row.generation != generation_of[row.group_id]:
                logger.warning(
                    "recovery_skipped_member_row_of_an_earlier_group",
                    group_id=row.group_id,
                    member_id=row.member_id,
                    detail=(
                        "the group was created again after a configuration file dropped it; this member was added "
                        "to the earlier group, so add it with POST /api/groups/{group_id}/members to restore it"
                    ),
                )
                continue
            if server is not None:
                member_group.restore_member(server, row.weight, row.priority)
    for group in restored:
        observe_group_circuit(group)


def drop_stored_group(group_id: str) -> None:
    """Remove a group another replica deleted (#2172). Its servers stay, as when a reload removes a group."""
    with swapping():
        GROUPS.pop(group_id, None)
    remove_group_series(group_id)


def declared_group_members(group_id: str) -> frozenset[str] | None:
    """The members the file names for *group_id*, or None when the file does not declare that group."""
    return _DECLARED_GROUPS.get(group_id)


def group_records() -> Any:
    """The durable store of the group API's rows, or None."""
    from ..infrastructure.persistence.config_repository import InMemoryMcpServerConfigRepository

    repository = getattr(get_runtime(), "config_repository", None)
    return None if repository is None or isinstance(repository, InMemoryMcpServerConfigRepository) else repository


def declared_in_config(mcp_server_id: str) -> bool:
    """Whether the configuration in force declares *mcp_server_id*.

    Read from the servers the last committed configuration built, which a
    reload replaces as a whole: a server the file no longer declares is out of
    it, and one the API or a discovery source added was never in it (#1744).
    """
    return mcp_server_id in _BUILT_FROM


def declared_server(mcp_server_id: str) -> McpServer | None:
    """The server the configuration in force declares under *mcp_server_id*, or None (#2331)."""
    built = _BUILT_FROM.get(mcp_server_id)
    return None if built is None else built[1]


def _kept_or_built(mcp_server_id: str, built_with: dict[str, Any], built: McpServer) -> McpServer:
    """The running server, when the file would build it with the arguments it was built with; *built* otherwise.

    A reload used to put a fresh copy of every server in the repository and
    stop only the ones it counted as changed. An unchanged running server was
    replaced without a stop: its process kept running outside idle timeout, GC
    and shutdown, and the next call started a second one (#1424). Only the
    object built with these very arguments, and still the running one, is
    kept; anything else is replaced, and the reload stops what it replaces.

    The arguments, not the spec text: every default is applied, so a default
    left out and the same value spelled out are one server (#1426). And only
    what the server is built from. A server's `tools` access block, `access`,
    `tool_access`, `tool_projection` and `header_exposure` go to the policy,
    projection and header-exposure registries, and a group member entry's
    `weight` and `priority` to its group. The configuration swaps all of those
    in whether or not it keeps the server, so changing one keeps the server
    running and still takes effect.

    Still the running one means as configured, too. The REST update endpoint
    rewrites a running server's `env`, `description` and intervals in place,
    and a restart applies the file over such an edit; so does a reload. A
    server whose configurable fields no longer read as the file builds them is
    replaced by one built from the file.
    """
    previous = _BUILT_FROM.get(mcp_server_id)
    if previous is None or previous[0] != built_with:
        return built
    running = _mcp_server_repository().get(mcp_server_id)
    if running is not previous[1] or _runtime_editable(running) != _runtime_editable(built):
        return built
    return running


def _carry_runtime_state(mcp_server_id: str, running: McpServer, built: McpServer) -> None:
    """Carry onto *built* what *running* holds and no configuration file declares.

    A reload rebuilds a server whose settings changed, and builds it from the
    file alone. The file is not the only source of what a server carries. The
    REST endpoint and the fleet projection put an L7 egress policy on the
    running object (`set_l7_policy`), and bootstrap attaches its log buffer
    (`set_log_buffer`); neither has a config-file key to be rebuilt from. A
    rebuild dropped both, so an unrelated `env` edit silently lifted the egress
    policy an operator had pushed, and the reload reported success (#1498).

    Carried at commit, not at build: a policy set while the reload was still
    building its servers is carried too, as a stored tool-access policy written
    in that window is (#1424). The commit holds the swap, so the read and the
    hand-over cannot straddle another writer.

    What the file says wins: anything already on *built* is left alone, so a
    policy a future file declares for that server replaces the runtime one
    rather than being overwritten by it.
    """
    if built.l7_policy is None and running.l7_policy is not None:
        built.set_l7_policy(running.l7_policy)
        # Never silently: an operator's policy moving to a new object is a
        # thing to find in the log after the reload that moved it.
        logger.info(
            "l7_policy_carried_to_rebuilt_mcp_server",
            mcp_server_id=mcp_server_id,
            policy_id=running.l7_policy.policy_id if running.l7_policy is not None else None,
        )
    if built._log_buffer is None and running._log_buffer is not None:
        built.set_log_buffer(running._log_buffer)


def _release_departed_log_buffers(declared: set[str], repository: Any) -> None:
    """Release the log buffer of every server the previous configuration declared and this one does not.

    The buffer registry is a process-wide dict, and the reload that takes a
    removed server out of the repository does not reach it
    (`ReloadConfigurationHandler._remove`). Its output stayed registered under
    that id for the life of the process, and the id was never free of it
    (#1502) -- the leak the policies of a removed server had until #1028.

    Only for a server that is no longer in the repository. One this file does
    not declare but that is still running -- `hangar_load` added it, so it was
    never in `_BUILT_FROM` either -- keeps the buffer its logs are read from.

    Args:
        declared: The ids this configuration declares.
        repository: The mcp_server repository, read to leave a still-running
            server's buffer alone.
    """
    from .bootstrap.logs import release_log_buffer

    for mcp_server_id in [known for known in _BUILT_FROM if known not in declared]:
        if repository.get(mcp_server_id) is not None:
            continue
        release_log_buffer(mcp_server_id)
        logger.info("log_buffer_released", mcp_server_id=mcp_server_id)


def _runtime_editable(server: McpServer) -> tuple[Any, ...]:
    """What `McpServer.update_config` can rewrite on a running server, as it reads now.

    Read off the aggregate rather than `to_config_dict()`, which redacts `env`:
    a REST edit of a secret would compare equal.
    """
    return (
        server._description,
        dict(server._env or {}),
        server._idle_ttl.seconds,
        server._health_check_interval.seconds,
    )


def _tap_store() -> Any:
    """The REST endpoint's policy store the running auth components hold, or None."""
    from .context import get_context

    return getattr(getattr(get_context(), "auth_components", None), "tap_store", None)


def _read_stored_policies() -> list[Any] | None:
    """Read the REST endpoint's stored policies while a reload can still be refused (#1424).

    None when there is no store. A store that cannot be read refuses the
    reload: applying the file without its rows would loosen every scope both
    define, and report success.
    """
    store = _tap_store()
    if store is None:
        return None
    try:
        return list(store.list_stamped_policies())
    except Exception as e:  # noqa: BLE001 -- any store failure refuses the reload, before anything changed
        raise ConfigurationUnavailableError(
            "The stored tool-access policies could not be read, so the reload was refused and nothing was "
            "changed. Reload again once the policy store is reachable."
        ) from e


def _stored_policies_now(read_when_prepared: list[Any] | None) -> list[Any] | None:
    """Read the store again just before the swap, outside the resolver lock.

    So a REST write made after the reload was prepared is not undone by older
    rows. If this read fails, the rows read when the reload was prepared are
    used: by now the reload has stopped servers, and those rows are the store
    as it was a moment ago.
    """
    if read_when_prepared is None:
        return None
    try:
        return list(_tap_store().list_stamped_policies())
    except Exception as e:  # noqa: BLE001 -- fault-barrier: fall back to the rows read when prepared
        logger.warning("stored_tool_access_policy_reread_failed", error=str(e), error_type=type(e).__name__)
        return read_when_prepared


class _StoredRows:
    """A policy store that answers from rows already read.

    Handed to the replay startup uses, `auth.bootstrap._replay_tap_policies`,
    which asks its store for every row. A reload runs it under the resolver
    lock, where nothing may wait on a database.
    """

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def list_stamped_policies(self) -> list[Any]:
        return self._rows


def _forget_stored_server_policies(prepared: _StagedConfig, mcp_server_ids: list[str]) -> None:
    """Delete the stored policies of the servers a reload removed (#2224), and drop them from *prepared*.

    The rows the commit falls back on if its own read fails were read before
    this, so the forgotten ones leave them too. See `forget_stored_server_policies`.
    """
    forgotten = forget_stored_server_policies(mcp_server_ids)
    if prepared.stored_policies is not None:
        prepared.stored_policies = [
            row for row in prepared.stored_policies if not (row[0] == "provider" and row[1] in forgotten)
        ]


def forget_stored_server_policies(mcp_server_ids: list[str]) -> set[str]:
    """Delete the REST endpoint's stored policies of removed servers; return the ids whose rows went.

    A reload (#2224), `hangar_unload` and the REST delete (#2298) call it.

    The resolver forgets them when the server is removed, and the store used
    not to: the next restart replayed every row, and a server created later
    under the id was governed by its predecessor's policy (#1028). Only the
    server's own rows go; a group's and a member's are keyed by the group.

    Only on a store no peer reads. A peer whose file still declares the server
    replays the same rows on its own restart, and deleting them there would
    drop a deny list or an approval gate it still enforces. So a policy store a
    replica may share -- PostgreSQL, or any gateway coordinating through a
    lease -- keeps them, as #2171 keeps the server's claimed row. A failed
    delete is logged and the removal goes on: a row left behind only narrows.
    """
    store = _tap_store()
    if store is None or not mcp_server_ids:
        return set()
    from ..auth.infrastructure.sqlite_tap_store import SQLiteToolAccessPolicyStore
    from .bootstrap.coordination import get_lease_keeper

    if not isinstance(store, SQLiteToolAccessPolicyStore) or get_lease_keeper() is not None:
        logger.info(
            "stored_tool_access_policies_kept_for_peers",
            mcp_server_ids=mcp_server_ids,
            detail="the policy store may be shared, and a peer whose file declares the server still replays them",
        )
        return set()
    forgotten: set[str] = set()
    for mcp_server_id in mcp_server_ids:
        try:
            store.clear_policy("provider", mcp_server_id)
        except Exception as e:  # noqa: BLE001 -- fault-barrier: the server is already removed; a stale row only narrows
            logger.warning("stored_tool_access_policy_not_deleted", mcp_server_id=mcp_server_id, error=str(e))
            continue
        forgotten.add(mcp_server_id)
    return forgotten


class StoredServerPolicies:
    """`IStoredToolAccessPolicies` over the REST endpoint's policy store (#2298, #2237)."""

    def forget(self, mcp_server_id: str) -> None:
        """Delete the stored policies of a server that was removed, where no peer reads them."""
        forget_stored_server_policies([mcp_server_id])

    def created(self, mcp_server_id: str) -> None:
        """Mark the row under a new server's id as an earlier server's, and drop it here (#2237).

        Only where the store that holds the row also holds the fleet, so the
        create proved that no replica runs another REST server under the id.
        Elsewhere this process remembers it, as for a hot-loaded server.
        """
        store = _tap_store()
        if store is None:
            return
        from .bootstrap.composition import get_persistence_backend

        backend = get_persistence_backend()
        if backend is None or backend.tool_access_policy_store() is not store:
            self.hot_loaded(mcp_server_id)
            return
        try:
            store.supersede_policy("provider", mcp_server_id)
        except Exception as e:  # noqa: BLE001 -- fault-barrier: the server is recorded; an unmarked row only narrows
            logger.warning("stored_tool_access_policy_not_superseded", mcp_server_id=mcp_server_id, error=str(e))
            return
        self.registered_by_peer(mcp_server_id)

    def hot_loaded(self, mcp_server_id: str) -> None:
        """Drop an earlier server's policy here and keep a reload from putting it back; no row changes (#2237)."""
        store = _tap_store()
        if store is None:
            return
        try:
            stamped = store.get_server_stamp("provider", mcp_server_id) is not None
        except Exception as e:  # noqa: BLE001 -- fault-barrier: a policy left in force only narrows
            logger.warning("stored_tool_access_policy_unreadable", mcp_server_id=mcp_server_id, error=str(e))
            return
        if stamped:
            from ..domain.services import get_tool_access_resolver

            get_tool_access_resolver().start_new_server(mcp_server_id)

    def registered_by_peer(self, mcp_server_id: str) -> None:
        """Drop the stored policy held here if its row is marked as an earlier server's (#2237)."""
        store = _tap_store()
        if store is None:
            return
        from ..domain.services import get_tool_access_resolver

        try:
            if store.is_superseded("provider", mcp_server_id):
                get_tool_access_resolver().clear_stored_policy("provider", mcp_server_id)
        except Exception as e:  # noqa: BLE001 -- fault-barrier: a policy left in force only narrows
            logger.warning("stored_tool_access_policy_unreadable", mcp_server_id=mcp_server_id, error=str(e))


def _stamps_now(rows: list[Any], servers: dict[str, Any]) -> dict[str, str | None]:
    """The stamp of the server *servers*, the file being put in force, declares for each stamped row (#2331).

    Under the row's id, or a member row's member id (#2337).

    Read before the resolver lock is taken, as the rows are.
    """
    from ..auth.policy_projection import declared_row_stamp

    return {row[1]: declared_row_stamp(row[0], row[1], servers) for row in rows if row[3] is not None}


def _replay_stored_rows(rows: list[Any], stamps_now: dict[str, str | None]) -> None:
    from ..auth.bootstrap import _replay_tap_policies

    _replay_tap_policies(_StoredRows(rows), stamps_now)


_staged: ContextVar[_StagedConfig | None] = ContextVar("mcp_hangar_staged_config", default=None)


@contextmanager
def _building(staged: _StagedConfig) -> Iterator[_StagedConfig]:
    """Make *staged* the configuration the loaders below write into."""
    token = _staged.set(staged)
    try:
        yield staged
    finally:
        _staged.reset(token)


@contextmanager
def _staging() -> Iterator[_StagedConfig]:
    """Join the configuration being built; or build one, and commit it when the body returns.

    If the body raises, nothing is committed and the running configuration is
    left as it was.
    """
    outer = _staged.get()
    if outer is not None:
        yield outer
        return
    with _building(_StagedConfig()) as staged:
        yield staged
    staged.commit(replace=False)


def _staged_config() -> _StagedConfig:
    """The configuration being built. Only called inside `_staging`."""
    staged = _staged.get()
    if staged is None:
        raise RuntimeError("a configuration is written only inside _staging()")
    return staged


def _within_staging(load: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run *load* inside `_staging`: joining a load in progress, or as a load of its own."""

    @functools.wraps(load)
    def run(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with _staging():
            return load(*args, **kwargs)

    return run


# Environment variable pattern: ${VAR_NAME} or ${VAR_NAME:-default}
_ENV_VAR_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def _interpolate_env_vars(config: dict[str, Any]) -> dict[str, Any]:
    """
    Recursively interpolate environment variables in configuration values.

    Supports patterns:
    - ${VAR_NAME} - Replace with environment variable value
    - ${VAR_NAME:-default} - Replace with value or default if not set

    Args:
        config: Configuration dictionary with potential env var references.

    Returns:
        New dictionary with environment variables interpolated.
    """

    def interpolate_value(value: Any) -> Any:
        if isinstance(value, str):

            def replace_env_var(match: re.Match[str]) -> str:
                var_name = match.group(1)
                default = match.group(2)
                env_value = operator_environ().get(var_name)
                if env_value is not None:
                    return env_value
                if default is not None:
                    return default
                raise ConfigurationError(
                    f"Required environment variable '${{{var_name}}}' is not set and has no default. "
                    f"Use '${{{var_name}:-default}}' to provide a default value, "
                    f"or '${{{var_name}:-}}' to explicitly allow an empty value.",
                    details={"var_name": var_name},
                )

            return _ENV_VAR_PATTERN.sub(replace_env_var, value)
        elif isinstance(value, dict):
            return {k: interpolate_value(v) for k, v in value.items()}
        elif isinstance(value, list):
            return [interpolate_value(item) for item in value]
        return value

    return cast(dict[str, Any], interpolate_value(config))


def _read_config_file(config_path: str) -> Any:
    """Parse a YAML configuration file, and nothing else.

    Raises:
        FileNotFoundError: If config file doesn't exist
        yaml.YAMLError: If config file is invalid YAML
    """
    path = Path(config_path)
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {config_path}")

    with open(path) as f:
        return yaml.safe_load(f)


def load_config_from_file(config_path: str) -> dict[str, Any]:
    """
    Load configuration from YAML file.

    Reads and checks it (see `prepare_config`); applies nothing. Reload, the
    `serve` logging preload and the config API read a file this way.

    Args:
        config_path: Path to YAML configuration file

    Returns:
        Configuration dictionary

    Raises:
        FileNotFoundError: If config file doesn't exist
        yaml.YAMLError: If config file is invalid YAML
    """
    return prepare_config(_read_config_file(config_path), source=config_path)


def prepare_config(config: Any, *, source: str) -> dict[str, Any]:
    """Interpolate and check one configuration mapping, wherever it came from.

    The file loader and `bootstrap(config_dict=...)` both come through here, so
    a dict is held to what a file is held to: `${VAR}` resolved once, the
    `mcp_servers` rule, and the schema check with its strict mode (#1415).

    Args:
        config: The parsed document or the caller's dict. Not mutated.
        source: What to name in errors and warnings: a path, or `config_dict`.

    Returns:
        A new, interpolated configuration dictionary.

    Raises:
        ValueError: If it is empty, not a mapping, or has no `mcp_servers`
            section and no discovery to fill one.
        ConfigSchemaError: If it carries an unknown key under strict mode.
        ConfigurationError: If a `${VAR}` has no value and no default.
    """
    # Once, over everything, rather than in the one place that happened to need
    # it first. `${VAR}` was interpolated only inside `mcp_servers.<id>.auth`,
    # while the documentation described it as a property of configuration --
    # the production checklist tells an operator to keep secrets out of the file
    # this way, the transport guide says "configuration values support" it, and
    # the reference documents it for Langfuse keys. All of that was true of one
    # sub-block.
    #
    # Found by running the multi-replica recipe against the published 2.5.0-rc.2
    # image: `persistence.postgresql.password: ${HANGAR_DB_PASSWORD}` reached
    # psycopg2 as those twenty-two literal characters, and three pods failed
    # with `password authentication failed for user "hangar"`. The alternative
    # -- writing the password into the file -- is what the checklist exists to
    # prevent.
    if not config:
        raise ValueError(f"Invalid configuration: missing 'mcp_servers' section in {source}")
    if not isinstance(config, dict):
        raise ValueError(f"Invalid configuration: {source} must be a mapping, not {type(config).__name__}")

    config = _interpolate_env_vars(config)

    if "mcp_servers" not in config:
        # A discovery-only deployment (e.g. container providers found via
        # `discovery.enabled: true`) legitimately has no static mcp_servers
        # section -- servers arrive later via discovery bootstrap. Default to
        # an empty map in that case instead of hard-failing config load.
        # Configs with neither a static section nor a server source configured
        # are still rejected, since that is almost always a typo (e.g. the
        # Helm chart rendering `providers:` instead of `mcp_servers:`, see
        # mcp-hangar/helm-charts#15).
        discovery_config = config.get("discovery")
        discovery_enabled = isinstance(discovery_config, dict) and bool(discovery_config.get("enabled", False))
        if not discovery_enabled:
            raise ValueError(f"Invalid configuration: missing 'mcp_servers' section in {source}")
        config["mcp_servers"] = {}

    _reject_or_warn_on_unknown_keys(config, source)

    return cast(dict[str, Any], config)


def _reject_or_warn_on_unknown_keys(config: dict[str, Any], source: str) -> None:
    """Say something about a key nothing reads, instead of ignoring it.

    Warns today and refuses under `HANGAR_CONFIG_STRICT`; the default becomes
    refusal in 3.0.0. Rejecting is correct -- `auth: {enabledd: true}` is a
    gateway that believes it enabled authentication -- and is also a breaking
    change for anyone carrying a stale key, so it gets a release of notice
    rather than arriving in a patch. See `config_schema.py`.
    """
    problems = validate_config(config)
    if not problems:
        return

    if strict_mode():
        raise ConfigSchemaError(f"Invalid configuration in {source}:\n  " + "\n  ".join(problems))

    for problem in problems:
        logger.warning("unknown_config_key", config_path=source, detail=problem)


def _stored_peer_key_names() -> dict[str, str]:
    """The peer-key name record of the durable configuration store, or nothing without one."""
    from ..infrastructure.async_bridge import BackgroundLoop
    from ..infrastructure.persistence.config_repository import InMemoryMcpServerConfigRepository

    repository = getattr(get_runtime(), "config_repository", None)
    if repository is None or isinstance(repository, InMemoryMcpServerConfigRepository):
        return {}
    loop = BackgroundLoop()
    try:
        return cast(dict[str, str], loop.run(repository.get_peer_key_names(), 15.0))
    except Exception as e:  # noqa: BLE001 -- any store failure refuses the file, before anything changed
        raise ConfigurationUnavailableError(
            "The peer-key name record could not be read, so the configuration was refused and nothing was "
            "changed. Load it again once the configuration store is reachable."
        ) from e
    finally:
        loop.close()


def _stored_l7_policies(mcp_server_ids: set[str]) -> dict[str, dict[str, Any]]:
    """The L7 policy stored on the row of each of these servers that has one (#2332).

    Read while a reload can still be refused: a store that cannot be read
    refuses it, since starting a server without the policy its row holds would
    serve what the operator meant to govern, and report success.
    """
    from ..infrastructure.async_bridge import BackgroundLoop
    from ..infrastructure.persistence.config_repository import InMemoryMcpServerConfigRepository

    repository = getattr(get_runtime(), "config_repository", None)
    if not mcp_server_ids or repository is None or isinstance(repository, InMemoryMcpServerConfigRepository):
        return {}
    loop = BackgroundLoop()
    try:
        rows = loop.run(repository.get_all(), 15.0)
    except Exception as e:  # noqa: BLE001 -- any store failure refuses the reload, before anything changed
        raise ConfigurationUnavailableError(
            "The stored L7 policies could not be read, so the reload was refused and nothing was "
            "changed. Reload again once the configuration store is reachable."
        ) from e
    finally:
        loop.close()
    return {
        row.mcp_server_id: row.l7_policy
        for row in rows
        if row.mcp_server_id in mcp_server_ids and row.l7_policy is not None
    }


def _refuse_what_the_record_contradicts(staged: "_StagedConfig") -> None:
    """Refuse a file that declares a recorded name without its key, or a recorded key under another name.

    Loading and reloading the file write no configuration row, so the record
    is not checked by a write; it is checked here (ADR-030 §9).
    """
    declared: dict[str, str | None] = {}
    for name, spec in staged.specs.items():
        identity = PeerIdentity.from_tls(spec.get("tls")) if isinstance(spec, dict) else None
        declared[name] = identity.key_ref if identity is not None else None
    conflicts = peer_key_name_conflicts(declared, _stored_peer_key_names())
    if conflicts:
        raise ConfigurationError(
            "The configuration contradicts the peer-key name record: "
            + "; ".join(conflicts)
            + ". A recorded name keeps its key_ref, and one key_ref names one server. Nothing was loaded."
        )


def load_config(config: dict[str, Any], *, replace: bool = False) -> None:
    """
    Load mcp_server and group configuration.

    Creates McpServer aggregates and McpServerGroup aggregates based on mode,
    with the governance each one declares: `build_config`, then commit. A load
    that fails part-way leaves the running configuration as it was.

    Args:
        config: Dictionary mapping mcp_server IDs to mcp_server spec dictionaries
        replace: Whether this is the whole configuration, replacing the previous
            one, which is what a reload passes. A policy, withdrawal, pin,
            `header_exposure` block or group the previous file had and this one
            does not is then gone. Without it the entries are added, as on a
            first load.
    """
    staged = build_config(config)
    _refuse_what_the_record_contradicts(staged)
    staged.commit(replace=replace)


def build_config(config: dict[str, Any]) -> _StagedConfig:
    """Build and check every server, group and governance block in *config*, and put none in force.

    Everything that can refuse a file refuses here -- an `access` or
    `header_exposure` block, a pin, a capabilities block -- so a reload builds
    first and stops servers only once nothing is left to fail on the file
    (#1424). It used to build after stopping them, and a refused block left
    a reload half-applied.

    Every top-level server is built before any group, so a group member that
    names one resolves to it whatever the order in the file (#1437). In file
    order, a group listed before its member's server built the member from the
    member entry alone: a server with no command, and not the one the
    repository held under that id.

    Args:
        config: Dictionary mapping mcp_server IDs to mcp_server spec dictionaries

    Returns:
        The built configuration; `commit` puts it in force.
    """
    with _building(_StagedConfig()) as staged:
        groups: list[tuple[str, dict[str, Any]]] = []
        for mcp_server_id, spec_dict in config.items():
            _refuse_a_reserved_id(mcp_server_id)
            result = validate_mcp_server_id(mcp_server_id)
            if not result.valid:
                logger.warning("skipping_invalid_mcp_server_id", mcp_server_id=mcp_server_id)
                continue

            with _naming(mcp_server_id):
                mode = spec_dict.get("mode", "subprocess")

                if mode == "group":
                    groups.append((mcp_server_id, spec_dict))
                    # A call that names the group is limited under the group's id.
                    _stage_concurrency_limit(mcp_server_id, spec_dict.get("max_concurrency"))
                    continue

                _load_mcp_server_config(mcp_server_id, spec_dict)

        for group_id, spec_dict in groups:
            with _naming(group_id):
                _load_group_config(group_id, spec_dict)
    return staged


def _refuse_a_reserved_id(mcp_server_id: Any) -> None:
    """Refuse a server, group or member under an id Hangar uses internally (#2204).

    Before the id validator, which skips an id it rejects with a warning: a
    reserved id is refused instead, so the file is not put in force while
    saying less than it does.
    """
    if isinstance(mcp_server_id, str) and mcp_server_id in RESERVED_MCP_SERVER_IDS:
        raise ConfigurationError(reserved_mcp_server_id_message(mcp_server_id))


@contextmanager
def _naming(mcp_server_id: str) -> Iterator[None]:
    """Turn a malformed block into a refusal that names the server (#1787).

    A block of the wrong shape reached the loader's own reads as an
    ``AttributeError`` (a ``.get`` on a string), a ``TypeError`` or a bare
    ``ValueError``, and boot ended in a traceback that named none of the
    config. The fuzz target found that a typo in about one spec in six did it.
    A refusal the loader already raises as ``ConfigurationError`` is left as it is.
    """
    try:
        yield
    except ConfigurationError:
        raise
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ConfigurationError(
            f"Invalid configuration for '{mcp_server_id}': {type(exc).__name__}: {exc}. "
            "Check that each block is the kind of value the reference documents (a mapping, a list or a string)."
        ) from exc


def _parse_strategy(strategy_str: str, group_id: str) -> LoadBalancerStrategy:
    """Parse load balancer strategy string."""
    try:
        return LoadBalancerStrategy(strategy_str)
    except ValueError:
        logger.warning(
            "unknown_strategy_using_default",
            strategy=strategy_str,
            group_id=group_id,
            default="round_robin",
        )
        return LoadBalancerStrategy.ROUND_ROBIN


#: What a group's member entry sets about its place in the group, rather than
#: about the server: the only keys read when the member is a declared server.
_MEMBER_ENTRY_KEYS = frozenset({"id", "weight", "priority", "tools"})

#: What an inline member entry must set to be a server of its own, by mode: the
#: fields `_load_mcp_server_config` builds each kind of server from (#1437).
_RUNS_WITH: dict[McpServerMode, tuple[str, ...]] = {
    McpServerMode.SUBPROCESS: ("command",),
    McpServerMode.DOCKER: ("image", "build"),
    McpServerMode.CONTAINER: ("image", "build"),
    McpServerMode.REMOTE: ("endpoint",),
}
_RUNS_WITH_HINT = "subprocess needs 'command', docker needs 'image' or 'build', remote needs 'endpoint'"


def _defines_a_server(member_spec: dict[str, Any]) -> bool:
    """Whether a member entry says how to run its server, so it can be built from the entry alone.

    The mode is read as the server reads it, with `McpServerMode.normalize`. A
    mode that does not normalise is left to the server's own check, which
    refuses it. `url` is not read: the loader builds a remote server from
    `endpoint` alone, so a member with only `url` would have no address.
    """
    try:
        mode = McpServerMode.normalize(member_spec.get("mode", "subprocess"))
    except (ValueError, TypeError):
        return True
    required = _RUNS_WITH.get(mode)
    return required is None or any(member_spec.get(key) for key in required)


def _load_group_members(
    group: McpServerGroup,
    group_id: str,
    members: list[dict[str, Any]],
) -> None:
    """Load group members from configuration."""
    from ..domain.model.mcp_server_config import parse_tools_access_config

    saga = get_group_rebalance_saga()
    resolver = _staged_config().policies

    for member_spec in members:
        member_id = member_spec.get("id")
        if not member_id:
            logger.warning("skipping_group_member_without_id", group_id=group_id)
            continue

        _refuse_a_reserved_id(member_id)
        result = validate_mcp_server_id(member_id)
        if not result.valid:
            logger.warning("skipping_invalid_member_id", member_id=member_id)
            continue

        # Use the mcp_server this load already built: the top-level entry of
        # that id, which `build_config` builds before any group (#1437), or an
        # earlier group's inline member. Only create a new one from member_spec
        # if not found. Not the running repository: a reload builds before it
        # removes anything, and reusing the running aggregate would ignore an
        # edited inline member (#1424).
        member_mcp_server = _staged_config().servers.get(member_id)
        defined_inline = member_mcp_server is None
        if member_mcp_server is None:
            if not _defines_a_server(member_spec):
                raise ConfigurationError(
                    f"Group '{group_id}' member '{member_id}' names no server: mcp_servers declares no "
                    f"'{member_id}', and the member entry does not say how to run one ({_RUNS_WITH_HINT}). "
                    f"Declare '{member_id}' under mcp_servers, or give the member entry its own definition."
                )
            member_mcp_server = _load_mcp_server_config(member_id, member_spec)
        else:
            ignored = sorted(set(member_spec) - _MEMBER_ENTRY_KEYS)
            if ignored:
                # The file cannot mean both. The member is the server declared
                # under that id, whatever the member entry says.
                logger.warning(
                    "group_member_entry_settings_ignored",
                    group_id=group_id,
                    member_id=member_id,
                    ignored=ignored,
                    reason="a server of this id is already declared; the member is that server",
                )
            logger.debug(
                "group_member_resolved_from_mcp_servers",
                group_id=group_id,
                member_id=member_id,
                mode=member_mcp_server.mode.value,
            )
        group.add_member(
            member_mcp_server,
            weight=member_spec.get("weight", 1),
            priority=member_spec.get("priority", 1),
        )

        # Parse member-level tool access policy. A list is the tool schemas of
        # a server this entry defines inline, which `_load_mcp_server_config`
        # read above; on a member that names a declared server it is nothing.
        if "tools" in member_spec and not (defined_inline and isinstance(member_spec["tools"], list)):
            member_tools_config = _require_mapping(
                member_spec["tools"], f"tools access policy for group '{group_id}' member '{member_id}'"
            )
            try:
                tools_access_config = parse_tools_access_config(
                    member_tools_config, where=f"mcp_servers.{group_id}.members.{member_id}.tools"
                )
                if tools_access_config is not None:
                    member_tools_policy = tools_access_config.to_policy()
                    resolver.set_member_policy(
                        group_id=group_id,
                        member_id=member_id,
                        policy=member_tools_policy,
                        mcp_server_id=member_id,
                    )
                    logger.debug(
                        "member_tool_access_policy_set",
                        group_id=group_id,
                        member_id=member_id,
                        has_allow_list=bool(member_tools_policy.allow_list),
                        has_deny_list=bool(member_tools_policy.deny_list),
                        has_approval_list=bool(member_tools_policy.approval_list),
                    )
            except (ValueError, TypeError) as e:
                # Refused, never dropped: a dropped policy is no policy (#1648).
                raise ConfigurationError(
                    f"Invalid tools access policy for group '{group_id}' member '{member_id}': {e}"
                ) from e

        if saga:
            saga.register_member(member_id, group_id)


#: The digest registered for a pin the loader cannot read (#2036); see
#: `UNREADABLE_PIN_SHA256` for what it does to drift and to admission.
_UNSATISFIABLE_PIN = UNREADABLE_PIN_SHA256


def _pin_spelling(sha256: Any) -> str | None:
    """*sha256* as `ToolDigest` reads it, or None when it is not a digest at all.

    Two spellings of a correct digest are accepted: uppercase hex, and the
    `sha256:<hex>` form key pins on the same server use. Both used to be dropped,
    leaving the tool unpinned although the pin named the right digest.
    """
    if not isinstance(sha256, str):
        return None
    spelled = sha256.strip().lower()
    return spelled.removeprefix("sha256:")


#: The members of a three-digest pin, each required and no other allowed (ADR-033 §7).
_PIN_MEMBERS = frozenset({"structure", "description", "annotations"})


def _read_pin(tool_name: str, raw: Any, upstream: str | None) -> ToolDigest:
    """The pin *raw* declares: a single SHA-256, or a mapping of three.

    Raises:
        ValueError: *raw* is neither.
    """
    if isinstance(raw, dict):
        if raw.keys() != _PIN_MEMBERS:
            raise ValueError(f"a pin mapping must have exactly the members {', '.join(sorted(_PIN_MEMBERS))}")
        parts = DigestParts(**{member: _pin_spelling(value) or "" for member, value in raw.items()})
        return ToolDigest(tool_name=tool_name, sha256=parts.sha256, upstream=upstream, parts=parts)
    if not isinstance(raw, str):
        raise ValueError("pin value must be a string sha256 or a mapping of three")
    return ToolDigest(tool_name=tool_name, sha256=_pin_spelling(raw) or "", upstream=upstream)


def _register_config_pins(
    tp_registry: Any,
    mcp_server_id: str,
    pins: Any,
    *,
    tenant_id: str | None,
    upstream: str | None = None,
) -> None:
    """Register a `{tool_name: pin}` block on the projection registry, each pin as `_read_pin` reads it.

    Shared by the all-tenants block (`tool_projection.pins`) and the per-tenant
    one (`tool_projection.tenant_overrides.<tenant>.pins`) so the two cannot
    validate differently.

    A pin is a request for enforcement, so one the loader cannot read is not
    dropped (#2036): dropping it served the tool unpinned while the gateway
    booted. It is registered as a pin nothing satisfies and logged at ERROR, so
    that tool is withheld under `block` until the pin is fixed and every other
    tool is unaffected. A block that is not a mapping names no tool to hold
    back, so it is refused, as the neighbouring `tool_projection` keys are.

    Args:
        tp_registry: The ToolProjectionRegistry to register on.
        mcp_server_id: Owning mcp_server identifier.
        pins: The raw mapping from the config file.
        tenant_id: Tenant the pins apply to, or ``None`` for all tenants.
        upstream: The upstream identity the block's pins are bound to (``tool_projection.upstream``), if any (#1802).

    Raises:
        ConfigurationError: *pins* is not a mapping.
    """
    if pins is None:
        # `pins:` left empty in YAML reads as None, and pins nothing, as before.
        return
    if not isinstance(pins, dict):
        where = "pins" if tenant_id is None else f"tenant_overrides.{tenant_id}.pins"
        raise ConfigurationError(
            f"Invalid tool_projection.{where} for '{mcp_server_id}': expected a mapping of tool name to "
            f"sha256 digest, got {type(pins).__name__}"
        )
    for tool_name, raw in pins.items():
        if not (isinstance(tool_name, str) and tool_name):
            continue
        try:
            digest = _read_pin(tool_name, raw, upstream)
        except ValueError as e:
            logger.error(
                "invalid_config_digest_pin",
                mcp_server_id=mcp_server_id,
                tool=tool_name,
                tenant_id=tenant_id,
                error=str(e),
                effect="the tool is withheld under block until the pin is fixed",
            )
            digest = ToolDigest(tool_name=tool_name, sha256=_UNSATISFIABLE_PIN, upstream=upstream)
        tp_registry.set_config_pin(mcp_server_id, tool_name, tenant_id, digest)
        logger.debug(
            "config_digest_pin_registered",
            mcp_server_id=mcp_server_id,
            tool=tool_name,
            tenant_id=tenant_id,
        )


#: Kinds an ``access:`` block may govern (#1028). Tools are NOT here: they keep
#: their existing ``tools:`` block, because a second spelling for a policy that
#: already has one is how two configs come to mean different things.
_ACCESS_KINDS: tuple["PolicyKind", ...] = ("prompt", "resource")

#: ``tool_projection`` keys that withdraw something, and what they withdraw.
#: ``withdrawn`` keeps its bare, tool-only meaning (#1028 backward compat).
_WITHDRAWAL_KEYS: dict[str, str] = {
    "withdrawn": "tool",
    "withdrawn_prompts": "prompt",
    "withdrawn_resources": "resource",
}


def _require_mapping(block: Any, what: str, *, expected: str = "a mapping") -> dict[str, Any]:
    """Refuse a policy block that is present and is not a mapping (#1728).

    Every site used to skip a block of any other shape, so `tools: add`, a
    `tool_access.member` tenant entry of `add` or `access: {prompt: add}`
    booted that scope with no policy at all. A key written with no value (YAML
    null) is refused too: a block is there, and what it says is unreadable.
    """
    if not isinstance(block, dict):
        raise ConfigurationError(f"Invalid {what}: expected {expected}, got {type(block).__name__} {block!r}")
    return block


def _register_access_policies(
    scope: dict[str, Any],
    register: Callable[[Any, "PolicyKind"], None],
    *,
    where: str,
) -> None:
    """Register one ``access:`` block's per-kind policies (#1028).

    ::

        access:
          prompt:   {deny_list: ["draft_*"]}
          resource: {allow_list: ["docs://*"]}

    Same parser, same value object and same resolver as ``tools:`` -- only the
    kind the policy is keyed under differs, so prompts and resources inherit the
    merge semantics, the per-tenant overlays and the fail-closed front-door
    branch instead of growing a weaker copy of them.

    ``approval_list`` is the exception, and it is REFUSED here (#1042). It was
    documented as inherited too, and it is not: ``requires_approval()`` has one
    consumer, the tool call path, so an approval-listed prompt or resource was
    served immediately -- fail-open, while the startup check refused the boot
    over the same three lines. A configuration that asks for enforcement no path
    performs is refused rather than accepted quietly, the way per-tenant pins
    without an identity are (#902). Whether the hold belongs on
    ``resources/read`` / ``prompts/get`` at all is #1045; until that is answered
    the answer here is "not supported", not "invalid".

    A missing block, or a missing kind, registers nothing, which leaves that
    kind unrestricted for this scope -- the rule tools have always followed for
    an undefined scope, applied per kind. A block or a kind that is present and
    is not a mapping is refused (#1728): it used to register nothing too.

    Raises:
        ConfigurationError: When the block or a kind is not a mapping, a policy
            does not parse, or a non-tool kind carries an ``approval_list``.
    """
    if "access" not in scope:
        return
    access_config = _require_mapping(scope["access"], f"access block on {where}")

    from ..domain.model.mcp_server_config import parse_tools_access_config

    for unknown in sorted(set(access_config) - set(_ACCESS_KINDS)):
        logger.warning("unknown_access_kind", where=where, kind=unknown, known=list(_ACCESS_KINDS))

    for kind in _ACCESS_KINDS:
        if kind not in access_config:
            continue
        spec = _require_mapping(access_config[kind], f"access.{kind} policy on {where}")
        try:
            parsed = parse_tools_access_config(spec, where=f"{where}.access.{kind}")
        except (ValueError, TypeError) as e:
            # Refused, never dropped: a dropped policy leaves the kind unrestricted (#1648).
            raise ConfigurationError(f"Invalid access.{kind} policy on {where}: {e}") from e
        if parsed is None:
            continue
        if parsed.approval_list:
            raise ConfigurationError(
                f"access.{kind}.approval_list on {where} asks for a human approval hold that no "
                f"{kind} path performs: the gate runs on tool calls only, so an approval-listed "
                f"{kind} would be served immediately while the startup check refused the boot over "
                "it. Use deny_list to withhold it, or track #1045 for the hold itself."
            )
        register(parsed.to_policy(), kind)
        logger.debug("access_policy_set", where=where, kind=kind)


def withdrawal_names(where: str, kind: str, names: Any) -> list[str]:
    """The names one ``withdrawn*`` list holds, refused when it is not a list of names (#2434).

    An empty key (YAML null) withdraws nothing, as an empty ``pins:`` pins
    nothing. *where* is the key's path in the file, for the message.

    Raises:
        ConfigurationError: *names* is not a list, or an element is not a name.
    """
    if names is None:
        return []
    if not isinstance(names, list):
        raise ConfigurationError(
            f"Invalid {where}: expected a list of {kind} names, got {type(names).__name__} {names!r}"
        )
    for index, name in enumerate(names):
        if not (isinstance(name, str) and name):
            raise ConfigurationError(
                f"Invalid {where}[{index}]: expected a {kind} name, got {type(name).__name__} {name!r}"
            )
    return list(names)


def _register_config_withdrawals(
    tp_registry: Any,
    mcp_server_id: str,
    block: dict[str, Any],
    tenant_id: str | None,
) -> None:
    """Apply every ``withdrawn*`` list in one ``tool_projection`` scope.

    ``withdrawn:`` still means tools and only tools; ``withdrawn_prompts:`` and
    ``withdrawn_resources:`` withdraw the other two kinds through the same
    overlay (#1028). Resources are named by their UPSTREAM uri, the form the
    policy patterns and the ``ui://`` guard also read.

    Raises:
        ConfigurationError: A list is not a list of names (#2434). It used to be
            skipped without a log line, and what it named was still served.
    """
    scope = "tool_projection" if tenant_id is None else f"tool_projection.tenant_overrides.{tenant_id}"
    for key, kind in _WITHDRAWAL_KEYS.items():
        for name in withdrawal_names(f"mcp_servers.{mcp_server_id}.{scope}.{key}", kind, block.get(key)):
            tp_registry.set_config_withdrawal(mcp_server_id, name, tenant_id=tenant_id, kind=kind)
            logger.debug(
                "config_withdrawal_registered",
                mcp_server_id=mcp_server_id,
                tool=name,
                kind=kind,
                tenant_id=tenant_id,
            )


def _register_header_exposure_block(scope_id: str, block: Any) -> None:
    """Apply one ``header_exposure:`` block (#1057), whatever scope declared it.

    A malformed block is refused rather than warn-skipped. `deny_annotated`
    exists to stop a secret being handed to every intermediary on the path; a
    typo that silently resolves to the default would report the control as on
    while nothing is denied.
    """
    from ..domain.policies.header_exposure import HeaderExposurePolicy

    policy = HeaderExposurePolicy.from_config(block)
    if policy is None:
        return
    _staged_config().header_exposure[scope_id] = policy
    logger.debug(
        "header_exposure_registered",
        scope_id=scope_id,
        on_violation=policy.on_violation,
        patterns=len(policy.deny_annotated),
    )


#: What a ``tool_projection.flat`` entry may not contain: a wildcard (#1372).
_FLAT_WILDCARD = frozenset("*?[]")


def flat_tool_names(scope_id: str, flat: Any) -> frozenset[str]:
    """The tool names a ``tool_projection.flat`` list declares, refused when it is not a list of names (#1372).

    There is no ``flat: all`` and no wildcard. The shortcut would be taken by
    the first operator in a hurry, and its result is the front door that lists
    every upstream tool, which is the state the key exists to leave. Each tool
    is named, or it is not projected.

    Raises:
        ConfigurationError: *flat* is not a list of tool names, or names ``all``
            or a pattern.
    """
    where = f"tool_projection.flat for '{scope_id}'"
    if not isinstance(flat, list):
        raise ConfigurationError(
            f"Invalid {where}: expected a list of tool names, got {type(flat).__name__} {flat!r}. "
            "There is no `flat: all`: name each tool to project under its own name."
        )
    for name in flat:
        if not (isinstance(name, str) and name):
            raise ConfigurationError(f"Invalid {where}: expected a tool name, got {name!r}")
        if name == "all" or _FLAT_WILDCARD & set(name):
            raise ConfigurationError(
                f"Invalid {where}: {name!r} is a shorthand or a pattern, and flat takes no wildcard. "
                "Name each tool to project under its own name."
            )
    return frozenset(flat)


def _register_description_changes(tp_registry: Any, scope_id: str, block: dict[str, Any], tenants: Any) -> None:
    """Register whether *scope_id* serves a plain description change under ``block`` (ADR-033 §4).

    A tenant only tightens: its own ``record`` under a scope that refuses changes nothing.

    Raises:
        ConfigurationError: A value is neither ``refuse`` nor ``record``.
    """
    blocks = {None: block, **{tenant: spec for tenant, spec in tenants.items() if isinstance(spec, dict)}}
    for tenant, spec in blocks.items():
        value = spec.get("description_changes")
        if value is not None and value not in list(DescriptionChanges):
            where = "" if tenant is None else f"tenant_overrides.{tenant}."
            raise ConfigurationError(
                f"Invalid tool_projection.{where}description_changes for '{scope_id}': "
                f"expected 'refuse' or 'record', got {value!r}"
            )
    if block.get("description_changes") == DescriptionChanges.RECORD:
        tp_registry.record_description_changes(
            scope_id, [t for t, spec in blocks.items() if spec.get("description_changes") == DescriptionChanges.REFUSE]
        )


def _register_tool_projection_block(scope_id: str, tool_projection_config: Any) -> None:
    """Apply one ``tool_projection:`` block, whatever scope declared it (#1038).

    Withdrawals are a config overlay on the ToolProjectionRegistry, so
    ``resolve()`` returns a withdrawn projection for the named tools even before
    they are discovered by ``build_from_tools`` (see #244 design note).

    Groups were silently excluded until #1038: only the server branch read this
    block, so a group could declare neither a withdrawal nor a pin, and the
    prompts and resources surfaces -- which look a group up under its GROUP id --
    had no id under which either control could be both declared and read.

    Args:
        scope_id: The mcp_server or group id the entries are keyed under.
        tool_projection_config: The block, or None when the entry has none.

    Raises:
        ConfigurationError: If the block is not a mapping, or ``digest_enforcement``
            is not one of the modes. Both used to be dropped with at most a log
            line, which left a server on the default mode while its file said
            otherwise.
    """
    if tool_projection_config is None:
        return
    if not isinstance(tool_projection_config, dict):
        raise ConfigurationError(
            f"Invalid tool_projection for '{scope_id}': expected a mapping, got "
            f"{type(tool_projection_config).__name__} {tool_projection_config!r}"
        )

    tp_registry = _staged_config().projections

    # Digest-enforcement mode for pin mismatches (audit/warn/block).
    enforcement_raw = tool_projection_config.get("digest_enforcement")
    if enforcement_raw is not None:
        try:
            tp_registry.set_digest_enforcement(scope_id, DigestEnforcement(enforcement_raw))
        except ValueError:
            raise ConfigurationError(
                f"Invalid tool_projection.digest_enforcement for '{scope_id}': expected one of "
                f"{', '.join(repr(mode.value) for mode in DigestEnforcement)}, got {enforcement_raw!r}"
            ) from None

    # All-tenants digest pins: {tool_name: sha256, or a mapping of three}. The counterpart of
    # `withdrawn:`, and the only pin that holds a caller carrying no tenant
    # identity -- which is every caller when auth is off (#902).
    # The upstream the pins were taken from (#1802): the pins hold only for a server
    # that still points at it. A value that is not a string is refused by name, not
    # dropped, because dropping it would leave the pins unbound and unsaid.
    # What happens to a tool that appears after the pins were taken (#1801).
    new_tools = tool_projection_config.get("new_tools")
    if new_tools is not None:
        if new_tools not in ("withhold", "allow"):
            raise ConfigurationError(
                f"Invalid tool_projection.new_tools for '{scope_id}': expected 'withhold' or 'allow', got {new_tools!r}"
            )
        tp_registry.set_new_tools_policy(scope_id, new_tools)

    if "flat" in tool_projection_config:
        tp_registry.set_flat(scope_id, flat_tool_names(scope_id, tool_projection_config["flat"]))

    upstream = tool_projection_config.get("upstream")
    if upstream is not None and not (isinstance(upstream, str) and upstream):
        raise ConfigurationError(
            f"Invalid tool_projection.upstream for '{scope_id}': expected the identity string "
            f"`mcp-hangar pin` writes, got {type(upstream).__name__} {upstream!r}"
        )
    _register_config_pins(
        tp_registry, scope_id, tool_projection_config.get("pins", {}), tenant_id=None, upstream=upstream
    )

    # Global withdrawals (all tenants), of every kind.
    _register_config_withdrawals(tp_registry, scope_id, tool_projection_config, tenant_id=None)

    tenant_overrides_config = tool_projection_config.get("tenant_overrides") or {}
    if not isinstance(tenant_overrides_config, dict):
        # A block that asks for per-tenant enforcement and names nothing it
        # could apply to is refused rather than skipped in silence (#2036).
        raise ConfigurationError(
            f"Invalid tool_projection.tenant_overrides for '{scope_id}': expected a mapping of tenant to "
            f"overrides, got {type(tenant_overrides_config).__name__}"
        )
    _register_description_changes(tp_registry, scope_id, tool_projection_config, tenant_overrides_config)
    if tenant_overrides_config:
        for tenant_id_key, tenant_spec in tenant_overrides_config.items():
            if tenant_spec is None:
                # A tenant key left empty overrides nothing, as before.
                continue
            if not isinstance(tenant_spec, dict):
                raise ConfigurationError(
                    f"Invalid tool_projection.tenant_overrides.{tenant_id_key} for '{scope_id}': expected a "
                    f"mapping, got {type(tenant_spec).__name__}"
                )
            _register_config_withdrawals(tp_registry, scope_id, tenant_spec, tenant_id=tenant_id_key)
            _register_config_pins(
                tp_registry, scope_id, tenant_spec.get("pins", {}), tenant_id=tenant_id_key, upstream=upstream
            )


def _max_consecutive_failures(mcp_server_id: str, spec_dict: dict[str, Any]) -> int:
    """The server's failure threshold, refused when outside 1-100 (#1665).

    `MaxConsecutiveFailures` holds the range and nothing called it, so 0 and 500
    both booted: 0 degrades a server on its first success-less tick, 500 never.
    """
    value = spec_dict.get("max_consecutive_failures", 3)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigurationError(
            f"mcp_server '{mcp_server_id}': max_consecutive_failures must be an integer, got {value!r}"
        )
    try:
        return int(MaxConsecutiveFailures(value))
    except ValueError as e:
        raise ConfigurationError(
            f"mcp_server '{mcp_server_id}': max_consecutive_failures {value}: {e} (allowed 1-100)"
        ) from e


#: The values of a remote server's `upstream_protocol` (#2009).
_UPSTREAM_PROTOCOLS = ("auto", "legacy")


def _upstream_protocol(mcp_server_id: str, spec_dict: dict[str, Any]) -> str:
    """The server's `upstream_protocol`, refused when unknown or set off a remote server (#2009).

    `auto` probes `server/discover` and speaks 2026-07-28 statelessly to an
    upstream that serves it; `legacy` always runs the `initialize` handshake.
    The probe exists only over HTTP, so the key on a subprocess or container
    server would be accepted and do nothing.
    """
    if "upstream_protocol" not in spec_dict:
        return "auto"
    value = spec_dict["upstream_protocol"]
    mode = spec_dict.get("mode", "subprocess")
    if mode != McpServerMode.REMOTE.value:
        raise ConfigurationError(
            f"mcp_servers.{mcp_server_id}.upstream_protocol is set on a {mode!r} server. It chooses how Hangar "
            "opens an HTTP upstream, and only a remote server has one, so the key would do nothing. Remove it."
        )
    if value not in _UPSTREAM_PROTOCOLS:
        raise ConfigurationError(
            f"mcp_servers.{mcp_server_id}.upstream_protocol must be one of {', '.join(_UPSTREAM_PROTOCOLS)}, "
            f"got {value!r}"
        )
    return str(value)


def _peer_identity_tls(mcp_server_id: str, spec_dict: dict[str, Any]) -> Any:
    """The server's `tls` block, refused when its peer identity cannot be enforced (ADR-030 §4).

    A key list is only a guarantee on a connection that has a TLS handshake to
    check it in. Each refusal below names both halves, because each is a
    declaration the server would otherwise appear to honour while it does not.
    """
    tls = spec_dict.get("tls")
    if not isinstance(tls, dict):
        return tls
    try:
        identity = PeerIdentity.from_tls(tls)
        max_connection_age(tls)
    except ValueError as e:
        raise ConfigurationError(f"mcp_server '{mcp_server_id}': {e}") from e
    if identity is None:
        return tls

    mode = McpServerMode.normalize(spec_dict.get("mode", "subprocess"))
    if mode is not McpServerMode.REMOTE:
        raise ConfigurationError(
            f"mcp_server '{mcp_server_id}': tls.peer_identity needs mode: remote, not mode: {mode.value} "
            "-- there is no connection to bind the key to"
        )
    endpoint = str(spec_dict.get("endpoint") or "")
    if not endpoint.lower().startswith("https://"):
        raise ConfigurationError(
            f"mcp_server '{mcp_server_id}': tls.peer_identity needs an https:// endpoint, not {endpoint!r} "
            "-- a plaintext connection has no handshake to check the key in"
        )
    if tls.get("verify_ssl") is False:
        raise ConfigurationError(
            f"mcp_server '{mcp_server_id}': tls.peer_identity with tls.verify_ssl: false -- the key, not a "
            "certificate chain, is what is verified; remove verify_ssl"
        )
    if tls.get("ca_cert_path"):
        logger.warning(
            "peer_identity_ignores_ca_cert_path",
            mcp_server_id=mcp_server_id,
            detail="tls.ca_cert_path is not used for a server with tls.peer_identity: no CA is a trust input",
        )
    return tls


def _subprocess_command(mcp_server_id: str, spec_dict: dict[str, Any]) -> Any:
    """The command a subprocess server runs: its `command` followed by its `args` (#1658).

    `args` was read for docker only, so a subprocess server started without the
    paths `init` and `add` write there, and nothing said so.
    """
    command = spec_dict.get("command")
    args = spec_dict.get("args")
    if args is None or McpServerMode.normalize(spec_dict.get("mode", "subprocess")) != McpServerMode.SUBPROCESS:
        return command
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        # The type, not the value (#2481): this message goes to whoever asked for
        # the reload, into the log and into an event.
        found = type(args).__name__
        if isinstance(args, list):
            found = f"a list with {next(type(a).__name__ for a in args if not isinstance(a, str))} in it"
        raise ConfigurationError(f"mcp_server '{mcp_server_id}': args must be a list of strings, got {found}")
    if not isinstance(command, list):
        # No command, or one the server refuses by its own check: leave it to that check.
        return command
    return [*command, *args]


@_within_staging
def _load_mcp_server_config(mcp_server_id: str, spec_dict: dict[str, Any]) -> McpServer:  # noqa: C901 -- baseline CC=37; split before extending
    """Load a single mcp_server configuration.

    Joins the configuration `load_config` is building; called on its own, it is
    a load of one server and is in force when it returns.
    """
    from ..domain.model.mcp_server_config import parse_tools_access_config

    user = spec_dict.get("user")
    if user == "current":
        user = f"{os.getuid()}:{os.getgid()}"

    # Parse tools config - can be either:
    # 1. A list of predefined tool schemas
    # 2. A dict with allow_list/deny_list/approval_list for access policy
    tools_config = spec_dict.get("tools")
    tools: list[dict[str, Any]] | None = None
    tools_access_policy = None

    if isinstance(tools_config, list):
        # List format: predefined tool schemas
        tools = []
        for tool_spec in tools_config:
            # `tools: [add]` reads as an allow list and is not one (#1728).
            _require_mapping(
                tool_spec,
                f"tool schema in the tools list of mcp_server '{mcp_server_id}'",
                expected="a mapping with a name (a tool access policy is a mapping: tools: {deny_list: [...]})",
            )
            tools.append(
                {
                    "name": tool_spec.get("name"),
                    "description": tool_spec.get("description", ""),
                    "inputSchema": tool_spec.get("inputSchema", tool_spec.get("input_schema", {})),
                    "outputSchema": tool_spec.get("outputSchema", tool_spec.get("output_schema")),
                }
            )
        tools = tools or None
    elif "tools" in spec_dict:
        # Dict format: access policy (allow_list / deny_list / approval_list).
        # Anything else is refused, never skipped: a skipped block is no policy (#1728).
        tools_config = _require_mapping(
            tools_config,
            f"tools access policy for mcp_server '{mcp_server_id}'",
            expected="a mapping (an access policy) or a list (tool schemas)",
        )
        try:
            tools_access_config = parse_tools_access_config(tools_config, where=f"mcp_servers.{mcp_server_id}.tools")
            if tools_access_config is not None:
                tools_access_policy = tools_access_config.to_policy()
        except (ValueError, TypeError) as e:
            # Refused, never dropped: logging it and booting enforced no
            # policy on the server, so a typo turned enforcement off (#1648).
            raise ConfigurationError(f"Invalid tools access policy for mcp_server '{mcp_server_id}': {e}") from e

    # Process auth configuration for remote mcp_servers.
    #
    # Not interpolated here. `load_config_from_file` does it once over the whole
    # document, and this block used to do it a second time -- left behind when
    # the call moved outwards. A second pass is not idempotent: it reads the
    # *result* of the first one, so a secret that legitimately contains `${...}`
    # -- which generated passwords produce -- is taken as another reference.
    # `R9${x}q!` failed the boot with "Required environment variable '${x}' is
    # not set", and if `x` happened to exist the credential was substituted
    # again and silently wrong, which is the worse of the two.
    auth_config = spec_dict.get("auth")

    # Parse capabilities declaration
    capabilities_data = spec_dict.get("capabilities")
    capabilities = None
    if capabilities_data is not None:
        try:
            capabilities = McpServerCapabilities.from_dict(capabilities_data)
        except (ValueError, TypeError) as e:
            raise ConfigurationError(f"Invalid capabilities for mcp_server '{mcp_server_id}': {e}") from e
    else:
        logger.warning(
            "mcp_server_no_capabilities_declared",
            mcp_server_id=mcp_server_id,
            hint="Add a 'capabilities' block to declare resource requirements",
        )

    try:
        max_response_bytes = parse_max_response_bytes(
            spec_dict.get("max_response_bytes"), f"mcp_servers.{mcp_server_id}.max_response_bytes"
        )
    except ValueError as e:
        raise ConfigurationError(str(e)) from e

    # Everything the server is built from, and nothing else: a reload keeps the
    # running server when these are unchanged (#1426).
    built_with: dict[str, Any] = {
        "mode": spec_dict.get("mode", "subprocess"),
        "command": _subprocess_command(mcp_server_id, spec_dict),
        "image": spec_dict.get("image"),
        "endpoint": spec_dict.get("endpoint"),
        "env": spec_dict.get("env", {}),
        "idle_ttl_s": spec_dict.get("idle_ttl_s", 300),
        "health_check_interval_s": spec_dict.get("health_check_interval_s", 60),
        "max_consecutive_failures": _max_consecutive_failures(mcp_server_id, spec_dict),
        "max_response_bytes": max_response_bytes,
        "volumes": spec_dict.get("volumes", []),
        "build": spec_dict.get("build"),
        "resources": spec_dict.get("resources", {"memory": "512m", "cpu": "1.0"}),
        "network": spec_dict.get("network") or spec_dict.get("network_mode", "none"),
        "read_only": spec_dict.get("read_only", True),
        "user": user,
        "container_command": spec_dict.get("command"),  # For docker mode: override entrypoint
        "container_args": spec_dict.get("args"),  # For docker mode: override CMD
        "description": spec_dict.get("description"),
        "tools": tools,
        # HTTP transport configuration
        "auth": auth_config,
        "tls": _peer_identity_tls(mcp_server_id, spec_dict),
        "http": spec_dict.get("http"),
        "upstream_protocol": _upstream_protocol(mcp_server_id, spec_dict),
        # Capability declarations
        "capabilities": capabilities,
    }
    # A copy, so nothing the server does with its arguments changes what it is compared by.
    _staged_config().built_with[mcp_server_id] = copy.deepcopy(built_with)
    mcp_server = _kept_or_built(
        mcp_server_id, _staged_config().built_with[mcp_server_id], McpServer(mcp_server_id=mcp_server_id, **built_with)
    )
    _staged_config().servers[mcp_server_id] = mcp_server
    _staged_config().specs[mcp_server_id] = spec_dict

    # Register tool access policy if configured
    if tools_access_policy is not None:
        resolver = _staged_config().policies
        resolver.set_mcp_server_policy(mcp_server_id, tools_access_policy)

        # Update metrics
        from ..metrics import TOOL_ACCESS_POLICY_ACTIVE

        TOOL_ACCESS_POLICY_ACTIVE.set(1, mcp_server=mcp_server_id)

        logger.debug(
            "mcp_server_tool_access_policy_set",
            mcp_server_id=mcp_server_id,
            has_allow_list=bool(tools_access_policy.allow_list),
            has_deny_list=bool(tools_access_policy.deny_list),
            has_approval_list=bool(tools_access_policy.approval_list),
        )

    # Parse the mcp_server-level prompt / resource policies (#1028). Keyed by
    # kind in the SAME resolver the `tools:` block above feeds, so one config
    # reload cannot leave the two surfaces disagreeing.
    _register_access_policies(
        spec_dict,
        lambda policy, kind: _staged_config().policies.set_mcp_server_policy(mcp_server_id, policy, kind=kind),
        where=f"mcp_servers.{mcp_server_id}",
    )

    # Parse per-tenant (member-scope) tool access policies:
    # tool_access:
    #   member:
    #     "tenant:a":
    #       deny_list: [dangerous_tool]
    #       access:
    #         prompt: {deny_list: [internal_*]}
    #
    # Each level that is present must be a mapping: one that was not was
    # skipped, and the tenant got no policy (#1728).
    if "tool_access" in spec_dict:
        tool_access_config = _require_mapping(
            spec_dict["tool_access"], f"tool_access block on mcp_servers.{mcp_server_id}"
        )
        if "member" in tool_access_config:
            member_policies_config = _require_mapping(
                tool_access_config["member"], f"tool_access.member block on mcp_servers.{mcp_server_id}"
            )
            resolver = _staged_config().policies
            for tenant_id, raw_member_policy_spec in member_policies_config.items():
                member_policy_spec = _require_mapping(
                    raw_member_policy_spec,
                    f"tools access policy on mcp_servers.{mcp_server_id}.tool_access.member.{tenant_id}",
                )

                def _register_member_access(policy: Any, kind: "PolicyKind", tenant_id: str = tenant_id) -> None:
                    resolver.set_standalone_member_policy(mcp_server_id, tenant_id, policy, kind=kind)

                _register_access_policies(
                    member_policy_spec,
                    _register_member_access,
                    where=f"mcp_servers.{mcp_server_id}.tool_access.member.{tenant_id}",
                )
                try:
                    member_tools_cfg = parse_tools_access_config(
                        member_policy_spec,
                        where=f"mcp_servers.{mcp_server_id}.tool_access.member.{tenant_id}",
                        extra_keys=("access",),
                    )
                    if member_tools_cfg is not None:
                        member_policy = member_tools_cfg.to_policy()
                        resolver.set_standalone_member_policy(mcp_server_id, tenant_id, member_policy)
                        logger.debug(
                            "standalone_member_tool_access_policy_set",
                            mcp_server_id=mcp_server_id,
                            tenant_id=tenant_id,
                            has_allow_list=bool(member_policy.allow_list),
                            has_deny_list=bool(member_policy.deny_list),
                            has_approval_list=bool(member_policy.approval_list),
                        )
                except (ValueError, TypeError) as e:
                    # Refused, never dropped: a dropped policy is no policy (#1648).
                    raise ConfigurationError(
                        "Invalid tools access policy on "
                        f"mcp_servers.{mcp_server_id}.tool_access.member.{tenant_id}: {e}"
                    ) from e

    _register_tool_projection_block(mcp_server_id, spec_dict.get("tool_projection"))
    _register_header_exposure_block(mcp_server_id, spec_dict.get("header_exposure"))

    _stage_concurrency_limit(mcp_server_id, spec_dict.get("max_concurrency"))

    logger.debug(
        "mcp_server_loaded",
        mcp_server_id=mcp_server_id,
        mode=spec_dict.get("mode", "subprocess"),
        max_concurrency=spec_dict.get("max_concurrency"),
    )
    return mcp_server


def _stage_concurrency_limit(mcp_server_id: str, raw: Any) -> None:
    """Stage a server's or group's `max_concurrency` for `_StagedConfig.commit` to apply.

    It used to be set on the running concurrency manager while the
    configuration was still being built, so a reload refused afterwards had
    already changed it (#1432). A value that is not a whole number of 0 or more
    is logged and left out, as before, and the server keeps the default limit.
    A top-level entry's value is never wrong here: `check_process_config`
    refuses it first.
    """
    if raw is None:
        return
    try:
        limit = int(raw)
        if limit < 0:
            raise ValueError(f"limit must be >= 0, got {limit}")
    except (TypeError, ValueError) as e:
        logger.warning(
            "mcp_server_concurrency_limit_failed", mcp_server_id=mcp_server_id, max_concurrency=raw, error=str(e)
        )
        return
    _staged_config().concurrency_limits[mcp_server_id] = limit


def _load_group_config(group_id: str, spec_dict: dict[str, Any]) -> None:
    """Load a mcp_server group configuration, into the configuration `load_config` is building."""
    from ..domain.model.mcp_server_config import parse_tools_access_config

    strategy = _parse_strategy(spec_dict.get("strategy", "round_robin"), group_id)
    health_config = spec_dict.get("health", {})
    circuit_config = spec_dict.get("circuit_breaker", {})

    group = McpServerGroup(
        group_id=group_id,
        strategy=strategy,
        min_healthy=spec_dict.get("min_healthy", 1),
        auto_start=spec_dict.get("auto_start", True),
        unhealthy_threshold=health_config.get("unhealthy_threshold", 2),
        healthy_threshold=health_config.get("healthy_threshold", 1),
        # `reset_timeout_s` is not read: it never had an effect on a group and
        # was removed (#1398). `config_schema` names it at load.
        circuit_failure_threshold=circuit_config.get("failure_threshold", 10),
        description=spec_dict.get("description"),
    )

    # Parse group-level tool access policy
    group_tools_policy = None
    if "tools" in spec_dict:
        # A group is not a server and has no tool schemas: a mapping is its only form.
        group_tools_config = _require_mapping(spec_dict["tools"], f"tools access policy for group '{group_id}'")
        try:
            tools_access_config = parse_tools_access_config(group_tools_config, where=f"mcp_servers.{group_id}.tools")
            if tools_access_config is not None:
                group_tools_policy = tools_access_config.to_policy()
        except (ValueError, TypeError) as e:
            # Refused, never dropped: a dropped policy is no policy (#1648).
            raise ConfigurationError(f"Invalid tools access policy for group '{group_id}': {e}") from e

    # Register group-level policy
    if group_tools_policy is not None:
        resolver = _staged_config().policies
        resolver.set_group_policy(group_id, group_tools_policy)

        # Update metrics
        from ..metrics import TOOL_ACCESS_POLICY_ACTIVE

        TOOL_ACCESS_POLICY_ACTIVE.set(1, mcp_server=group_id)

        logger.debug(
            "group_tool_access_policy_set",
            group_id=group_id,
            has_allow_list=bool(group_tools_policy.allow_list),
            has_deny_list=bool(group_tools_policy.deny_list),
            has_approval_list=bool(group_tools_policy.approval_list),
        )

    # Group-level prompt / resource policies (#1028), same block shape as a
    # server's. A group member is checked against its group on every surface.
    _register_access_policies(
        spec_dict,
        lambda policy, kind: _staged_config().policies.set_group_policy(group_id, policy, kind=kind),
        where=f"mcp_servers.{group_id}",
    )

    # A group is a governed scope like a server: its own withdrawals and pins,
    # keyed under the group id -- which is the id the prompts and resources
    # surfaces resolve a group by (#1038).
    _register_tool_projection_block(group_id, spec_dict.get("tool_projection"))
    _register_header_exposure_block(group_id, spec_dict.get("header_exposure"))

    _load_group_members(group, group_id, spec_dict.get("members", []))

    # Parse per-tenant canary / version routing policy (#275). Targets are
    # validated against actual group members; invalid entries are warn-skipped.
    canary_config = spec_dict.get("canary")
    if isinstance(canary_config, dict):
        from ..domain.model.mcp_server_group import CanaryPolicy

        canary_member = canary_config.get("member", "") or ""
        split_pct = canary_config.get("split_pct", 0)
        if not isinstance(split_pct, int) or isinstance(split_pct, bool) or not (0 <= split_pct <= 100):
            logger.warning("invalid_canary_split_pct", group_id=group_id, value=split_pct)
            split_pct = 0
        if canary_member and group.get_member(canary_member) is None:
            logger.warning("canary_member_not_in_group", group_id=group_id, member=canary_member)
            canary_member = ""
        pinned: dict[str, str] = {}
        pinned_raw = canary_config.get("pinned_tenants", {})
        if isinstance(pinned_raw, dict):
            for tenant, member_id in pinned_raw.items():
                if isinstance(tenant, str) and isinstance(member_id, str) and group.get_member(member_id) is not None:
                    pinned[tenant] = member_id
                else:
                    logger.warning("invalid_canary_pin", group_id=group_id, tenant=tenant, member=member_id)
        if canary_member or pinned:
            group.set_canary_policy(
                CanaryPolicy(canary_member=canary_member, split_pct=split_pct, pinned_tenants=pinned)
            )
            logger.info(
                "group_canary_policy_set",
                group_id=group_id,
                canary_member=canary_member or None,
                split_pct=split_pct,
                pins=len(pinned),
            )

    # Into GROUPS, with its circuit gauge, when the configuration is committed.
    _staged_config().groups[group_id] = group
    logger.info(
        "group_loaded",
        group_id=group_id,
        member_count=group.total_count,
        strategy=strategy.value,
    )


def _init_topology_mode_from_config(full_config: dict[str, Any]) -> None:
    """Apply tool_access.mode from the top-level config to the resolver.

    Valid values: "egress" (default, backward-compatible) | "front_door".

    An ABSENT key still means "egress": a deployment that never opted in must
    not be silently switched to the fail-closed topology by an upgrade.

    An UNRECOGNISED value is a different situation and is now a hard error. An
    operator who wrote ``mode: front-door`` (hyphen) or ``mode: frontdoor``
    was configuring this deliberately, and quietly resolving their typo to
    ``egress`` hands them the permissive topology while their config file says
    otherwise -- a warning in the log is not a fair trade for that. Refusing to
    start puts the failure where the operator is already looking.

    Args:
        full_config: Full configuration dictionary.

    Raises:
        ConfigurationError: If tool_access.mode is present but not a valid mode.
    """
    from ..domain.services import get_tool_access_resolver
    from ..domain.services.tool_access_resolver import configured_topology_mode

    # Parsed where the reload handler parses it too, so a reload compares the
    # file with the running mode by the same rule startup applied it by. A
    # reload never changes the mode: it refuses a file that would.
    mode = configured_topology_mode(full_config)
    get_tool_access_resolver().set_topology_mode(mode)
    logger.debug("tool_access_topology_mode_set", mode=mode)


def _init_required_catalogue_from_config(full_config: dict[str, Any]) -> None:
    """Apply ``tool_access.required_catalogue`` (#1446).

    ::

        tool_access:
          mode: front_door
          required_catalogue:
            servers: [payments, search-pool]
            retry_for_s: 600

    The servers a front-door replica must have projected once before
    ``/health/ready`` answers 200, for at most ``retry_for_s`` after the
    configuration is first applied. The window counts from that first apply,
    before the rest of boot and the warm-up, so ``retry_for_s`` must cover
    those too; see `server/catalogue_readiness.py`. Absent
    means readiness keeps today's rule. In ``egress`` the block is checked, so a
    name that is not in ``mcp_servers`` is refused there too, and then not
    applied: readiness there does not depend on backends.

    Raises:
        ConfigurationError: If the block is malformed or names an unknown server.
    """
    from ..domain.services.tool_access_resolver import configured_topology_mode
    from .catalogue_readiness import configure_required_catalogue, required_catalogue

    required = required_catalogue(full_config)
    if required is not None and configured_topology_mode(full_config) != "front_door":
        logger.info("required_catalogue_not_applied", reason="egress")
        required = None
    configure_required_catalogue(required)


def _init_param_validation_from_config(full_config: dict[str, Any]) -> None:
    """Apply ``headers.param_validation.required`` (ADR-025 Decision 2).

    ::

        headers:
          param_validation:
            required: true

    Off by default. On, a ``tools/call`` whose ``Mcp-Param-*`` headers could not
    be validated against its body -- the SDK's pre-dispatch schema listing
    failed, so it skipped the check and would dispatch anyway -- is refused with
    ``HEADER_MISMATCH`` instead of served.

    Global to the front door rather than per-server: the condition it reacts to
    is a property of the request, not of the upstream the call would reach, so
    it does not belong beside the per-server ``header_exposure:`` block even
    though the two govern the same SEP.

    An unrecognised value is a hard error for the same reason ``tool_access.mode``
    is: quietly resolving ``required: "yes"`` to off hands an operator the
    permissive behaviour while their config file says otherwise.

    Args:
        full_config: Full configuration dictionary.

    Raises:
        ConfigurationError: If ``required`` is present but not a boolean.
    """
    from ..fastmcp_server.flat_tool_projection import set_param_validation_required

    required = _param_validation_required(full_config)
    set_param_validation_required(required)
    if required:
        logger.info("param_validation_required_enabled")


def _param_validation_required(full_config: dict[str, Any]) -> bool:
    """``headers.param_validation.required``, checked. Absent means off."""
    headers_config = full_config.get("headers")
    block = headers_config.get("param_validation") if isinstance(headers_config, dict) else None
    raw = block.get("required") if isinstance(block, dict) else None

    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ConfigurationError(
            f"Invalid headers.param_validation.required {raw!r}. It must be a boolean; "
            "omit the key entirely to keep serving calls whose Mcp-Param-* headers could not be validated."
        )
    return raw


def _init_resource_links_from_config(full_config: dict[str, Any]) -> None:
    """Apply ``resource_links.max_per_tenant`` (#1146).

    ::

        resource_links:
          max_per_tenant: 4096

    The number of handed-out ``resource_link`` references the front door
    remembers for one tenant before that tenant's oldest is forgotten (#1139).
    Absent means today's default, so nobody's behaviour changes on upgrade.

    An invalid value is a hard error for the reason ``tool_access.mode`` and
    ``headers.param_validation.required`` are: a limit that quietly falls back
    to the default reads as applied. ``True`` is an ``int`` to ``isinstance``
    and is refused explicitly -- ``max_per_tenant: yes`` is not a cap of 1.

    Raises:
        ConfigurationError: If ``max_per_tenant`` is present but not a positive integer.
    """
    from ..fastmcp_server.resource_link_read_through import set_max_links_per_tenant

    cap = _max_links_per_tenant(full_config)
    set_max_links_per_tenant(cap)
    logger.debug("resource_links_max_per_tenant_set", max_per_tenant=cap)


def _max_links_per_tenant(full_config: dict[str, Any]) -> int:
    """``resource_links.max_per_tenant``, checked. Absent means the default."""
    from ..fastmcp_server.resource_link_read_through import DEFAULT_MAX_LINKS_PER_TENANT

    section = full_config.get("resource_links")
    raw = section.get("max_per_tenant") if isinstance(section, dict) else None

    if raw is None:
        return DEFAULT_MAX_LINKS_PER_TENANT
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ConfigurationError(
            f"Invalid resource_links.max_per_tenant {raw!r}. It must be a positive integer; "
            f"omit the key entirely to keep the default of {DEFAULT_MAX_LINKS_PER_TENANT}."
        )
    return raw


def _init_ui_resources_from_config(full_config: dict[str, Any]) -> None:
    """Build the process ``ui://`` guard from the config file (#1048).

    ::

        ui_resources:
          tenants:
            "tenant:a":
              allowlist: ["ui://reports/", "ui://dash/q3"]
              csp: "default-src 'none'; …"   # optional; the restrictive default otherwise

    A tenant with no entry keeps the fail-closed default -- an empty allowlist,
    which denies every ``ui://`` resource -- and so does a caller with no tenant
    at all. There is deliberately no way to turn consent off here: SEP-1865
    mandates it, and ``UiResourcePolicy.require_consent`` is not read from the
    file (ADR-024).

    An unparseable entry is warn-skipped rather than fatal, which leaves that
    tenant denied: the failure of this block cannot open the surface it guards.

    The policies are replaced on the process guard rather than on a new guard,
    so the consent gate bootstrap attaches survives a reload; and an absent
    block replaces them with none, so deleting it and reloading restores the
    fail-closed default (#1424).

    Args:
        full_config: Full configuration dictionary.
    """
    from ..domain.services.ui_resource_guard import get_ui_resource_guard

    get_ui_resource_guard().replace_policies(_ui_resource_policies(full_config))


def _ui_resource_policies(full_config: dict[str, Any]) -> "dict[str, UiResourcePolicy]":
    """Each tenant's ``ui://`` policy from the ``ui_resources`` block; none when it is absent."""
    from ..domain.value_objects.ui_resource import UiResourcePolicy

    ui_config = full_config.get("ui_resources")
    tenants_config = ui_config.get("tenants") if isinstance(ui_config, dict) else None
    if not isinstance(tenants_config, dict):
        return {}

    policies: dict[str, UiResourcePolicy] = {}
    for tenant_id, spec in tenants_config.items():
        if not isinstance(spec, dict):
            logger.warning("invalid_ui_resource_policy", tenant_id=tenant_id, reason="not a mapping")
            continue
        raw_allowlist = spec.get("allowlist", [])
        if not isinstance(raw_allowlist, list) or not all(isinstance(entry, str) and entry for entry in raw_allowlist):
            logger.warning("invalid_ui_resource_policy", tenant_id=tenant_id, reason="allowlist must be a list of str")
            continue
        csp = spec.get("csp")
        try:
            policy = (
                UiResourcePolicy(allowlist=frozenset(raw_allowlist), csp=csp)
                if isinstance(csp, str) and csp
                else UiResourcePolicy(allowlist=frozenset(raw_allowlist))
            )
        except (TypeError, ValueError) as e:
            logger.warning("invalid_ui_resource_policy", tenant_id=tenant_id, error=str(e))
            continue
        policies[str(tenant_id)] = policy
        logger.debug("ui_resource_policy_set", tenant_id=tenant_id, allowlist_size=len(policy.allowlist))
    return policies


def _init_concurrency_from_config(full_config: dict[str, Any]) -> None:
    """Put ``execution.max_concurrency`` and ``execution.default_mcp_server_concurrency`` in force.

    In place, on the manager the running calls hold their slots on, so an
    unchanged value changes nothing. Every reload, a byte-identical one from
    the file watcher included, used to build a new manager: the calls already
    running were counted on the old one while new calls filled the new one, up
    to twice the limit (#1432).

    A server's own ``max_concurrency`` belongs to the servers' configuration,
    which `_StagedConfig.commit` puts in force.

    Args:
        full_config: Full configuration dictionary.
    """
    limits = _concurrency_limits(full_config)
    get_concurrency_manager().set_limits(limits["global_limit"], limits["default_mcp_server_limit"])


def _concurrency_limits(full_config: dict[str, Any]) -> dict[str, Any]:
    """The concurrency limits, checked: ``execution`` and each top-level entry's ``max_concurrency``.

    Raises:
        TypeError, ValueError: If a limit is not a whole number of 0 or more.
            A negative one used to pass this check and fail only when it was
            applied, part-way through a reload.
    """
    execution_config = full_config.get("execution", {})

    global_limit_raw = execution_config.get("max_concurrency")
    if global_limit_raw is not None:
        # 0 or null in config means unlimited
        global_limit = int(global_limit_raw) if global_limit_raw else 0
    else:
        global_limit = DEFAULT_GLOBAL_CONCURRENCY

    default_mcp_server_limit_raw = execution_config.get("default_mcp_server_concurrency")
    if default_mcp_server_limit_raw is not None:
        default_mcp_server_limit = int(default_mcp_server_limit_raw) if default_mcp_server_limit_raw else 0
    else:
        default_mcp_server_limit = DEFAULT_PROVIDER_CONCURRENCY

    # Collect per-mcp_server limits from mcp_servers section
    mcp_server_limits: dict[str, int] = {}
    mcp_servers_config = full_config.get("mcp_servers", {})
    for mcp_server_id, spec in mcp_servers_config.items():
        if isinstance(spec, dict):
            pmc = spec.get("max_concurrency")
            if pmc is not None:
                mcp_server_limits[mcp_server_id] = int(pmc)

    named = {
        "execution.max_concurrency": global_limit,
        "execution.default_mcp_server_concurrency": default_mcp_server_limit,
        **{f"mcp_servers.{sid}.max_concurrency": limit for sid, limit in mcp_server_limits.items()},
    }
    negative = sorted(where for where, limit in named.items() if limit < 0)
    if negative:
        raise ValueError(f"{', '.join(negative)} must be 0 (no limit) or more")

    return {
        "global_limit": global_limit,
        "default_mcp_server_limit": default_mcp_server_limit,
        "mcp_server_limits": mcp_server_limits,
    }


def _init_tenant_limits_from_config(full_config: dict[str, Any]) -> None:
    """Put `execution.tenant_limits` in force (#1445).

    Reconciled, not replaced: a tenant whose limits did not change keeps its
    budget, with the calls it has in flight and the tokens it has spent, so a
    reload -- a byte-identical one from the file watcher included -- neither
    frees slots that running calls hold nor refills a spent budget. An absent
    section removes every budget. See `tools/batch/tenant_admission.py`.
    """
    limits = _tenant_limits(full_config)
    configure_tenant_limits(limits)
    if limits:
        logger.info("tenant_limits_configured", entries=sorted(limits))


def _tenant_limits(full_config: dict[str, Any]) -> dict[str, TenantLimits]:
    """The checked ``execution.tenant_limits``, empty when there is none."""
    execution_config = full_config.get("execution") or {}
    return parse_tenant_limits(execution_config.get("tenant_limits") if isinstance(execution_config, dict) else None)


def _init_ssrf_from_config(full_config: dict[str, Any]) -> None:
    """Put ``ssrf.trusted_networks`` in force (#1752).

    ::

        ssrf:
          trusted_networks: ["10.96.0.0/12"]

    The private networks a remote endpoint registered over the API may resolve
    into -- for the Kubernetes operator, the cluster's Service range. Every
    caller allowed to register a server gets them, not only the operator. Read
    by the registration check and by the connect-time check on every request,
    so a reload that narrows the list refuses the next connection; an absent
    section trusts nothing.
    """
    networks = _trusted_networks(full_config)
    set_trusted_networks(networks)
    if networks:
        logger.info("ssrf_trusted_networks_configured", networks=[str(n) for n in networks])


def _trusted_networks(full_config: dict[str, Any]) -> tuple[TrustedNetwork, ...]:
    """The checked ``ssrf.trusted_networks``, empty when there is none."""
    section = full_config.get("ssrf")
    if section is None:
        return ()
    if not isinstance(section, dict):
        raise ConfigurationError(f"ssrf must be a mapping, got {type(section).__name__}")
    try:
        return parse_trusted_networks(section.get("trusted_networks"))
    except ValueError as e:
        raise ConfigurationError(str(e)) from e


def _init_hot_load_trust_from_config(full_config: dict[str, Any]) -> None:
    """Put the `hot_loading` trust keys in force.

    ::

        hot_loading:
          trusted_namespaces: ["io.github.acme/"]
          allow_force_unverified: false
          secrets:
            allow:
              "io.github.acme/weather": [WEATHER_API_KEY]

    Which registry entries are verified, whether a caller's `force_unverified`
    may load one that is not, and what a server loaded from the registry may
    receive. Its registry entry names the variables it wants, and
    only the ones listed here for its exact registry name are looked up. Read
    by the load handler on every load, so a reload that narrows either list
    applies to the next load; an absent section trusts and binds nothing.

    A front door (`tool_access.mode: front_door`) does not serve a hot-loaded
    server: none of its tools are listed there, and `hangar_load` says so in its
    answer (#2100).
    """
    trust = _hot_load_trust(full_config)
    set_hot_load_trust(trust)
    if trust.trusted_namespaces:
        logger.info("hot_loading_trusted_namespaces_configured", namespaces=list(trust.trusted_namespaces))
    if trust.allow_force_unverified:
        logger.warning("hot_loading_force_unverified_allowed")
    if trust.secrets_allow:
        logger.info("hot_loading_secrets_allowlist_configured", servers=sorted(trust.secrets_allow))


def _hot_load_trust(full_config: dict[str, Any]) -> HotLoadTrust:
    """The checked trust keys of ``hot_loading``, the default when there are none."""
    try:
        return parse_hot_load_trust(full_config.get("hot_loading"))
    except ValueError as e:
        raise ConfigurationError(str(e)) from e


def _init_interceptors_from_config(full_config: dict[str, Any]) -> None:
    """Register opt-in built-in interceptors (validators) from configuration.

    Reads the optional top-level ``interceptors.validators`` list and rebuilds
    the batch executor's ValidatorPipeline accordingly. **Off by default:** an
    absent or empty section registers no validators, preserving current
    behavior (the tool-call path runs an empty pipeline).

    Args:
        full_config: Full configuration dictionary.
    """
    from .tools.batch import configure_interceptors

    configure_interceptors(_validator_specs(full_config))


def _validator_specs(full_config: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The ``interceptors.validators`` list, or None when there is none."""
    interceptors_config = full_config.get("interceptors")
    if isinstance(interceptors_config, dict):
        raw = interceptors_config.get("validators")
        if isinstance(raw, list):
            return raw
    return None


def _init_response_limit_from_config(full_config: dict[str, Any]) -> None:
    """Apply ``execution.max_response_bytes`` or ``MCP_MAX_RESPONSE_BYTES`` (#1613).

    ::

        execution:
          max_response_bytes: 33554432

    The most bytes of one upstream response either transport reads before it
    fails the call with ``ResponseTooLarge``, for every server without its own
    ``max_response_bytes``. The environment wins over the file, as it does for
    ``observability.tracing.caller_ids``, and is read here, once, not per call.
    Absent means 32 MiB. An invalid value is a hard error: a limit that quietly
    fell back to the default would read as applied.
    """
    set_default_max_response_bytes(_max_response_bytes(full_config))


def _max_response_bytes(full_config: dict[str, Any]) -> int:
    try:
        return resolve_max_response_bytes(full_config)
    except ValueError as e:
        raise ConfigurationError(str(e)) from e


def http_graceful_shutdown_timeout(full_config: dict[str, Any]) -> int | None:
    """``http.graceful_shutdown_timeout_s``, checked (#1447). Absent means uvicorn's default.

    ::

        http:
          graceful_shutdown_timeout_s: 90

    How long ``serve --http`` waits, once it is told to stop, for the requests
    already in flight to finish before it cancels them. uvicorn's own default is
    ``None``: it waits as long as they take, so the only bound is whatever ends
    the process -- in Kubernetes, the kubelet's SIGKILL at the end of the pod's
    grace period. Absent keeps exactly that, so nobody's behaviour changes on
    upgrade.

    Hangar enforces it itself (#2097). A stop waits for the MCP requests in
    flight and delivers their responses rather than cutting their streams. When
    the bound runs out first, each tool call still running -- ``hangar_call``
    and the front door's tool calls -- is abandoned, and its caller gets a
    JSON-RPC error saying so. Any other request still running then
    (``hangar_start``, ``hangar_warm``, a cold ``hangar_tools``, a resource
    read) gets no answer: the servers are stopped, its connection ends, and the
    process exits within about the bound plus the component shutdown.

    Read when the HTTP server starts, and passed to uvicorn then. A reload
    checks the value, so a bad one refuses the reload like any other section,
    but the running server keeps the bound it started with until it restarts.

    Whole seconds: uvicorn declares the option as ``int | None``, and a pod's
    ``terminationGracePeriodSeconds``, which has to exceed it, is counted in
    whole seconds too. ``True`` is an ``int`` to ``isinstance`` and is refused
    explicitly -- ``graceful_shutdown_timeout_s: yes`` is not a bound of 1.

    Raises:
        ConfigurationError: If ``http`` is not a mapping, or the key is present
            and not a positive integer.
    """
    section = full_config.get("http")
    if section is None:
        return None
    if not isinstance(section, dict):
        raise ConfigurationError(f"Invalid http section {section!r}. It must be a mapping.")

    raw = section.get("graceful_shutdown_timeout_s")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise ConfigurationError(
            f"Invalid http.graceful_shutdown_timeout_s {raw!r}. It must be a positive whole number of "
            "seconds; omit the key entirely to keep uvicorn's default, which waits for in-flight "
            "requests without a bound."
        )
    return raw


#: Every process-wide section, in the order startup has always applied them:
#: the concurrency manager before the executor that reads it, and before the
#: servers set their own limits on it. A reload applies the same list (#1424);
#: it used to apply none of it.
_PROCESS_SECTIONS: tuple[Callable[[dict[str, Any]], None], ...] = (
    _init_concurrency_from_config,
    _init_tenant_limits_from_config,
    _init_topology_mode_from_config,
    _init_required_catalogue_from_config,
    _init_param_validation_from_config,
    _init_resource_links_from_config,
    _init_response_limit_from_config,
    _init_interceptors_from_config,
    _init_ui_resources_from_config,
    _init_ssrf_from_config,
    _init_hot_load_trust_from_config,
)


def _check_flat_projection(full_config: dict[str, Any]) -> None:
    """Refuse a configuration whose ``tool_projection.flat`` keys do not fit its mode (#1372).

    On a front door every server and group in ``mcp_servers`` chooses which of
    its tools are projected under their own names, and one that does not
    choose refuses to start. The choice used to be made for it: every tool was
    projected. Under ``egress`` the key is refused: egress installs no flat
    handlers, so it would be accepted and do nothing (ADR-027, Decision 3). A
    reload runs this before it stops anything, so a file that drops the key
    leaves the running configuration as it was.

    Raises:
        ConfigurationError: Naming the server and the missing or contradictory key.
    """
    from ..domain.services.tool_access_resolver import configured_topology_mode

    servers = full_config.get("mcp_servers")
    if not isinstance(servers, dict):
        return
    front_door = configured_topology_mode(full_config) == "front_door"
    for scope_id, spec in servers.items():
        if not isinstance(spec, dict):
            continue
        block = spec.get("tool_projection")
        declared = isinstance(block, dict) and "flat" in block
        if declared and not front_door:
            raise ConfigurationError(
                f"mcp_servers.{scope_id}.tool_projection.flat is set on an egress gateway. flat chooses the "
                "tools a front door projects under their own names, and egress projects none, so the key "
                "would do nothing (ADR-027). Remove it, or set tool_access.mode: front_door."
            )
        if not front_door:
            continue
        if not (declared and isinstance(block, dict)):
            raise ConfigurationError(
                f"mcp_servers.{scope_id} is served on a front door (tool_access.mode: front_door) and has not "
                "chosen which of its tools are projected under their own names. That surface must be chosen "
                f"explicitly: add tool_projection.flat to '{scope_id}' with the tools to project, or flat: [] "
                "for none. There is no `flat: all`. The upgrade notes show how to list the tools served today."
            )
        hidden = sorted(_not_visible(scope_id, spec, flat_tool_names(scope_id, block["flat"])))
        if hidden:
            raise ConfigurationError(
                f"mcp_servers.{scope_id}.tool_projection.flat names {hidden}, which mcp_servers.{scope_id}.tools "
                "does not make visible. Project a tool that tools: lists or allows, or change tools:."
            )


def _not_visible(scope_id: str, spec: dict[str, Any], names: frozenset[str]) -> set[str]:
    """The *names* the scope's own ``tools:`` does not make visible (#1372).

    ``tools:`` is two things. As a list it declares the server's tools, and a
    name it does not list is not one. As a mapping it is an access policy, and
    a name the policy does not allow is hidden by it. With no ``tools:`` nothing
    is known at load. A policy that does not parse is left to the loader, which
    refuses it with its own message.
    """
    from ..domain.model.mcp_server_config import parse_tools_access_config

    tools = spec.get("tools")
    if isinstance(tools, list):
        return set(names) - {tool.get("name") for tool in tools if isinstance(tool, dict)}
    if not isinstance(tools, dict):
        return set()
    try:
        parsed = parse_tools_access_config(tools, where=f"mcp_servers.{scope_id}.tools")
    except (ValueError, TypeError):
        return set()
    if parsed is None:
        return set()
    policy = parsed.to_policy()
    return {name for name in names if not policy.is_tool_allowed(name)}


def _auth_section(full_config: dict[str, Any]) -> None:
    """Read `auth` as boot reads it, so a reload and `config check` refuse what boot refuses (#2394).

    Nothing here applies it: a reload does not change authentication.
    """
    section = full_config.get("auth")
    if not isinstance(section, dict):
        return
    try:
        from ..auth.config import parse_auth_config
    except ImportError:  # no auth component, so boot does not read the section either
        return
    parse_auth_config(section)


def check_process_config(full_config: dict[str, Any]) -> None:
    """Refuse a configuration whose process-wide sections cannot be applied, and apply none.

    A reload calls this before it stops a server, so a bad value in any
    section fails the reload with everything still running as it was.
    `apply_process_config` makes the same check first, so the sections are
    applied all together or not at all.

    Raises:
        ConfigurationError: Naming the section that is wrong.
    """
    from ..application.services.interceptor_registry import build_validator_pipeline
    from ..domain.services.tool_access_resolver import configured_topology_mode
    from .catalogue_readiness import required_catalogue

    configured_topology_mode(full_config)
    required_catalogue(full_config)
    _auth_section(full_config)
    _param_validation_required(full_config)
    _max_links_per_tenant(full_config)
    _max_response_bytes(full_config)
    _ui_resource_policies(full_config)
    _trusted_networks(full_config)
    _hot_load_trust(full_config)
    # Checked, not applied: `run_http` reads it when the server starts (#1447).
    http_graceful_shutdown_timeout(full_config)
    try:
        _concurrency_limits(full_config)
    except (TypeError, ValueError) as e:
        raise ConfigurationError(f"Invalid concurrency limit in execution or mcp_servers: {e}") from e
    try:
        _tenant_limits(full_config)
    except ValueError as e:
        raise ConfigurationError(f"Invalid execution.tenant_limits: {e}") from e
    try:
        build_validator_pipeline(_validator_specs(full_config))
    except (TypeError, ValueError) as e:
        raise ConfigurationError(f"Invalid interceptors.validators: {e}") from e
    _check_flat_projection(full_config)


def apply_process_config(full_config: dict[str, Any]) -> None:
    """Apply every process-wide section of a configuration: startup's step, and a reload's.

    `tool_access.mode`, `tool_access.required_catalogue`, `execution`,
    `headers.param_validation`, `resource_links`, `interceptors`,
    `ui_resources`, `ssrf` and the trust keys of `hot_loading`. A section that is absent is put back to its default, so
    deleting a block and reloading removes it. Checked first, so nothing is
    applied unless all of it can be.
    """
    check_process_config(full_config)
    for apply_section in _PROCESS_SECTIONS:
        apply_section(full_config)


class ServerConfigLoader(IConfigLoader):
    """IConfigLoader implementation backed by server-layer config functions.

    Used by ReloadConfigurationHandler to load and apply configuration without
    importing server-layer symbols from the application layer.

    Declares the base class rather than matching it by shape: IConfigLoader is
    an ABC, so nothing checked the two agreed while this only duck-typed it, and
    a rename on either side would have surfaced as an AttributeError at reload
    time.
    """

    def load_from_file(self, path: str) -> dict[str, Any]:
        """Load and parse a configuration file.

        Args:
            path: Path to the YAML configuration file.

        Returns:
            Parsed configuration as a dictionary.
        """
        return load_config_from_file(path)

    def check_process_config(self, full_config: dict[str, Any]) -> None:
        """Refuse a configuration whose process-wide sections cannot be applied."""
        check_process_config(full_config)

    def apply_process_config(self, full_config: dict[str, Any]) -> None:
        """Apply every process-wide section, as startup does."""
        apply_process_config(full_config)

    def declared_mcp_server_ids(self) -> frozenset[str]:
        """The servers the configuration in force declares."""
        return frozenset(_BUILT_FROM)

    def prepare_mcp_servers(self, mcp_servers_config: dict[str, Any]) -> _StagedConfig:
        """Build and check a mcp_servers section and read the stored policies; put nothing in force.

        Both can refuse a reload, and both do it here, before anything is
        stopped. See `build_config` and `_read_stored_policies`.
        """
        prepared = build_config(mcp_servers_config)
        _refuse_what_the_record_contradicts(prepared)
        prepared.stored_policies = _read_stored_policies()
        prepared.stored_l7_policies = _stored_l7_policies(set(prepared.servers))
        return prepared

    def forget_stored_policies(self, prepared: PreparedServers, mcp_server_ids: list[str]) -> None:
        """Delete the stored tool-access policies of the servers a reload removed."""
        _forget_stored_server_policies(cast(_StagedConfig, prepared), mcp_server_ids)

    def commit_mcp_servers(self, prepared: PreparedServers) -> None:
        """Put a prepared section in force, replacing the previous one's servers, groups and overlays."""
        cast(_StagedConfig, prepared).commit(replace=True)


def load_configuration(config_path: str | None = None, *, load_servers: bool = True) -> dict[str, Any]:
    """Load the configuration file, or refuse.

    Args:
        config_path: Where to read from. Without one, the CLI's order decides
            (`resolve_config_path`): `MCP_CONFIG`, then `./config.yaml`, then
            `~/.config/mcp-hangar/config.yaml`.
        load_servers: Whether to build the declared servers as well as read the
            file. **Bootstrap passes False**, and the reason is not tidiness:
            building a server reaches for the runtime, and the runtime is a
            singleton that takes the storage backend *at construction* because
            it is frozen afterwards. Loading servers here therefore built the
            runtime before the backend had been selected, so a gateway with a
            storage backend and any server in `config.yaml` silently got the
            in-memory config repository -- no durable fleet, nothing for
            recovery to read, and one `fleet_writer_absent` log line that reads
            like a configuration choice rather than a defect.

    Returns:
        Full configuration dictionary

    Raises:
        MissingConfigFileError: If the file is not a readable regular file.
            There is no fallback: a missing file used to boot a built-in demo
            configuration with every `hangar_*` tool and none of the operator's
            pins, policies or auth, so a typo in `--config` served an
            ungoverned gateway (#1650).
    """
    # Here, not at the top: the `cli` package imports the command modules.
    from .cli.config_path import ConfigPathSource, ResolvedConfigPath, require_config_file, resolve_config_path

    if config_path is None:
        resolved = resolve_config_path()
    else:
        resolved = ResolvedConfigPath(Path(config_path), ConfigPathSource.ARGUMENT)
    source = str(require_config_file(resolved))

    logger.info("loading_config_from_file", config_path=source)
    return apply_configuration(_read_config_file(source), source=source, load_servers=load_servers)


def apply_configuration(config: Any, *, source: str, load_servers: bool = True) -> dict[str, Any]:
    """Check one configuration and apply its process-wide sections.

    The one function a configuration goes through, whether it was read from a
    file or handed to `bootstrap(config_dict=...)`. The file path used to be
    the only caller: the dict path merged the caller's dict into whatever
    `MCP_CONFIG` or `./config.yaml` held and applied none of this, so a dict's
    `tool_access.mode`, `execution`, `headers.param_validation`,
    `resource_links`, `interceptors` and `ui_resources` were dropped without a
    word, and so was the schema check (#1415). Every other section is read
    further into `bootstrap()` from the dict this returns, on both paths.

    What stays with the file: reading it, and watching it for reload. No
    setting resolves a relative path against the file's directory -- each
    reader opens it as given, so relative to the working directory -- and a
    dict resolves it the same way.

    Args:
        config: The parsed document or the caller's dict. Not mutated.
        source: What to name in errors and warnings: a path, or `config_dict`.
        load_servers: Whether to build the declared servers too; see
            `load_configuration` for why bootstrap passes False.

    Returns:
        The checked, interpolated configuration.
    """
    full_config = prepare_config(config, source=source)
    apply_process_config(full_config)
    if load_servers:
        load_config(full_config.get("mcp_servers", {}))
    return full_config
