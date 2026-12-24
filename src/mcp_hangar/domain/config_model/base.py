"""The base of every configuration model, and the one shape its errors take."""

from __future__ import annotations

from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, ModelWrapValidatorHandler, ValidationError, model_validator
from pydantic_core import ErrorDetails, InitErrorDetails, PydanticCustomError

#: The error types 2.x lets through outside a `RefusingModel`: a key no reader declares,
#: and a value the 2.41.0 reader accepted or replaced (`fields.reads_as`). Any other refuses.
UNKNOWN_KEY = "unknown_key"
KEPT = "kept"


def described(error: ErrorDetails) -> str:
    """What is wrong, in words that hold the value's type and never the value."""
    context = error.get("ctx") or {}
    if "message" in context:  # named already, by a field type or a nested model
        return str(context["message"])
    if error["type"] == "missing":
        return "required key is missing"
    if error["type"] == "value_error":  # raised by a validator of ours, in its own words
        return str(context["error"])
    text = "must be a mapping" if error["type"] in ("model_type", "dict_type") else error["msg"]
    return f"{text}, got {type(error['input']).__name__}"


class ConfigModel(BaseModel):
    """A block of the document. An unknown key warns in 2.x, a wrong value refuses unless its type says otherwise."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)

    refuses_everything: ClassVar[bool] = False

    @model_validator(mode="wrap")
    @classmethod
    def _name_the_problems(cls, data: Any, handler: ModelWrapValidatorHandler[Any]) -> Any:
        try:
            return handler(data)
        except ValidationError as exc:
            errors = [cls._described(error) for error in exc.errors()]
            raise ValidationError.from_exception_data(cls.__name__, errors, hide_input=True) from None

    @classmethod
    def _described(cls, error: ErrorDetails) -> InitErrorDetails:
        kind, context = error["type"], dict(error.get("ctx") or {})
        if kind in ("extra_forbidden", "invalid_key"):
            kind = UNKNOWN_KEY
            context = {"message": f"unknown key; allowed keys: {sorted(cls.model_fields)}", "refuses": False}
        elif "refuses" not in context:
            context = {"message": described(error), "refuses": True}
        context["refuses"] = context["refuses"] or cls.refuses_everything
        return {"type": PydanticCustomError(kind, "{message}", context), "loc": error["loc"], "input": None}


class RefusingModel(ConfigModel):
    """A block where 2.x refuses every problem too, nested ones included, whatever the strict setting.

    For the trust-boundary blocks (ADR-032 §5), and for a block whose 2.41.0 reader
    refused unknown keys itself.
    """

    refuses_everything: ClassVar[bool] = True
