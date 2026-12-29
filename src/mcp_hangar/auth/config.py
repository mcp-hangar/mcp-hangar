"""Authentication and Authorization configuration.

Defines the dataclasses `bootstrap_auth` takes, and builds them from the `auth`
section of the typed configuration model (`domain.config_model.auth`).
"""

import os
from dataclasses import dataclass, field
from typing import Any

from mcp_hangar.domain.config_model.auth import AuthBlock, OidcBlock
from mcp_hangar.domain.exceptions import ConfigurationError


@dataclass
class ApiKeyAuthConfig:
    """API Key authentication configuration.

    Attributes:
        enabled: Whether API key authentication is enabled.
        header_name: Name of the HTTP header containing the API key.
    """

    enabled: bool = True
    header_name: str = "X-API-Key"


@dataclass
class OIDCIssuerConfig:
    """Per-issuer OIDC trust entry.

    Represents a single authorization server that this resource server
    trusts. Multiple entries enable multi-issuer support.

    Attributes:
        issuer: OIDC issuer URL (e.g., https://auth.company.com).
        audience: Expected audience claim value.
        jwks_uri: JWKS endpoint URL (auto-discovered from issuer if None).
        client_id: Optional client ID for additional validation.
        subject_claim: JWT claim for subject identifier.
        groups_claim: JWT claim for group memberships.
        tenant_claim: JWT claim for tenant identifier.
        email_claim: JWT claim for email address.
        session_id_claim: JWT claim carrying the session id a session suspension
            matches (GHSA-fhwh-fmq2-7m5c). Default ``sid``.
        max_token_lifetime_seconds: Maximum allowed token lifetime (exp - iat) in seconds.
            Value of 0 means disabled. Default: 3600.
        require_tenant: Fail-closed multi-tenant gate. When True, tokens from this
            issuer that carry no (or an empty) ``tenant_claim`` are rejected instead
            of being admitted as a global/no-tenant principal. Default False.
        strict_tenant_audience: Opt-in strict per-tenant audience binding (RFC 8707).
            When True, the token's ``aud`` must equal the resource explicitly mapped
            to the claimed tenant in ``tenant_audiences``; a token minted for tenant
            A's resource is rejected when presented for any other tenant. Default
            False (single-global-audience behavior is unchanged).
        tenant_audiences: Explicit tenant -> expected audience/resource URI map used
            when ``strict_tenant_audience`` is True. Explicit (auditable) mapping is
            preferred over templating. A tenant absent from this map is rejected
            fail-closed; the global ``audience`` is never a fallback in strict mode.
        allowed_tenants: Opt-in binding of this issuer to the tenants it may assert.
            When set, a token from this issuer is rejected unless its
            ``tenant_claim`` is a string in this list; a token naming no tenant is
            rejected too. ``None`` (the key absent) keeps the old behaviour: the
            issuer may assert any tenant, or none. Set it on every issuer when two
            or more are trusted, so one identity provider cannot name another
            customer's tenant. Never inherited from the top-level ``oidc`` block:
            one list shared by every issuer would bind nothing.
    """

    issuer: str = ""
    audience: str = ""
    jwks_uri: str | None = None
    client_id: str | None = None

    # Claim mappings
    subject_claim: str = "sub"
    groups_claim: str = "groups"
    tenant_claim: str = "tenant_id"
    email_claim: str = "email"
    session_id_claim: str = "sid"

    # Lifetime enforcement
    max_token_lifetime_seconds: int = 3600

    # Tolerance for clock drift against the issuer, applied to exp/iat/nbf.
    # PyJWT defaults to 0, which demands second-level agreement between this host
    # and the IdP; ordinary drift then rejects every token at once. 0 restores the
    # exact-agreement behaviour.
    clock_skew_leeway_seconds: int = 60

    # Multi-tenant fail-closed gate
    require_tenant: bool = False

    # Strict per-tenant audience binding (RFC 8707), opt-in
    strict_tenant_audience: bool = False
    tenant_audiences: dict[str, str] = field(default_factory=dict)

    # Per-issuer tenant binding, opt-in. None means the issuer may assert any tenant.
    allowed_tenants: tuple[str, ...] | None = None


