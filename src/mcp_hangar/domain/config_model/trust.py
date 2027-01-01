"""The gateway-wide trust settings outside `auth` and `approvals` (ADR-032 §5).

As in `auth`, a null is refused unless None is a value the setting has. A section that only
holds a trust block (`headers`, `ui_resources`, `interceptors`) or is one in part
(`hot_loading`) is a `ConfigModel`: a misspelled name directly under it warns in 2.x.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BeforeValidator, Field
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

from ..security.input_validator import is_env_var_name
from ..security.ssrf import TrustedNetwork, trusted_network
from ..value_objects.ui_resource import DEFAULT_UI_CSP
from .base import UNKNOWN_KEY, ConfigModel, RefusingModel
from .fields import Boolean, FrozenList, FrozenMap, NonBlank

#: In the schema since it was written (#984), with no reader behind it (#1422).
_RULES_REMOVED = (
    "was never read and was removed: the schema accepted it, but it never restricted a tool "
    "(#1422). Tool access is set by the `tools:` allow and deny lists of a server, a group or "
    "a group member, and `tool_access.mode` still selects the topology. Delete the key."
)


class RequiredCatalogueBlock(RefusingModel):
    """`tool_access.required_catalogue` (#1446). Whether the ids exist is checked against `mcp_servers`."""

    servers: Annotated[FrozenList[NonBlank], Field(min_length=1)]
    #: How long readiness may wait for the list, and the retry may run.
    retry_for_s: Annotated[float, Field(gt=0)] = 600.0


class ToolAccessBlock(RefusingModel):
    """`tool_access`. A mode that is not one of the two is never read as the permissive one."""

    mode: Literal["egress", "front_door"] = "egress"
    required_catalogue: RequiredCatalogueBlock | None = None

    @classmethod
    def _described(cls, error: ErrorDetails) -> InitErrorDetails:
        if error["loc"] != ("rules",):
            return super()._described(error)
        context = {"message": _RULES_REMOVED, "refuses": True}
        return {"type": PydanticCustomError(UNKNOWN_KEY, "{message}", context), "loc": error["loc"], "input": None}


class SsrfBlock(RefusingModel):
    """`ssrf` (#1752)."""

    trusted_networks: FrozenList[Annotated[TrustedNetwork, BeforeValidator(trusted_network)]] = ()


class ParamValidationBlock(RefusingModel):
    """`headers.param_validation` (ADR-025)."""

    required: Boolean = False


class HeadersConfig(ConfigModel):
    """`headers`."""

    param_validation: ParamValidationBlock = ParamValidationBlock()


class UiTenantBlock(RefusingModel):
    """An `ui_resources.tenants` entry (ADR-024). Consent is mandated, so there is no key to turn it off."""

    allowlist: FrozenList[NonBlank] = ()
    csp: NonBlank = DEFAULT_UI_CSP


class UiResourcesConfig(ConfigModel):
    """`ui_resources`."""

    tenants: FrozenMap[str, UiTenantBlock] = Field(default_factory=dict)


class PayloadSizeBlock(RefusingModel):
    """An `interceptors.validators` entry, of the one built-in type."""

    type: Literal["payload_size"]
    # No `reads_as`: a `${VAR}` in either always refused.
    max_bytes: Annotated[int, Field(gt=0)] = 1_000_000
    priority_hint: Annotated[int, Field(ge=-(2**31), lt=2**31)] = 1000


class InterceptorsConfig(ConfigModel):
    """`interceptors`."""

    validators: FrozenList[PayloadSizeBlock] = ()


def _namespace(name: str) -> str:
    namespace = name if name.endswith("/") else f"{name}/"
    head = namespace[:-1]
    if not head or any(c.isspace() for c in head) or "*" in head or "//" in namespace:
        raise ValueError(
            "is not a namespace: write the registry name prefix to trust, such as 'io.github.acme/'. "
            "Nothing is matched by pattern, and an empty prefix would trust every entry"
        )
    return namespace


def _env_var_name(name: str) -> str:
    if not is_env_var_name(name):
        raise ValueError("is not an environment variable name")
    return name


def _no_case_clash(allow: Mapping[str, Any]) -> Mapping[str, Any]:
    folded: dict[str, str] = {}
    for server in allow:
        clash = folded.setdefault(server.casefold(), server)
        if clash != server:
            raise ValueError(
                f"keys {clash!r} and {server!r} differ only in case; their secret files would share one "
                "directory on a case-insensitive filesystem. Keep one of them"
            )
    return allow


EnvVarNames = FrozenList[Annotated[str, AfterValidator(_env_var_name)]]


class HotLoadSecretsBlock(RefusingModel):
    """`hot_loading.secrets`: a server's exact registry name, and the variables it may receive."""

    allow: Annotated[FrozenMap[NonBlank, EnvVarNames], AfterValidator(_no_case_clash)] = Field(default_factory=dict)


class HotLoadingConfig(ConfigModel):
    """`hot_loading`: the trust settings `domain.security.hot_load_trust` explains, and the rest as written."""

    trusted_namespaces: FrozenList[Annotated[str, AfterValidator(_namespace)]] = ()
    allow_force_unverified: Boolean = False
    inherit_env: EnvVarNames = ()
    secrets: HotLoadSecretsBlock = HotLoadSecretsBlock()
    # Not typed yet (#2440): their reader still decides what they mean.
    enabled: Any = True
    registry: Any = Field(default_factory=dict)
    cache: Any = Field(default_factory=dict)
