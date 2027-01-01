"""The `discovery` section: its trust settings (ADR-032 §5), and the rest as written until #2440."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Annotated, Any

from pydantic import AfterValidator, ConfigDict, Field, ValidationInfo, WrapValidator

from .base import ConfigModel, RefusingModel
from .fields import Boolean, FrozenList, NonBlank

NamespaceList = FrozenList[NonBlank]


class DiscoverySecurityBlock(RefusingModel):
    """`discovery.security`.

    No `reads_as` on the numbers: one from `${VAR}` stayed text, on which nothing was
    registered. Reading it would start to register servers nobody has looked at.
    """

    require_health_check: Boolean = True
    require_mcp_schema: Boolean = False
    max_mcp_servers_per_source: Annotated[int, Field(ge=0)] = 100
    #: Per minute and source.
    max_registration_rate: Annotated[int, Field(ge=0)] = 10
    #: 0 is no timeout.
    health_check_timeout_s: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 5.0
    quarantine_on_failure: Boolean = True
    #: The old place of a kubernetes source's lists: applied with a deprecation warning.
    allowed_namespaces: NamespaceList = ()
    denied_namespaces: NamespaceList = ()


def _only_for(source_type: str) -> WrapValidator:
    """Check the value for a source of *source_type*. In another source the key is that source's own."""

    def validate(raw: Any, check: Callable[[Any], Any], info: ValidationInfo) -> Any:
        return check(raw) if info.data.get("type") == source_type else raw

    return WrapValidator(validate)


def _absolute(path: str) -> str:
    if not os.path.isabs(path):
        raise ValueError("must be an absolute path")
    return path


class DiscoverySourceConfig(ConfigModel):
    """A `discovery.sources` entry: the lists that say what a source may take, and its other keys."""

    model_config = ConfigDict(extra="allow")

    type: Any = None
    allowed_namespaces: Annotated[NamespaceList, _only_for("kubernetes")] = ()
    denied_namespaces: Annotated[NamespaceList, _only_for("kubernetes")] = ()
    allowed_mount_paths: Annotated[FrozenList[Annotated[str, AfterValidator(_absolute)]], _only_for("docker")] = ()

    def settings(self) -> dict[str, Any]:
        """The keys the entry sets, for the factory of its type."""
        declared = {name: getattr(self, name) for name in type(self).model_fields if name in self.model_fields_set}
        lists = {name: list(value) for name, value in declared.items() if isinstance(value, tuple)}
        return {**(self.model_extra or {}), **declared, **lists}

    def __repr_args__(self) -> Any:
        """Without the other keys: a plugin source's may hold a credential."""
        return [(name, getattr(self, name)) for name in type(self).model_fields]


def _unless(kind: type) -> WrapValidator:
    """Leave a value that is not a *kind* as written: its reader still decides what it means."""
    return WrapValidator(lambda raw, check: check(raw) if isinstance(raw, kind) else raw)


class DiscoverySection(ConfigModel):
    """`discovery`."""

    security: DiscoverySecurityBlock = DiscoverySecurityBlock()
    sources: Annotated[FrozenList[Annotated[DiscoverySourceConfig, _unless(dict)]], _unless(list)] = ()
    # Not typed yet (#2440): their reader still decides what they mean.
    enabled: Any = False
    auto_register: Any = True
    refresh_interval_s: Any = 30
    lifecycle: Any = Field(default_factory=dict)