@dataclass
class OIDCAuthConfig:
    """OIDC/JWT authentication configuration.

    Attributes:
        enabled: Whether OIDC/JWT authentication is enabled.
        issuer: OIDC issuer URL (e.g., https://auth.company.com).
        audience: Expected audience claim value.
        jwks_uri: JWKS endpoint URL (auto-discovered from issuer if None).
        client_id: Optional client ID for additional validation.
        subject_claim: JWT claim for subject identifier.
        groups_claim: JWT claim for group memberships.
        tenant_claim: JWT claim for tenant identifier.
        email_claim: JWT claim for email address.
        session_id_claim: JWT claim carrying the session id a session suspension
            matches. Default ``sid``; inherited by per-issuer entries that do not
            set their own.
        max_token_lifetime_seconds: Maximum allowed token lifetime (exp - iat) in seconds.
            Value of 0 means disabled. Default: 3600.
        resource_uri: Public URI of this resource server (RFC 9728 "resource" field).
            When set, this overrides the request Host for PRM and WWW-Authenticate
            construction (preferred: proxies make the Host header unreliable).
            When unset, the URI is derived from the incoming request's scheme+host.
        issuers: List of trusted authorization servers (multi-issuer support).
            When non-empty, takes precedence over the legacy single-issuer fields.
        require_tenant: Fail-closed multi-tenant gate applied to every trusted
            issuer (unless a per-issuer entry overrides it). When True, a validated
            token with no (or empty) tenant claim is rejected rather than admitted
            as a global/no-tenant principal, preventing cross-tenant token use.
            Default False so single-tenant / no-OIDC deployments are unaffected.
        strict_tenant_audience: Opt-in strict per-tenant audience binding (RFC 8707),
            inherited by per-issuer entries. When True, a token's ``aud`` must match
            the resource mapped to its claimed tenant in ``tenant_audiences``,
            rejecting cross-tenant token replay at the token layer. Default False.
        tenant_audiences: Explicit tenant -> expected audience/resource URI map used
            when ``strict_tenant_audience`` is True (inherited by per-issuer entries
            unless overridden). Explicit and auditable; a tenant absent from the map
            is rejected fail-closed with no fallback to the global ``audience``.
    """

    enabled: bool = False
    issuer: str = ""
    audience: str = ""
    jwks_uri: str | None = None
    client_id: str | None = None
    resource_uri: str = ""

    # Claim mappings
    subject_claim: str = "sub"
    groups_claim: str = "groups"
    tenant_claim: str = "tenant_id"
    email_claim: str = "email"
    session_id_claim: str = "sid"

    # Lifetime enforcement
    max_token_lifetime_seconds: int = 3600

    # Tolerance for clock drift against the issuer, applied to exp/iat/nbf.
    # PyJWT defaults to 0, which demands second-level agreement between this host
    # and the IdP; ordinary drift then rejects every token at once. 0 restores the
    # exact-agreement behaviour.
    clock_skew_leeway_seconds: int = 60

    # Multi-tenant fail-closed gate (inherited by per-issuer entries)
    require_tenant: bool = False

    # Strict per-tenant audience binding (RFC 8707), opt-in (inherited per issuer)
    strict_tenant_audience: bool = False
    tenant_audiences: dict[str, str] = field(default_factory=dict)

    # Multi-issuer trust entries
    issuers: list[OIDCIssuerConfig] = field(default_factory=list)

    def resolved_issuers(self) -> list[OIDCIssuerConfig]:
        """Return the effective list of trusted issuers.

        Prefers the explicit ``issuers`` list. Falls back to synthesizing a
        single entry from the legacy top-level fields for backward
        compatibility. Returns an empty list if neither is configured.
        """
        if self.issuers:
            return self.issuers
        if self.issuer:
            return [
                OIDCIssuerConfig(
                    issuer=self.issuer,
                    audience=self.audience,
                    jwks_uri=self.jwks_uri,
                    client_id=self.client_id,
                    subject_claim=self.subject_claim,
                    groups_claim=self.groups_claim,
                    tenant_claim=self.tenant_claim,
                    email_claim=self.email_claim,
                    session_id_claim=self.session_id_claim,
                    max_token_lifetime_seconds=self.max_token_lifetime_seconds,
                    clock_skew_leeway_seconds=self.clock_skew_leeway_seconds,
                    require_tenant=self.require_tenant,
                    strict_tenant_audience=self.strict_tenant_audience,
                    tenant_audiences=dict(self.tenant_audiences),
                )
            ]
        return []


