"""The configuration document as one typed model (ADR-032).

``base``: the strict, frozen models. ``fields``: shared field types.
``sections``: what the document holds. ``build``: the one function that builds it,
with every problem named by its path from the document root.

To type a section: write its model, add it to `HangarConfigModel`, set its entry in
`server.config_schema.SECTIONS` to None, and give its reader the sub-model. A section
that is not in `HangarConfigModel` still goes to its reader as the dict it was.
"""

from .base import ConfigModel, RefusingModel
from .build import BuiltConfig, ConfigPath, ConfigProblem, build_config_model
from .sections import ExecutionConfig, HangarConfigModel

__all__ = [
    "BuiltConfig",
    "ConfigModel",
    "ConfigProblem",
    "ExecutionConfig",
    "HangarConfigModel",
    "ConfigPath",
    "RefusingModel",
    "build_config_model",
]
