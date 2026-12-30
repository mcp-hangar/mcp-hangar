"""Check a plugin's block with the sub-model the plugin registers (ADR-032 §1)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

from .base import UNKNOWN_KEY, described

#: A plugin's name -> the sub-model it registers, or None when it registers none.
PluginModels = Mapping[str, type[BaseModel] | None]

#: Context of an error whose text repeats an exception, the plugin's included, or a part of the value.
_MAY_QUOTE = frozenset({"error", "tag"})


class NotLoaded(BaseModel):
    """Stands in for the sub-model of a plugin that is missing or does not load. Its block is not checked (ADR-016)."""


def problem(name: str, loc: tuple[str | int, ...], kind: str, message: str) -> InitErrorDetails:
    """One refused thing in the block *name*."""
    error = PydanticCustomError(kind, "{message}", {"message": message, "refuses": True})
    return {"type": error, "loc": (name, *loc), "input": None}


def checked_block(name: str, raw: Any, model: type[BaseModel]) -> tuple[Any, list[InitErrorDetails]]:
    """*raw* as *model* reads it, with no extra key at any depth whatever the plugin declares, or its problems."""
    try:
        return model.model_validate(raw, extra="forbid"), []
    except ValidationError as exc:
        return raw, [_problem_of(name, error) for error in exc.errors()]
    except Exception as exc:  # noqa: BLE001 -- the plugin's own code; what it raises may quote the block
        return raw, [problem(name, (), "plugin", f"the plugin's check failed with {type(exc).__name__}")]


def _problem_of(name: str, error: ErrorDetails) -> InitErrorDetails:
    if error["type"] in ("extra_forbidden", "invalid_key"):
        return problem(name, error["loc"], UNKNOWN_KEY, "unknown key")
    if (
        _MAY_QUOTE & (error.get("ctx") or {}).keys() or "url" not in error
    ):  # a type pydantic does not document is a plugin's
        return problem(name, error["loc"], "plugin", f"the plugin refuses it, got {type(error['input']).__name__}")
    return problem(name, error["loc"], error["type"], described(error))
