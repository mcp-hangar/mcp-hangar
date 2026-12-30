"""The typed sections of the document. None is a key that is not set; its reader owns the default.

A trust section holds its defaults itself: there a null is refused, not a key that is not set.
"""

from __future__ import annotations

import os
from typing import Annotated, Any

from pydantic import AfterValidator, Field

from ...response_limit import ENV_VAR, parse_max_response_bytes
from .approvals import ApprovalsBlock
from .auth import AuthBlock
from .base import ConfigModel, RefusingModel
from .discovery import DiscoverySection
from .fields import FrozenMap, reads_as
from .trust import HeadersConfig, HotLoadingConfig, InterceptorsConfig, SsrfBlock, ToolAccessBlock, UiResourcesConfig

#: The `budget` label of a tenant refusal that no entry applied to. Refused as a
#: tenant id, so the label cannot also name a tenant.
NO_ENTRY = "none"

#: The largest `max_concurrency` and `burst`. A number beyond any real limit is a typo,
#: and one too large for a float would fail every call instead of the configuration.
MAX_COUNT = 10**9

#: The largest `rps`, for the same reason.
MAX_RPS = 1_000_000


def _limit(raw: Any) -> int:
    return int(raw) if raw else 0


def _response_bytes(raw: Any) -> int | None:
    try:
        return parse_max_response_bytes(raw, "")
    except ValueError:
        if os.environ.get(ENV_VAR):  # it wins over the file, whose value is then never read
            return None
        raise


def _ignored_unless_a_mapping(raw: Any) -> None:
    if isinstance(raw, dict):
        raise ValueError("a mapping is read, so what is wrong inside it is not ignored")


def _tenant_id(tenant: str) -> str:
    if not tenant:
        raise ValueError("a tenant id must be a non-empty string")
    if tenant == NO_ENTRY:
        raise ValueError(
            f"tenant id {NO_ENTRY!r} is reserved: it is the refusal metric's label for a caller no entry applied to"
        )
    return tenant


Limit = Annotated[int, Field(ge=0), reads_as(_limit)]
Count = Annotated[int, Field(ge=1, le=MAX_COUNT)]


class TenantBudget(RefusingModel):
    """One `execution.tenant_limits` entry (#1445)."""

    max_concurrency: Count
    rps: Annotated[float, Field(gt=0, le=MAX_RPS, allow_inf_nan=False)]
    burst: Count


class ExecutionConfig(ConfigModel):
    """`execution`. A limit of 0 is no limit."""

    max_concurrency: Limit | None = None
    default_mcp_server_concurrency: Limit | None = None
    max_response_bytes: Annotated[Annotated[int, Field(gt=0)] | None, reads_as(_response_bytes)] = None
    tenant_limits: FrozenMap[Annotated[str, AfterValidator(_tenant_id)], TenantBudget] | None = None


class ResourceLinksConfig(ConfigModel):
    """`resource_links` (#1146)."""

    max_per_tenant: Annotated[int, Field(gt=0)] | None = None


class HttpConfig(ConfigModel):
    """`http` (#1447)."""

    graceful_shutdown_timeout_s: Annotated[int, Field(gt=0)] | None = None


class HangarConfigModel(ConfigModel):
    """The document's typed sections."""

    auth: AuthBlock | None = None
    approvals: ApprovalsBlock = ApprovalsBlock()
    execution: ExecutionConfig = ExecutionConfig()
    resource_links: Annotated[ResourceLinksConfig | None, reads_as(_ignored_unless_a_mapping)] = None
    http: HttpConfig | None = None
    tool_access: ToolAccessBlock = ToolAccessBlock()
    ssrf: SsrfBlock | None = None
    headers: Annotated[HeadersConfig | None, reads_as(_ignored_unless_a_mapping)] = None
    ui_resources: Annotated[UiResourcesConfig | None, reads_as(_ignored_unless_a_mapping)] = None
    interceptors: Annotated[InterceptorsConfig | None, reads_as(_ignored_unless_a_mapping)] = None
    hot_loading: HotLoadingConfig = HotLoadingConfig()
    discovery: DiscoverySection = DiscoverySection()