@dataclass
class OPAConfig:
    """OPA (Open Policy Agent) configuration.

    Attributes:
        enabled: Whether OPA policy engine is enabled.
        url: URL of the OPA server.
        policy_path: Path to the policy decision endpoint.
        timeout: HTTP request timeout in seconds.
        require_both: When True, RBAC and OPA must both allow, so OPA can only
            refuse more. When False (the default), OPA is asked only when RBAC
            denies, and its allow overrides that deny and its tenant scope (#2081).
    """

    enabled: bool = False
    url: str = "http://localhost:8181"
    policy_path: str = "v1/data/mcp/authz/allow"
    timeout: float = 5.0
    require_both: bool = False


@dataclass
class RoleAssignment:
    """A single role assignment configuration.

    Attributes:
        principal: Principal ID (e.g., "user:admin@company.com", "group:platform-engineering").
        role: Role name (e.g., "admin", "developer").
        scope: Scope of the assignment (e.g., "global", "tenant:data-team").
            A ``tenant:<id>`` assignment grants its permissions within that
            tenant only, to a principal carrying that tenant. It opens the
            routes that confine what they serve to the caller's tenant (the
            event stream, tool-invocation history, runtime tool withdraw and
            restore, approvals), confined to that tenant, and nothing that acts
            on the whole fleet. Those need a ``global`` assignment.
    """

    principal: str
    role: str
    scope: str = "global"


@dataclass
class StorageConfig:
    """Storage backend configuration for auth data.

    Attributes:
        driver: Storage driver ("memory", "sqlite", "postgresql").
        path: Path for SQLite database file (only for sqlite driver).
        host: Database host (only for postgresql driver).
        port: Database port (only for postgresql driver).
        database: Database name (only for postgresql driver).
        user: Database user (only for postgresql driver).
        password: Database password (only for postgresql driver).
        min_connections: Minimum pool connections (only for postgresql driver).
        max_connections: Maximum pool connections (only for postgresql driver).
    """

    driver: str = "memory"  # memory, sqlite, postgresql

    # SQLite options
    path: str = "data/auth.db"

    # PostgreSQL options
    host: str = "localhost"
    port: int = 5432
    database: str = "mcp_hangar"
    user: str = "mcp_hangar"
    password: str = field(default="", repr=False)
    min_connections: int = 2
    max_connections: int = 10


@dataclass
class RateLimitConfig:
    """Rate limiting configuration for auth attempts.

    Attributes:
        enabled: Whether rate limiting is enabled.
        max_attempts: Maximum failed attempts per window.
        window_seconds: Time window for counting attempts.
        lockout_seconds: How long to lock out after exceeding limit.
    """

    enabled: bool = True
    max_attempts: int = 10
    window_seconds: int = 60
    lockout_seconds: int = 300


@dataclass
class StdioPrincipalConfig:
    """The caller a stdio session is declared to be (ADR-026).

    Attributes:
        id: Principal id, e.g. "local-user".
        tenant_id: Tenant the caller belongs to; scopes policy and pins.
        roles: Role names resolved through the ordinary RBAC path. Defaults to
            read-only ``viewer`` so a first run can ask the gateway what it
            thinks is happening without being able to change anything.
    """

    id: str
    tenant_id: str
    roles: list[str] = field(default_factory=lambda: ["viewer"])


@dataclass
class AuthConfig:
    """Authentication and authorization configuration.

    This is the main configuration container for all auth settings.

    Authentication is OPT-IN by default (enabled=False). Set enabled=True
    in your configuration to activate authentication.

    Attributes:
        enabled: Master switch for auth (if False, all requests are allowed). Default: False (opt-in).
        allow_anonymous: If True, allow unauthenticated requests as anonymous.
        storage: Storage backend configuration.
        rate_limit: Rate limiting configuration.
        api_key: API key authentication configuration.
        oidc: OIDC/JWT authentication configuration.
        opa: OPA policy engine configuration.
        role_assignments: Static role assignments from configuration.
    """

    enabled: bool = False  # OPT-IN: auth disabled by default
    allow_anonymous: bool = False

    storage: StorageConfig = field(default_factory=StorageConfig)
    rate_limit: RateLimitConfig = field(default_factory=RateLimitConfig)

    api_key: ApiKeyAuthConfig = field(default_factory=ApiKeyAuthConfig)
    oidc: OIDCAuthConfig = field(default_factory=OIDCAuthConfig)
    opa: OPAConfig = field(default_factory=OPAConfig)

    role_assignments: list[RoleAssignment] = field(default_factory=list)

    #: Declared principal for a stdio session (ADR-026). Ignored over HTTP,
    #: which has a credential channel of its own.
    stdio: StdioPrincipalConfig | None = None


