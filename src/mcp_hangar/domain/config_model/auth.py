"""The `auth` section: a trust boundary, so every problem in it refuses (ADR-032 §5).

A null is refused unless None is a value the setting has, so it never reads as the default.
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

from ..contracts.authorization import validate_role_scope
from .base import RefusingModel
from .fields import Boolean, FrozenList, FrozenMap, Secret, reads_as

#: The most clock drift a token's exp/iat/nbf may be forgiven. Past five minutes the
#: leeway stops absorbing drift and starts extending every token's lifetime.
MAX_CLOCK_SKEW_LEEWAY_SECONDS = 300

STORAGE_DRIVERS = ("event_sourcing", "memory", "postgres", "postgresql", "sqlite")


def _not_blank(text: str) -> str:
    if not text.strip():
        raise ValueError("must not be blank")
    return text


def _driver(name: str) -> str:
    if name.lower() not in STORAGE_DRIVERS:
        raise ValueError(f"must be one of {', '.join(STORAGE_DRIVERS)}")
    return name


def _scope(scope: str) -> str:
    try:
        validate_role_scope(scope)
    except ValueError:
        raise ValueError("must be 'global' or 'tenant:<id>'; a role granted in another scope never applies") from None
    return scope


def _tenants(raw: Any) -> Any:
    if not isinstance(raw, list) or not raw:  # read as absent, a null would leave the issuer unbound
        raise ValueError("must be a non-empty list of tenant ids")
    return raw


NonBlank = Annotated[str, AfterValidator(_not_blank)]
Count = Annotated[int, Field(ge=0), reads_as(int)]
Positive = Annotated[int, Field(gt=0), reads_as(int)]


class ApiKeyBlock(RefusingModel):
    """`auth.api_key`."""

    enabled: Boolean = True
    header_name: str = "X-API-Key"


class RateLimitBlock(RefusingModel):
    """`auth.rate_limit`. A window of 0 would hold no attempt, so it would limit nothing."""

    enabled: Boolean = True
    max_attempts: Count = 10
    window_seconds: Positive = 60
    lockout_seconds: Count = 300


class StorageBlock(RefusingModel):
    """`auth.storage`."""

    driver: Annotated[str, AfterValidator(_driver)] = "memory"
    path: str = "data/auth.db"
    host: str = "localhost"
    port: Annotated[int, Field(gt=0, le=65535), reads_as(int)] = 5432
    database: str = "mcp_hangar"
    user: str = "mcp_hangar"
    password: Secret = Secret("")
    min_connections: Count = 2
    max_connections: Positive = 10


class _TrustBlock(RefusingModel):
    """What `auth.oidc` sets for every issuer, and an issuer may set for itself."""

    issuer: str = ""
    audience: str = ""
    jwks_uri: str | None = None
    client_id: str | None = None
    subject_claim: str = "sub"
    groups_claim: str = "groups"
    tenant_claim: str = "tenant_id"
    email_claim: str = "email"
    session_id_claim: str = "sid"
    max_token_lifetime_seconds: Count = 3600  # 0 is no limit
    # No `reads_as`: its reader never took a string, from `${VAR}` or not (#1654).
    clock_skew_leeway_seconds: Annotated[int, Field(ge=0, le=MAX_CLOCK_SKEW_LEEWAY_SECONDS)] = 60
    require_tenant: Boolean = False
    strict_tenant_audience: Boolean = False
    tenant_audiences: FrozenMap[NonBlank, NonBlank] = Field(default_factory=dict)


class IssuerBlock(_TrustBlock):
    """An `auth.oidc.issuers` entry. A key it does not set comes from `auth.oidc`: see `model_fields_set`."""

    allowed_tenants: Annotated[FrozenList[NonBlank] | None, BeforeValidator(_tenants)] = None


class OidcBlock(_TrustBlock):
    """`auth.oidc`."""

    enabled: Boolean = False
    resource_uri: str = ""
    issuers: FrozenList[IssuerBlock] = ()

    @classmethod
    def _described(cls, error: ErrorDetails) -> InitErrorDetails:
        if error["loc"] != ("allowed_tenants",):
            return super()._described(error)
        # One list shared by every issuer would bind none of them.
        context = {"message": "is per issuer: set it on each entry in auth.oidc.issuers", "refuses": True}
        return {"type": PydanticCustomError("per_issuer", "{message}", context), "loc": error["loc"], "input": None}


class OpaBlock(RefusingModel):
    """`auth.opa`."""

    enabled: Boolean = False
    url: str = "http://localhost:8181"
    policy_path: str = "v1/data/mcp/authz/allow"
    # No `reads_as`: 2.x left a `${VAR}` as text, on which every evaluation failed and denied.
    # Read as a number, OPA would start to answer and could admit whom RBAC refuses.
    timeout: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 5.0
    require_both: Boolean = False


class RoleAssignmentBlock(RefusingModel):
    """An `auth.role_assignments` entry. Which roles exist is the role store's to say."""

    principal: NonBlank
    role: NonBlank
    scope: Annotated[str, AfterValidator(_scope)] = "global"


class StdioPrincipalBlock(RefusingModel):
    """`auth.stdio.principal` (ADR-026)."""

    id: NonBlank
    tenant_id: NonBlank
    roles: FrozenList[NonBlank] = ("viewer",)


class StdioBlock(RefusingModel):
    """`auth.stdio`."""

    principal: StdioPrincipalBlock


class AuthBlock(RefusingModel):
    """`auth`. Absent, or set to nothing, is authentication turned off."""

    enabled: Boolean = False
    allow_anonymous: Boolean = False
    storage: StorageBlock = StorageBlock()
    rate_limit: RateLimitBlock = RateLimitBlock()
    api_key: ApiKeyBlock = ApiKeyBlock()
    oidc: OidcBlock = OidcBlock()
    opa: OpaBlock = OpaBlock()
    role_assignments: FrozenList[RoleAssignmentBlock] = ()
    stdio: StdioBlock | None = None
