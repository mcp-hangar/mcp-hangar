"""Build the model of a document, and say what is wrong with it by path."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from .base import KEPT, UNKNOWN_KEY
from .plugins import PluginModels
from .sections import HangarConfigModel

#: Where a value sits: the keys and list indexes from the document root.
ConfigPath = tuple[str | int, ...]

_UNCHECKED_BLOCK = (
    "not checked: the channel's plugin registers no `config_model`. It gets the block as written; 3.0.0 refuses it"
)


@dataclass(frozen=True)
class ConfigProblem:
    """One thing the model rejects. `refuses` is whether 2.x refuses it without strict mode (ADR-032 §4)."""

    path: str
    message: str
    refuses: bool
    unknown_key: bool

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


@dataclass(frozen=True)
class BuiltConfig:
    """The model, None when a problem refuses the document, and every problem found."""

    model: HangarConfigModel | None
    problems: tuple[ConfigProblem, ...]


def build_config_model(
    document: Mapping[Any, Any], *, interpolated: Collection[ConfigPath] = (), channels: PluginModels | None = None
) -> BuiltConfig:
    """Build the typed sections of *document*, whose `${VAR}`s are resolved and sat at *interpolated*.

    *channels* holds the installed approval channels *document* names. The block of one that
    registers no sub-model goes to the plugin as written, with a problem that warns.

    Validation is strict. What 2.x lets through is then repaired in a copy, an unknown
    key dropped and a kept value put in place, and the copy is validated again.
    3.0.0 removes the repair, and nothing else.
    """
    typed = {name: _copy(document[name]) for name in HangarConfigModel.model_fields if name in document}
    channels = channels or {}
    approvals = document.get("approvals")
    problems = [
        ConfigProblem(f"approvals.{name}", _UNCHECKED_BLOCK, refuses=False, unknown_key=False)
        for name, model in channels.items()
        if model is None and isinstance(approvals, dict) and name in approvals
    ]
    repaired: set[ConfigPath] = set()
    while True:
        try:
            return BuiltConfig(HangarConfigModel.model_validate(typed, context={"channels": channels}), tuple(problems))
        except ValidationError as exc:
            errors = exc.errors()
        refused = False
        for error in errors:
            path, context = error["loc"], error["ctx"]
            # A repair that did not take is a defect in a field type: refuse, never loop.
            converted = context.get("number") and path in interpolated and path not in repaired
            refuses = not converted and (context["refuses"] or path in repaired)
            if not converted:
                where = ".".join(str(part) for part in path if part != "[key]")
                problems.append(ConfigProblem(where, context["message"], refuses, error["type"] == UNKNOWN_KEY))
            if refuses:
                refused = True
                continue
            repaired.add(path)
            _repair(typed, path, error["type"], context)
        if refused:
            return BuiltConfig(None, tuple(problems))


def _repair(typed: Any, path: ConfigPath, kind: str, context: dict[str, Any]) -> None:
    for part in path[:-1]:
        typed = typed[part]
    if kind == KEPT:
        typed[path[-1]] = context["kept"]
        return
    for key in [key for key in typed if key == path[-1] or str(key) == str(path[-1])]:
        del typed[key]


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    return [_copy(item) for item in value] if isinstance(value, list) else value
