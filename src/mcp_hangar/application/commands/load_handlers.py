"""Command handlers for hot-loading mcp_servers from the registry."""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ...domain.contracts.command import CommandHandler
from ...domain.contracts.event_bus import IEventBus
from ...domain.contracts.installer import IPackageInstaller
from ...domain.contracts.registry import IRegistryClient, ServerDetails
from ...domain.events import McpServerHotLoaded, McpServerHotUnloaded, McpServerLoadAttempted, McpServerLoadFailed
from ...domain.exceptions import (
    McpServerNotHotLoadedError,
    MissingSecretsError,
    RegistryAmbiguousSearchError,
    RegistryServerNotFoundError,
    UnverifiedMcpServerError,
)
from ...domain.model.mcp_server_config import parse_tools_access_config
from ...domain.security.hot_load_trust import HotLoadTrust
from ...domain.services import get_tool_access_resolver
from ...domain.services.tool_access_resolver import is_front_door
from ...domain.value_objects import RESERVED_MCP_SERVER_IDS, ToolAccessPolicy, reserved_mcp_server_id_message
from ...infrastructure.runtime_store import LoadMetadata, RuntimeMcpServerStore
from ...logging_config import get_logger
from ...redactor import OutputRedactor
from ..ports.log_buffers import ILogBuffers
from ..ports.stored_policies import IStoredToolAccessPolicies
from ..services.package_resolver import PackageResolver
from ..services.registry_ids import sanitize_mcp_server_id
from ..services.secrets_resolver import SecretsResolver
from .commands import LoadMcpServerCommand, UnloadMcpServerCommand

logger = get_logger(__name__)

#: What a load answers on a front door (#2100). The front door lists and routes
#: only the servers the configuration declares: a hot-loaded server cannot be
#: pinned, withheld or given a per-tenant policy, because those are declared on
#: the server's entry in the file, and it lives on one replica only. Said rather
#: than left for the caller to find as a `-32601`.
FRONT_DOOR_WARNING = (
    "This gateway is a front door (`tool_access.mode: front_door`): a hot-loaded server's tools are not "
    "listed on it, and a call of one answers -32601. Declare the server in config.yaml to serve it there."
)


def _front_door_warnings() -> list[str]:
    """The warning a load carries on a front door, read per load so a reload that changes the mode applies."""
    return [FRONT_DOOR_WARNING] if is_front_door() else []


@dataclass
class LoadResult:
    """Result of loading a mcp_server.

    Attributes:
        status: Result status ("loaded", "already_loaded", "failed", "missing_secrets").
        mcp_server_id: McpServer ID if loaded.
        mcp_server_name: Server name from registry.
        tools: List of tool summaries if loaded.
        message: Human-readable message.
        warnings: List of warnings.
        instructions: Optional instructions (e.g., for missing secrets).
    """

    status: str
    mcp_server_id: str | None = None
    mcp_server_name: str | None = None
    tools: list[dict[str, Any]] | None = None
    message: str = ""
    warnings: list[str] | None = None
    instructions: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        result: dict[str, Any] = {
            "status": self.status,
            "message": self.message,
        }
        if self.mcp_server_id:
            result["mcp_server_id"] = self.mcp_server_id
        if self.mcp_server_name:
            result["mcp_server_name"] = self.mcp_server_name
        if self.tools is not None:
            result["tools"] = self.tools
        if self.warnings:
            result["warnings"] = self.warnings
        if self.instructions:
            result["instructions"] = self.instructions
        return result