def _max_token_lifetime(configured: int) -> int:
    """``MCP_JWT_MAX_TOKEN_LIFETIME`` when it is set, else ``auth.oidc.max_token_lifetime_seconds``."""
    raw = os.environ.get("MCP_JWT_MAX_TOKEN_LIFETIME")
    if raw is None:
        return configured
    try:
        return int(raw)
    except ValueError:
        raise ConfigurationError("MCP_JWT_MAX_TOKEN_LIFETIME must be a whole number of seconds") from None


def _parse_oidc(oidc: OidcBlock) -> OIDCAuthConfig:
    top: dict[str, Any] = dict(oidc)
    top["max_token_lifetime_seconds"] = _max_token_lifetime(oidc.max_token_lifetime_seconds)
    issuers = []
    for entry in oidc.issuers:
        # What an entry does not set it inherits; a null `jwks_uri` or `client_id` is set, to None.
        settings: dict[str, Any] = {
            name: getattr(entry, name) if name in entry.model_fields_set or name not in top else top[name]
            for name in type(entry).model_fields
        }
        settings["tenant_audiences"] = dict(settings["tenant_audiences"])
        issuers.append(OIDCIssuerConfig(**settings))
    top.update(tenant_audiences=dict(oidc.tenant_audiences), issuers=issuers)
    return OIDCAuthConfig(**top)


def parse_auth_config(section: AuthBlock | None) -> AuthConfig:
    """The auth configuration of a typed `auth` section, None when the document has none.

    The model has checked every value (ADR-032). What is left to the reader is
    what it takes from elsewhere: the environment, and an issuer's inheritance.

    Raises:
        ConfigurationError: If ``MCP_JWT_MAX_TOKEN_LIFETIME`` is not a whole number.
    """
    if section is None:
        return AuthConfig()
    storage: dict[str, Any] = dict(section.storage)
    storage["password"] = section.storage.password.get_secret_value()
    principal = section.stdio.principal if section.stdio else None
    return AuthConfig(
        enabled=section.enabled,  # OPT-IN: default to disabled
        allow_anonymous=section.allow_anonymous,
        storage=StorageConfig(**storage),
        rate_limit=RateLimitConfig(**dict(section.rate_limit)),
        api_key=ApiKeyAuthConfig(**dict(section.api_key)),
        oidc=_parse_oidc(section.oidc),
        opa=OPAConfig(**dict(section.opa)),
        role_assignments=[RoleAssignment(**dict(assignment)) for assignment in section.role_assignments],
        stdio=StdioPrincipalConfig(principal.id, principal.tenant_id, list(principal.roles)) if principal else None,
    )


def get_default_auth_config() -> AuthConfig:
    """Get default auth configuration.

    Returns a disabled auth configuration suitable for development
    where authentication is not required.

    Returns:
        AuthConfig with auth disabled.
    """
    return AuthConfig(enabled=False, allow_anonymous=True)


# Example configuration (for documentation):
EXAMPLE_AUTH_CONFIG = """
auth:
  enabled: true
  allow_anonymous: false

  api_key:
    enabled: true
    header_name: X-API-Key

  oidc:
    enabled: true
    issuer: https://auth.company.com
    audience: mcp-hangar
    # jwks_uri auto-discovered from issuer if not specified
    groups_claim: groups
    tenant_claim: org_id
    # The claim a session suspension matches; sid unless your IdP differs.
    session_id_claim: sid

  opa:
    enabled: false  # Use built-in RBAC by default
    url: http://opa:8181
    policy_path: v1/data/mcp/authz/allow

  role_assignments:
    # Bootstrap admin
    - principal: "user:admin@company.com"
      role: admin
      scope: global

    # Platform team
    - principal: "group:platform-engineering"
      role: provider-admin
      scope: global

    # Data team - scoped to their tenant
    - principal: "group:data-science"
      role: developer
      scope: "tenant:data-team"
"""
