"""The configuration document as one typed model (ADR-032).

``base``: the strict, frozen models. ``fields``: shared field types.
``sections``: what the document holds, with the trust sections in ``approvals``,
``auth``, ``discovery`` and ``trust``. ``plugins``: how a plugin's block is checked. ``build``:
the one function that builds it, with every problem named by its path from the document root.

To type a section: write its model, add it to `HangarConfigModel`, set its entry in
`server.config_schema.SECTIONS` to None, and give its reader the sub-model. A section
that is not in `HangarConfigModel` still goes to its reader as the dict it was.
"""

from .approvals import ApprovalsBlock
from .auth import AuthBlock
from .base import ConfigModel, RefusingModel
from .build import BuiltConfig, ConfigPath, ConfigProblem, build_config_model
from .discovery import DiscoverySection, DiscoverySecurityBlock
from .plugins import NotLoaded, PluginModels
from .sections import ExecutionConfig, HangarConfigModel
from .trust import PayloadSizeBlock

__all__ = [
    "ApprovalsBlock",
    "AuthBlock",
    "BuiltConfig",
    "ConfigModel",
    "ConfigProblem",
    "DiscoverySection",
    "DiscoverySecurityBlock",
    "ExecutionConfig",
    "HangarConfigModel",
    "ConfigPath",
    "NotLoaded",
    "PayloadSizeBlock",
    "PluginModels",
    "RefusingModel",
    "build_config_model",
]