class LoadMcpServerHandler(CommandHandler):
    """Handler for LoadMcpServerCommand.

    Loads a mcp_server from the registry, installs it, and makes it available.
    """

    def __init__(
        self,
        registry_client: IRegistryClient,
        package_resolver: PackageResolver,
        secrets_resolver: SecretsResolver,
        installers: list[IPackageInstaller],
        runtime_store: RuntimeMcpServerStore,
        event_bus: IEventBus,
        mcp_server_factory: Callable[..., Any],
        mcp_server_repository: Any,
        approval_gate_available: Callable[[], bool] | None = None,
        log_buffers: ILogBuffers | None = None,
        trust: Callable[[], HotLoadTrust] | None = None,
        peer_key_names: Callable[[], Awaitable[dict[str, str]]] | None = None,
        stored_policies: IStoredToolAccessPolicies | None = None,
    ):
        """Initialize the handler.

        Args:
            registry_client: Client for the MCP registry.
            package_resolver: Resolver for selecting best package.
            secrets_resolver: Resolver for environment secrets.
            installers: List of package installers.
            runtime_store: Store for hot-loaded mcp_servers.
            event_bus: Event bus for publishing events.
            mcp_server_factory: Factory function to create McpServer instances.
            mcp_server_repository: Repository for checking existing mcp_servers.
            approval_gate_available: Asked at load time whether the approval
                gate is reachable. This is the runtime half of the startup
                check in `server/bootstrap/reachability.py`, which cannot see a
                policy registered after boot. Omitted means "no gate": a load
                that asks for approval is then refused rather than registering
                a policy nothing can enforce. Callable rather than a bool
                because hot-loading is initialised before the gate is attached
                to the context.
            log_buffers: Where a loaded server gets the log buffer its output is
                read from. Omitted means none is attached, and the server's
                output reaches no log -- which is what the hot-load path did
                before #1506.
            trust: Asked once per load for the operator's decisions about
                hot-loaded servers (`hot_loading` in `config.yaml`): which
                entries are verified, whether `force_unverified` may load one
                that is not, and which secrets each may receive. A callable so that a reload applies to
                the next load. Omitted means the default, which allows nothing:
                every entry is unverified and no secret is delivered to any server.
            peer_key_names: Reads the peer-key name record. A hot-loaded server
                never writes a configuration row, so the record is checked here:
                a recorded name belongs to a key-pinned server (ADR-030 §9).
                Omitted means no record, as on a gateway without durable storage.
            stored_policies: Told of the loaded server, so a stored tool-access
                row an earlier server left under the id does not govern it
                (#2237). Omitted means such a row does.
        """
        self._registry_client = registry_client
        self._package_resolver = package_resolver
        self._secrets_resolver = secrets_resolver
        self._installers = {i.registry_type: i for i in installers}
        self._runtime_store = runtime_store
        self._event_bus = event_bus
        self._mcp_server_factory = mcp_server_factory
        self._mcp_server_repository = mcp_server_repository
        self._approval_gate_available = approval_gate_available
        self._log_buffers = log_buffers
        self._trust = trust or HotLoadTrust
        self._peer_key_names = peer_key_names
        self._stored_policies = stored_policies

    def _attach_log_buffer(self, mcp_server_id: str, mcp_server: Any) -> None:
        """Give the loaded server the log buffer its output is read from.

        Called before the server is started: the stderr reader that fills the
        buffer is spawned while the client is created, and only when a buffer is
        set by then. A hot-loaded server was given none at all, so no reader was
        ever started for it and `GET /api/mcp_servers/{id}/logs` served an empty
        list for a running server (#1506).

        Through the port because a command handler may not reach the buffer
        registry, which `.importlinter` puts a layer above it. No port wired
        means no buffer, which is what this path did before.

        Args:
            mcp_server_id: The id the buffer is registered under.
            mcp_server: The freshly built aggregate, not yet started.
        """
        if self._log_buffers is None:
            return
        if self._log_buffers.attach(mcp_server_id, mcp_server):
            logger.info("log_buffer_attached_to_mcp_server", mcp_server_id=mcp_server_id)

    def _build_tool_policy(self, command: LoadMcpServerCommand) -> ToolAccessPolicy | None:
        """Build the loaded server's tool access policy, if it declared one.

        Built through the same parser the YAML surface uses rather than
        assembled here: two surfaces hand-building the same policy is how
        `approval_list` came to exist at one and not at the other -- #684 fixed
        that inside the config parser, and #685 is the same divergence one layer
        out. The old code here also only looked at allow/deny, so a load asking
        for approval alone built no policy at all.

        Called before anything is installed or started. It used to run after
        the server was already in the runtime store, so a policy that failed to
        parse left the server loaded with no policy at all (#1718).

        Raises:
            ValueError: When a list is not a list of patterns.
        """
        tools_config = parse_tools_access_config(
            {
                "allow_list": [] if command.allow_tools is None else command.allow_tools,
                "deny_list": [] if command.deny_tools is None else command.deny_tools,
                "approval_list": [] if command.approval_tools is None else command.approval_tools,
            }
        )
        return None if tools_config is None else tools_config.to_policy()

    def _register_tool_policy(self, mcp_server_id: str, policy: ToolAccessPolicy | None) -> None:
        """Drop a policy stored for an earlier server (#2237); register the one `_build_tool_policy` built, if any."""
        if self._stored_policies is not None:
            self._stored_policies.hot_loaded(mcp_server_id)
        if policy is None:
            return

        get_tool_access_resolver().set_mcp_server_policy(mcp_server_id, policy)
        logger.debug(
            "hot_loaded_mcp_server_tool_policy_set",
            mcp_server_id=mcp_server_id,
            has_allow_list=bool(policy.allow_list),
            has_deny_list=bool(policy.deny_list),
            has_approval_list=bool(policy.approval_list),
        )

    @staticmethod
    def _refuse_a_reserved_id(*candidates: str) -> "LoadResult | None":
        """Refuse a load that names, or would register a server under, an id Hangar uses internally."""
        mcp_server_id = next((c for c in candidates if c in RESERVED_MCP_SERVER_IDS), None)
        if mcp_server_id is None:
            return None
        return LoadResult(
            status="failed",
            mcp_server_id=mcp_server_id,
            message=reserved_mcp_server_id_message(mcp_server_id),
        )

    def _refuse_gating_without_a_gate(self, command: LoadMcpServerCommand) -> "LoadResult | None":
        """Refuse a load that would register an approval policy nothing enforces.

        A gated tool on a gateway with no approval gate is listed, called and
        executed with no human in it, while the deployment believes otherwise --
        strictly worse than the load failing. This is the rule
        `server/bootstrap/reachability.py` applies to a configured policy,
        asked at the only moment a runtime policy exists.
        """
        if not command.approval_tools or self._approval_gate_reachable():
            return None
        return LoadResult(
            status="failed",
            mcp_server_name=command.name,
            message=(
                "approval_tools was requested but no approval gate is configured; "
                "the tools would execute unapproved. Configure `approvals` on this "
                "deployment, or load without approval_tools."
            ),
        )

    def _approval_gate_reachable(self) -> bool:
        """Whether a gated tool would actually be held for a human.

        A probe that raises is read as "not reachable": the point of asking is
        to refuse when the answer is not a confident yes.
        """
        if self._approval_gate_available is None:
            return False
        try:
            return bool(self._approval_gate_available())
        except Exception as e:  # noqa: BLE001 -- an unanswerable probe is a No
            logger.warning("approval_gate_probe_failed", error=str(e))
            return False

    @staticmethod
    def _refuse_unless_verified(server: ServerDetails, command: LoadMcpServerCommand, trust: HotLoadTrust) -> list[str]:
        """Raise unless the entry is verified or the operator lets this call force it; return the warnings.

        Verified needs both: a namespace the operator trusts, which is what
        says who wrote the entry, and the registry still listing it as
        active, so a deprecated or deleted entry is not loaded on the strength
        of its namespace alone. `status: active` on its own is carried by
        every published entry and verifies nothing. `force_unverified` is the
        caller's argument, so it counts only where the operator has said it
        may.

        Raises:
            UnverifiedMcpServerError: When it is neither.
        """
        trusted = trust.is_trusted(server.id)
        if not (trusted and server.is_published) and not (command.force_unverified and trust.allow_force_unverified):
            raise UnverifiedMcpServerError(
                server.id,
                force_ignored=command.force_unverified and not trust.allow_force_unverified,
                published=server.is_published,
                trusted=trusted,
            )
        warnings = []
        if not trusted:
            warnings.append(f"McpServer {server.name!r} is not in a trusted namespace")
        if not server.is_published:
            warnings.append(f"McpServer {server.name!r} is not active in the registry")
        return warnings

    async def handle(self, command: LoadMcpServerCommand) -> LoadResult:
        """Handle the load mcp_server command.

        Args:
            command: The command to handle.

        Returns:
            LoadResult with status and details.
        """
        start_time = time.perf_counter()
        warnings: list[str] = []
        # Once, so the whole load is decided under one configuration.
        trust = self._trust()

        self._event_bus.publish(
            McpServerLoadAttempted(
                mcp_server_name=command.name,
                user_id=command.user_id,
            )
        )

        try:
            # Before anything is downloaded or started.
            refusal = self._refuse_gating_without_a_gate(command)
            if refusal is not None:
                return refusal
            # Raises on an invalid list, and so refuses the load, before
            # anything is downloaded or started.
            tool_policy = self._build_tool_policy(command)

            # Check both original name and sanitized version
            sanitized_name = sanitize_mcp_server_id(command.name)

            if self._runtime_store.exists(command.name) or self._runtime_store.exists(sanitized_name):
                return LoadResult(
                    status="already_loaded",
                    mcp_server_id=sanitized_name,
                    message=f"McpServer '{command.name}' is already loaded",
                    warnings=_front_door_warnings() or None,
                )

            if self._mcp_server_repository.exists(command.name) or self._mcp_server_repository.exists(sanitized_name):
                return LoadResult(
                    status="already_loaded",
                    mcp_server_id=sanitized_name,
                    message=f"McpServer '{command.name}' is already configured (not hot-loaded)",
                )

            recorded = await self._peer_key_names() if self._peer_key_names is not None else {}
            if command.name in recorded or sanitized_name in recorded:
                return LoadResult(
                    status="failed",
                    mcp_server_id=sanitized_name,
                    message=f"McpServer '{command.name}' is in the peer-key name record; it cannot be hot-loaded",
                )

            server = await self._find_server(command.name)

            # The id registered is the registry entry's, sanitized, not the name
            # asked for; both are checked. Before secrets, install and start, and
            # before `_register_tool_policy`, which would otherwise write the
            # gateway-wide floor (#2204).
            reserved = self._refuse_a_reserved_id(sanitized_name, sanitize_mcp_server_id(server.id))
            if reserved is not None:
                return reserved

            warnings.extend(self._refuse_unless_verified(server, command, trust))
            warnings.extend(_front_door_warnings())

            # Keyed on the exact registry name: the sanitized id is lossy, and
            # a colliding name would otherwise inherit another server's secrets.
            secrets_result = self._secrets_resolver.resolve(
                server.required_env_vars,
                server.id,
                allowed=trust.allowed_secrets(server.id),
            )

            # Create redactor with resolved secrets for error message sanitization
            redactor = OutputRedactor(known_secrets=secrets_result.resolved)

            if not secrets_result.all_resolved:
                instructions = self._secrets_resolver.get_missing_instructions(secrets_result, server.id)
                return LoadResult(
                    status="missing_secrets",
                    mcp_server_name=server.name,
                    # Names from the registry entry, so each is quoted and escaped.
                    message=f"Missing required secrets: {', '.join(map(repr, secrets_result.missing))}",
                    instructions=instructions,
                )

            package = self._package_resolver.resolve(server.packages)
            if package is None:
                return LoadResult(
                    status="failed",
                    mcp_server_name=server.name,
                    message="No compatible package found (missing runtime?)",
                    warnings=[
                        f"Available packages: {[p.registry_type for p in server.packages]}",
                        f"Available runtimes: {self._package_resolver.get_available_runtimes()}",
                    ],
                )

            installer = self._installers.get(package.registry_type)
            if installer is None:
                return LoadResult(
                    status="failed",
                    mcp_server_name=server.name,
                    message=f"No installer available for package type: {package.registry_type}",
                )

            installed = await installer.install(package)

            # Sanitize mcp_server ID (registry IDs may contain dots/slashes)
            mcp_server_id = sanitize_mcp_server_id(server.id)

            mcp_server = self._mcp_server_factory(
                mcp_server_id=mcp_server_id,
                mode=installed.mode.value,
                command=installed.command,
                env={**installed.env, **secrets_result.resolved},
                # Not the gateway's environment: the entry's author is not
                # the operator, so only the base and `hot_loading.inherit_env`.
                inherit_env_names=trust.inherited_env_names(),
            )

            # Before `ensure_ready()`, which is what starts the process.
            self._attach_log_buffer(mcp_server_id, mcp_server)

            try:
                mcp_server.ensure_ready()
            except Exception:  # noqa: BLE001 -- fault-barrier: cleanup installed package on startup failure, then re-raise
                # Cleanup installed package on startup failure
                if installed.cleanup:
                    try:
                        installed.cleanup()
                    except Exception:  # noqa: BLE001 -- fault-barrier: cleanup failure must not mask startup error
                        pass
                raise

            tools = mcp_server.get_tool_names()

            metadata = LoadMetadata(
                loaded_at=datetime.now(),
                loaded_by=command.user_id,
                source=f"registry:{server.id}",
                verified=trust.is_trusted(server.id) and server.is_published,
                ephemeral=True,
                server_id=server.id,
                cleanup=installed.cleanup,
            )
            self._runtime_store.add(mcp_server, metadata)

            self._register_tool_policy(mcp_server_id, tool_policy)

            duration_ms = (time.perf_counter() - start_time) * 1000

            self._event_bus.publish(
                McpServerHotLoaded(
                    mcp_server_id=mcp_server_id,
                    mcp_server_name=server.name,
                    source=f"registry:{server.id}",
                    verified=trust.is_trusted(server.id) and server.is_published,
                    user_id=command.user_id,
                    tools_count=len(tools),
                    load_duration_ms=duration_ms,
                )
            )

            return LoadResult(
                status="loaded",
                mcp_server_id=mcp_server_id,
                mcp_server_name=server.name,
                tools=[{"name": t} for t in tools],
                message=f"Successfully loaded {server.name!r} with {len(tools)} tools",
                warnings=warnings if warnings else None,
            )

        except (UnverifiedMcpServerError, MissingSecretsError):
            raise

        except Exception as e:  # noqa: BLE001 -- fault-barrier: catch-all for error event publishing, then re-raise
            # Redact secrets from error message if redactor exists
            error_reason = str(e)
            try:
                error_reason = redactor.redact(error_reason)
            except NameError:
                # Redactor not yet created (failed before secrets resolution)
                pass

            self._event_bus.publish(
                McpServerLoadFailed(
                    mcp_server_name=command.name,
                    reason=error_reason,
                    user_id=command.user_id,
                    error_type=type(e).__name__,
                )
            )
            raise

    async def _find_server(self, name: str) -> ServerDetails:
        """Find a server by name or ID.

        Args:
            name: Server name or ID.

        Returns:
            Server details.

        Raises:
            RegistryServerNotFoundError: If server not found.
            RegistryAmbiguousSearchError: If multiple servers match.
        """
        # `fresh`: the answer decides whether the load is verified, so a
        # cached `active` must not outlive a deprecation.
        server = await self._registry_client.get_server(name, fresh=True)
        if server is not None:
            return server

        results = await self._registry_client.search(name, limit=5)
        if not results:
            raise RegistryServerNotFoundError(name)

        if len(results) == 1:
            server = await self._registry_client.get_server(results[0].id, fresh=True)
            if server is not None:
                return server
            raise RegistryServerNotFoundError(name)

        exact_match = next((r for r in results if r.id == name or r.name.lower() == name.lower()), None)
        if exact_match:
            server = await self._registry_client.get_server(exact_match.id, fresh=True)
            if server is not None:
                return server

        raise RegistryAmbiguousSearchError(name, [r.name for r in results])


