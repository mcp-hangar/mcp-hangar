"""Authentication and Authorization bootstrap.

Initializes auth components based on configuration and wires them together.
This is the composition root for auth infrastructure.
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import structlog

from mcp_hangar.auth.config import AuthConfig, OIDCIssuerConfig, RoleAssignment
from mcp_hangar.auth.infrastructure.api_key_authenticator import ApiKeyAuthenticator, InMemoryApiKeyStore
from mcp_hangar.auth.infrastructure.jwt_authenticator import (
    JWKSTokenValidator,
    JWTAuthenticator,
    MultiIssuerTokenValidator,
    OIDCConfig,
)
from mcp_hangar.auth.infrastructure.middleware import AuthenticationMiddleware, AuthorizationMiddleware
from mcp_hangar.auth.infrastructure.opa_authorizer import CombinedAuthorizer, OPAAuthorizer
from mcp_hangar.auth.infrastructure.rate_limiter import AuthRateLimitConfig, AuthRateLimiter
from mcp_hangar.auth.infrastructure.rbac_authorizer import InMemoryRoleStore, RBACAuthorizer
from mcp_hangar.domain.contracts.authentication import IApiKeyStore, IAuthenticator
from mcp_hangar.domain.contracts.authorization import CONFIG_ROLE_ASSIGNER, IAuthorizer, IRoleStore, assigner_rank

logger = structlog.get_logger(__name__)


def apply_config_role_assignments(
    role_store: IRoleStore, assignments: list[RoleAssignment], reconcile: bool = True
) -> None:
    """Apply ``auth.role_assignments`` under `CONFIG_ROLE_ASSIGNER`, then, if *reconcile*, revoke what it dropped."""
    for assignment in assignments:
        if not assignment.principal or not assignment.role:
            logger.warning(
                "skipping_invalid_role_assignment",
                principal=assignment.principal,
                role=assignment.role,
            )
            continue

        try:
            role_store.assign_role(
                principal_id=assignment.principal,
                role_name=assignment.role,
                scope=assignment.scope,
                assigned_by=CONFIG_ROLE_ASSIGNER,
            )
            logger.debug(
                "role_assigned_from_config",
                principal=assignment.principal,
                role=assignment.role,
                scope=assignment.scope,
            )
        except ValueError as e:
            logger.warning(
                "role_assignment_failed",
                principal=assignment.principal,
                role=assignment.role,
                error=str(e),
            )
    if reconcile:
        reconcile_config_role_assignments(role_store, assignments)


def reconcile_config_role_assignments(role_store: IRoleStore, assignments: list[RoleAssignment]) -> None:
    """Bring the grants the config file owns in line with ``auth.role_assignments``.

    Run after the file's entries were applied under `CONFIG_ROLE_ASSIGNER`. A
    durable store kept every grant the file ever made, so a line removed from
    the file left its role in force (#2052). A grant recorded against the
    file and no longer listed is now revoked. A grant made by anyone else --
    the API, ``bootstrap-admin`` -- is never touched. An untracked grant, which
    every store wrote before the file was tagged, cannot be told apart from an
    API grant, so it is kept and named in a warning instead.

    An entry counts as listed when it names a principal and a role, whether or
    not applying it succeeded: a line still in the file never loses its grant.
    """
    listed = {(a.principal, a.role, a.scope) for a in assignments if a.principal and a.role}
    for row in role_store.list_role_assignments():
        key = (row["principal_id"], row["role_name"], row["scope"])
        if key in listed:
            continue
        rank = assigner_rank(row["assigned_by"])
        if rank == 1:
            role_store.revoke_role(*key, revoked_by=CONFIG_ROLE_ASSIGNER)
            logger.info("config_role_assignment_revoked", principal=key[0], role=key[1], scope=key[2])
        elif rank == 0:
            logger.warning(
                "untracked_role_assignment_not_in_config",
                principal=key[0],
                role=key[1],
                scope=key[2],
                detail=(
                    "This grant predates source tracking, so it may have come from auth.role_assignments "
                    "or from the API. It is kept. If it was a config entry you removed, revoke it with "
                    "DELETE /api/auth/roles/revoke and a body naming principal_id, role_name and scope; "
                    "to keep it and silence this warning, assign it again through POST /api/auth/roles/assign "
                    "or list it in auth.role_assignments."
                ),
            )


def _create_storage_backends(
    config: AuthConfig,
    event_publisher: Callable | None = None,
    event_store=None,
    event_bus=None,
    persistence_backend: Any = None,
) -> tuple[IApiKeyStore, IRoleStore, Any]:
    """Create storage backends based on configuration.

    Args:
        config: Auth configuration with storage settings.
        event_publisher: Optional callback for publishing domain events.
            For CQRS integration, pass EventBus.publish.
        event_store: Optional event store for event_sourcing driver.
        event_bus: Optional event bus for event_sourcing driver.
        persistence_backend: The one storage backend, when `persistence.backend`
            selected one. It supplies all three stores together, which is the
            point: this function used to pick them per driver and could return
            `None` for the tool-access policy store, silently disabling policy
            management and its startup replay. A backend cannot do that -- it is
            refused unless it serves every concern.

    Returns:
        Tuple of (api_key_store, role_store, tap_store).

    Raises:
        ValueError: If unknown storage driver is specified.
    """
    if persistence_backend is not None:
        logger.info("auth_storage_from_persistence_backend")
        return (
            persistence_backend.api_key_store(),
            persistence_backend.role_store(),
            persistence_backend.tool_access_policy_store(),
        )

    driver = config.storage.driver.lower()

    if driver == "memory":
        logger.info("auth_storage_memory", warning="Data will be lost on restart")
        api_key_store: IApiKeyStore = InMemoryApiKeyStore()
        role_store: IRoleStore = InMemoryRoleStore()
        tap_store: Any = None

    elif driver == "event_sourcing":
        from mcp_hangar.auth.infrastructure.event_sourced_store import EventSourcedApiKeyStore, EventSourcedRoleStore

        if event_store is None:
            raise ValueError("event_sourcing driver requires event_store to be provided")

        logger.info("auth_storage_event_sourcing")

        api_key_store = EventSourcedApiKeyStore(
            event_store=event_store,
            event_publisher=event_bus,
        )
        role_store = EventSourcedRoleStore(
            event_store=event_store,
            event_publisher=event_bus,
        )
        tap_store = None

    elif driver == "sqlite":
        from mcp_hangar.auth.infrastructure.sqlite_store import SQLiteApiKeyStore, SQLiteRoleStore

        # Ensure directory exists
        db_path = Path(config.storage.path)
        db_path.parent.mkdir(parents=True, exist_ok=True)

        logger.info("auth_storage_sqlite", path=str(db_path))

        sqlite_api_key_store = SQLiteApiKeyStore(db_path, event_publisher=event_publisher)
        sqlite_api_key_store.initialize()
        api_key_store = sqlite_api_key_store

        sqlite_role_store = SQLiteRoleStore(db_path, event_publisher=event_publisher)
        sqlite_role_store.initialize()
        role_store = sqlite_role_store

        from mcp_hangar.auth.infrastructure.sqlite_tap_store import SQLiteToolAccessPolicyStore

        tap_store = SQLiteToolAccessPolicyStore(db_path)

    elif driver == "postgresql" or driver == "postgres":
        from mcp_hangar.auth.infrastructure.postgres_store import (
            PostgresApiKeyStore,
            PostgresRoleStore,
        )
        from mcp_hangar.infrastructure.persistence.database_common import (
            PostgresConfig,
            PostgresConnectionFactory,
        )

        logger.info(
            "auth_storage_postgresql",
            host=config.storage.host,
            port=config.storage.port,
            database=config.storage.database,
        )

        # The shared factory, not a second one owned by auth. There were two
        # implementations of "pool psycopg2 connections" -- this one and an
        # identical private copy in `postgres_store` -- which is how a backend
        # ends up configured differently depending on which door you came
        # through (#779). One place knows psycopg2; every store depends on the
        # `IConnectionFactory` port.
        connection_factory = PostgresConnectionFactory(
            PostgresConfig(
                host=config.storage.host,
                port=config.storage.port,
                database=config.storage.database,
                user=config.storage.user,
                password=config.storage.password,
                min_connections=config.storage.min_connections,
                max_connections=config.storage.max_connections,
            )
        )

        pg_api_key_store = PostgresApiKeyStore(connection_factory, event_publisher=event_publisher)
        pg_api_key_store.initialize()
        api_key_store = pg_api_key_store

        pg_role_store = PostgresRoleStore(connection_factory, event_publisher=event_publisher)
        pg_role_store.initialize()
        role_store = pg_role_store

        # Was `None`, which made this branch the only durable driver that served
        # no tool-access policies at all: a deployment on
        # `auth.storage.driver: postgresql` died at startup on
        # `relation "tool_access_policies" does not exist`. The sqlite branch a
        # few lines up always built its own; this one was simply missing.
        from mcp_hangar.infrastructure.persistence.backends.postgresql.tool_access_policy_store import (
            PostgresToolAccessPolicyStore,
        )

        pg_tap_store = PostgresToolAccessPolicyStore(connection_factory)
        pg_tap_store.initialize()
        tap_store = pg_tap_store

    else:
        raise ValueError(
            f"Unknown auth storage driver: {driver}. Use 'memory', 'event_sourcing', 'sqlite', or 'postgresql'."
        )

    return api_key_store, role_store, tap_store


class AuthComponents:
    """Container for initialized auth components.

    Provides access to all auth infrastructure for use by the application.

    Attributes:
        authn_middleware: Authentication middleware.
        authz_middleware: AuthorizationMiddleware.
        api_key_store: API key storage (for key management).
        role_store: Role storage (for role management).
        tap_store: Tool access policy storage (for TAP management).
        oidc_issuer: OIDC issuer URL when Bearer/OIDC auth is configured; empty string otherwise.
            Used to populate the PRM endpoint and WWW-Authenticate header (RFC 9728).
            For multi-issuer configs this holds the first trusted issuer for backward
            compatibility; a later slice migrates consumers to ``oidc_issuers``.
        oidc_issuers: All trusted OIDC issuer URLs when Bearer/OIDC auth is configured.
            Empty list when OIDC is disabled or unconfigured.
        oidc_resource_uri: Configured public resource URI (from auth.oidc.resource_uri).
            When set, overrides Host-derived URL in PRM / WWW-Authenticate responses.
    """

    def __init__(
        self,
        authn_middleware: AuthenticationMiddleware,
        authz_middleware: AuthorizationMiddleware,
        api_key_store: IApiKeyStore | None = None,
        role_store: IRoleStore | None = None,
        tap_store: Any | None = None,
        oidc_issuer: str = "",
        oidc_issuers: list[str] | None = None,
        oidc_resource_uri: str = "",
    ):
        self.authn_middleware = authn_middleware
        self.authz_middleware = authz_middleware
        self.api_key_store = api_key_store
        self.role_store = role_store
        self.tap_store = tap_store
        self.oidc_issuer = oidc_issuer
        self.oidc_issuers = oidc_issuers if oidc_issuers is not None else []
        self.oidc_resource_uri = oidc_resource_uri

    @property
    def enabled(self) -> bool:
        """Check if auth is enabled (has any authenticators)."""
        return len(self.authn_middleware._authenticators) > 0 or not self.authn_middleware._allow_anonymous


class NullAuthComponents(AuthComponents):
    """Null auth components for when auth is disabled.

    All authentication succeeds with system principal.
    All authorization is granted.
    """

    def __init__(self):
        from mcp_hangar.domain.value_objects import Principal

        class NullAuthenticator:
            def supports(self, request):
                return True

            def authenticate(self, request):
                return Principal.system()

        class NullAuthorizer:
            def authorize(self, request):
                from mcp_hangar.domain.contracts.authorization import AuthorizationResult

                return AuthorizationResult.allow(reason="auth_disabled")

        super().__init__(
            authn_middleware=AuthenticationMiddleware([NullAuthenticator()], allow_anonymous=True),
            authz_middleware=AuthorizationMiddleware(NullAuthorizer()),
        )

    @property
    def enabled(self) -> bool:
        return False


def _replay_tap_policies(tap_store: Any, stamps_now: Mapping[str, str | None] | None = None) -> None:
    """Replay persisted TAP policies into the in-memory ToolAccessResolver on startup.

    Reads all rows from the policy store and applies them to the
    ToolAccessResolver singleton so runtime enforcement is consistent with the
    persisted state after a server restart.

    This runs *after* the YAML config has registered its policies -- config
    loading is at the top of ``bootstrap()``, this is inside ``load_components``
    below it -- and ``set_*_policy`` overwrites rather than merges. So a replay
    that reconstructs a policy from fewer fields than the resolver already holds
    does not merely fail to add: it deletes. Rebuilding from ``allow_list`` and
    ``deny_list`` alone is how a tool gated in YAML came back ungated after a
    restart, with the startup reachability check seeing nothing left to demand
    the gate (#915).

    Two things stop that now. The store carries the approval fields, so a row
    written by this version round-trips whole; and a row written by an older one
    -- where those columns are NULL and the gate would still read as empty --
    carries the resolver's existing gate forward instead of erasing it.

    A row of a server's scope applies only to the server it was written for
    (#2331), and not to one created since (#2237); see `apply_stored_policy`.

    Args:
        tap_store: The policy store to replay from.
        stamps_now: The stamp of the server the file declares under each id,
            read before a reload took the resolver lock; looked up per row
            when None.
    """
    from mcp_hangar.auth.policy_projection import apply_stored_policy, declared_row_stamp
    from mcp_hangar.domain.services.tool_access_resolver import ToolAccessResolver

    try:
        from mcp_hangar.domain.services.tool_access_resolver import get_tool_access_resolver

        resolver = get_tool_access_resolver()
    except ImportError:
        from mcp_hangar.domain.services import tool_access_resolver as _tap_module

        resolver = getattr(_tap_module, "_resolver", None) or ToolAccessResolver()

    if resolver is None:
        logger.warning("tap_replay_skipped", reason="resolver_not_initialized")
        return

    policies = tap_store.list_stamped_policies()
    for scope, target_id, stored, stamp, superseded in policies:
        try:
            if stamp is None:
                stamp_now = None
            elif stamps_now is not None:
                stamp_now = stamps_now.get(target_id)
            else:
                stamp_now = declared_row_stamp(scope, target_id)
            if stamp is not None and stamp_now is None and scope == "provider" and resolver.is_new_here(target_id):
                continue  # What was set for it is in force; the row may be an earlier server's (#2237).
            apply_stored_policy(
                resolver, scope, target_id, stored, stamp=stamp, stamp_now=stamp_now, superseded=superseded
            )
        except Exception as e:  # noqa: BLE001 -- fault-barrier: replay failure must not prevent startup
            logger.warning(
                "tap_policy_replay_failed",
                scope=scope,
                target_id=target_id,
                error=str(e),
            )

    logger.info("tap_policies_replayed", count=len(policies))


def bootstrap_auth(
    config: AuthConfig,
    event_publisher: Callable | None = None,
    event_store=None,
    event_bus=None,
    persistence_backend: Any = None,
    reconcile_role_assignments: bool = True,
) -> AuthComponents:
    """Bootstrap authentication and authorization components.

    Creates and configures all auth infrastructure based on configuration.

    Args:
        config: Auth configuration.
        event_publisher: Optional function to publish domain events.
        event_store: Optional event store for event_sourcing driver.
        event_bus: Optional event bus for event_sourcing driver.
        persistence_backend: The selected storage backend, when there is one.
        reconcile_role_assignments: Revoke grants the config file applied and no
            longer lists. Off for a one-off command such as ``bootstrap-admin``,
            which only adds, as it always did: the server's boot is what
            reconciles.

    Returns:
        AuthComponents with initialized middleware and stores.
    """
    if not config.enabled:
        logger.info("auth_disabled", allow_anonymous=config.allow_anonymous)
        return NullAuthComponents()

    # Initialize storage backends based on configuration
    # Pass event_publisher for CQRS integration - stores will emit domain events
    api_key_store, role_store, tap_store = _create_storage_backends(
        config,
        event_publisher=event_publisher,
        event_store=event_store,
        event_bus=event_bus,
        persistence_backend=persistence_backend,
    )

    authenticators: list[IAuthenticator] = []

    # Initialize API Key authentication
    if config.api_key.enabled:
        authenticators.append(
            ApiKeyAuthenticator(
                key_store=api_key_store,
                header_name=config.api_key.header_name,
            )
        )
        logger.info("api_key_auth_enabled", header_name=config.api_key.header_name)

    # Initialize OIDC/JWT authentication (single or multi-issuer trust registry)
    issuer_cfgs: list[OIDCIssuerConfig] = []
    if config.oidc.enabled:
        issuer_cfgs = config.oidc.resolved_issuers()
        if not issuer_cfgs:
            logger.warning("oidc_config_incomplete", issuer=config.oidc.issuer, audience=config.oidc.audience)
        else:
            # RFC 8707 resource binding: when a resource URI is configured, every
            # accepted token's `aud` must match it (the same value advertised as
            # PRM `resource`), so a token minted for another resource is rejected.
            # This intentionally overrides any per-issuer `audience`. Without a
            # configured resource URI we fall back to the per-issuer audience
            # (the Host-derived PRM value is advertisement-only and never trusted
            # as a validation audience).
            resource_audience = config.oidc.resource_uri
            oidc_configs = [
                OIDCConfig(
                    issuer=entry.issuer,
                    audience=resource_audience or entry.audience,
                    jwks_uri=entry.jwks_uri,
                    client_id=entry.client_id,
                    subject_claim=entry.subject_claim,
                    groups_claim=entry.groups_claim,
                    tenant_claim=entry.tenant_claim,
                    email_claim=entry.email_claim,
                    session_id_claim=entry.session_id_claim,
                    max_token_lifetime=entry.max_token_lifetime_seconds,
                    clock_skew_leeway=entry.clock_skew_leeway_seconds,
                    require_tenant=entry.require_tenant,
                    strict_tenant_audience=entry.strict_tenant_audience,
                    tenant_audiences=dict(entry.tenant_audiences),
                    allowed_tenants=entry.allowed_tenants,
                )
                for entry in issuer_cfgs
            ]
            # Every issuer is trusted to name any tenant unless it has its own
            # allowed_tenants. With one issuer that is the whole point; with two
            # or more, one identity provider can sign a token for another's
            # tenant and users. Say so once, naming the issuers that are open.
            _unbound = [c.issuer for c in oidc_configs if c.allowed_tenants is None]
            if len(oidc_configs) > 1 and _unbound:
                logger.warning(
                    "oidc_issuers_not_bound_to_tenants",
                    issuers=_unbound,
                    issuer_count=len(oidc_configs),
                    risk=(
                        "each listed issuer may sign a token naming any tenant, and a subject or group it "
                        "asserts is the same principal as the one another issuer asserts"
                    ),
                    remedy=(
                        "set allowed_tenants on every entry in auth.oidc.issuers and grant OIDC users "
                        "and groups only tenant-scoped roles"
                    ),
                )
            # Warn on duplicate issuer strings: the validator registry and the
            # per-issuer config map are keyed by issuer, so a duplicate silently
            # drops the earlier entry (last-wins).
            _issuers = [c.issuer for c in oidc_configs]
            _dupes = sorted({i for i in _issuers if _issuers.count(i) > 1})
            if _dupes:
                logger.warning("oidc_duplicate_issuers", issuers=_dupes)
            validators = [JWKSTokenValidator(oidc_config) for oidc_config in oidc_configs]
            multi_validator = MultiIssuerTokenValidator(validators)
            # Per-issuer config map so the authenticator applies each issuer's own
            # claim mappings and lifetime limit (selected by the validated `iss`);
            # the first config is the fallback default for single-issuer setups.
            issuer_config_map = {oidc_config.issuer: oidc_config for oidc_config in oidc_configs}
            authenticators.append(JWTAuthenticator(oidc_configs[0], multi_validator, issuer_configs=issuer_config_map))
            logger.info(
                "oidc_auth_enabled",
                issuer_count=len(issuer_cfgs),
                issuers=[c.issuer for c in issuer_cfgs],
                resource=resource_audience or None,
                audience_bound_to_resource=bool(resource_audience),
                require_tenant=any(c.require_tenant for c in oidc_configs),
                strict_tenant_audience=any(c.strict_tenant_audience for c in oidc_configs),
            )

    # Initialize rate limiter for brute-force protection
    rate_limiter = AuthRateLimiter(
        AuthRateLimitConfig(
            enabled=config.rate_limit.enabled,
            max_attempts=config.rate_limit.max_attempts,
            window_seconds=config.rate_limit.window_seconds,
            lockout_seconds=config.rate_limit.lockout_seconds,
        )
    )
    if config.rate_limit.enabled:
        logger.info(
            "auth_rate_limiter_enabled",
            max_attempts=config.rate_limit.max_attempts,
            window_seconds=config.rate_limit.window_seconds,
        )

    # Create authentication middleware
    authn_middleware = AuthenticationMiddleware(
        authenticators=authenticators,
        allow_anonymous=config.allow_anonymous,
        event_publisher=event_publisher,
        rate_limiter=rate_limiter if config.rate_limit.enabled else None,
    )

    apply_config_role_assignments(role_store, config.role_assignments, reconcile=reconcile_role_assignments)

    # Initialize authorizer
    rbac_authorizer = RBACAuthorizer(role_store)
    authorizer: IAuthorizer = rbac_authorizer

    # Optionally wrap with OPA
    if config.opa.enabled:
        opa_authorizer = OPAAuthorizer(
            opa_url=config.opa.url,
            policy_path=config.opa.policy_path,
            timeout=config.opa.timeout,
        )
        authorizer = CombinedAuthorizer(
            rbac_authorizer=rbac_authorizer,
            opa_authorizer=opa_authorizer,
            # False keeps the default: RBAC first, OPA asked only when it denies.
            require_both=config.opa.require_both,
        )
        logger.info("opa_auth_enabled", url=config.opa.url, require_both=config.opa.require_both)
        if not config.opa.require_both:
            # Not a default anyone would guess from `opa.enabled` (#2081).
            logger.warning(
                "opa_may_widen_rbac",
                detail=(
                    "OPA is asked only when RBAC denies, and an OPA allow overrides that deny and its tenant "
                    "scope, so the policy can admit a principal RBAC refuses"
                ),
                hint="set auth.opa.require_both: true for OPA to be able only to refuse more",
            )

    # Create authorization middleware
    authz_middleware = AuthorizationMiddleware(
        authorizer=authorizer,
        event_publisher=event_publisher,
    )

    logger.info(
        "auth_bootstrap_complete",
        authenticators_count=len(authenticators),
        allow_anonymous=config.allow_anonymous,
        role_assignments_count=len(config.role_assignments),
        opa_enabled=config.opa.enabled,
    )

    # Replay TAP policies from SQLite into the in-memory resolver on startup
    if tap_store is not None:
        _replay_tap_policies(tap_store)
        if event_bus is not None:
            from mcp_hangar.auth.policy_projection import ToolAccessPolicyProjection
            from mcp_hangar.domain.contracts.event_bus import HandlerKind
            from mcp_hangar.domain.events import ToolAccessPolicyCleared, ToolAccessPolicySet

            projection = ToolAccessPolicyProjection(tap_store)
            event_bus.subscribe(ToolAccessPolicySet, projection.handle, kind=HandlerKind.PROJECTION)
            event_bus.subscribe(ToolAccessPolicyCleared, projection.handle, kind=HandlerKind.PROJECTION)

    return AuthComponents(
        authn_middleware=authn_middleware,
        authz_middleware=authz_middleware,
        api_key_store=api_key_store,
        role_store=role_store,
        tap_store=tap_store,
        oidc_issuer=issuer_cfgs[0].issuer if issuer_cfgs else "",
        oidc_issuers=[c.issuer for c in issuer_cfgs],
        oidc_resource_uri=config.oidc.resource_uri,
    )