class UnloadMcpServerHandler(CommandHandler):
    """Handler for UnloadMcpServerCommand.

    Unloads a hot-loaded mcp_server and cleans up resources.
    """

    def __init__(
        self,
        runtime_store: RuntimeMcpServerStore,
        event_bus: IEventBus,
        log_buffers: ILogBuffers | None = None,
        stored_policies: IStoredToolAccessPolicies | None = None,
    ):
        """Initialize the handler.

        Args:
            runtime_store: Store for hot-loaded mcp_servers.
            event_bus: Event bus for publishing events.
            log_buffers: Where the unloaded server's log buffer is released.
                Omitted means none is, and its output stays registered under an
                id that is free again -- what unloading did before #1506.
            stored_policies: Where the unloaded server's stored tool-access
                policies are forgotten (#2298). Omitted means none are, and the
                next restart replays them onto a server loaded under the id.
        """
        self._runtime_store = runtime_store
        self._event_bus = event_bus
        self._log_buffers = log_buffers
        self._stored_policies = stored_policies

    def handle(self, command: UnloadMcpServerCommand) -> dict[str, Any]:
        """Handle the unload mcp_server command.

        Args:
            command: The command to handle.

        Returns:
            Dictionary with unload result.

        Raises:
            McpServerNotHotLoadedError: If mcp_server is not hot-loaded.
        """
        entry = self._runtime_store.get(command.mcp_server_id)
        if entry is None:
            raise McpServerNotHotLoadedError(command.mcp_server_id)

        mcp_server, metadata = entry

        try:
            mcp_server.shutdown()
        except Exception as e:  # noqa: BLE001 -- fault-barrier: shutdown failure must not prevent cleanup
            logger.warning(
                "mcp_server_shutdown_error",
                mcp_server_id=command.mcp_server_id,
                error=str(e),
            )

        if metadata.cleanup:
            try:
                metadata.cleanup()
            except Exception as e:  # noqa: BLE001 -- fault-barrier: cleanup callback failure must not prevent unload
                logger.warning(
                    "mcp_server_cleanup_error",
                    mcp_server_id=command.mcp_server_id,
                    error=str(e),
                )

        self._runtime_store.remove(command.mcp_server_id)

        # The buffer registry is a process-wide dict, and the removal above does
        # not reach it: the unloaded server's output stayed registered under an
        # id that is free again, for the life of the process (#1506). After the
        # removal, so nothing can read the server from the store and find its
        # log already gone.
        if self._log_buffers is not None:
            self._log_buffers.release(command.mcp_server_id)
            logger.info("log_buffer_released", mcp_server_id=command.mcp_server_id)

        # Its policies go with it: the id is free for a later server, which
        # must not inherit them (#1028), now or after a restart (#2298).
        resolver = get_tool_access_resolver()
        resolver.remove_mcp_server_policy(command.mcp_server_id)
        if self._stored_policies is not None:
            self._stored_policies.forget(command.mcp_server_id)

        lifetime_seconds = metadata.lifetime_seconds()

        self._event_bus.publish(
            McpServerHotUnloaded(
                mcp_server_id=command.mcp_server_id,
                user_id=command.user_id,
                lifetime_seconds=lifetime_seconds,
            )
        )

        return {
            "unloaded": command.mcp_server_id,
            "lifetime_seconds": round(lifetime_seconds, 1),
        }
