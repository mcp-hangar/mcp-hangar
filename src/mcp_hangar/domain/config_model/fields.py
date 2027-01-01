"""Field types shared by the configuration models."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Annotated, Any, TypeVar

from pydantic import AfterValidator, BeforeValidator, SecretStr, ValidationError, WrapSerializer, WrapValidator
from pydantic_core import PydanticCustomError

from .base import KEPT, described


def _yaml_boolean(raw: Any) -> Any:
    if not isinstance(raw, bool):
        raise ValueError(f"must be true or false, unquoted and not from ${{VAR}}, got {type(raw).__name__}")
    return raw


#: Refuses anything but a YAML boolean: readers tested truthiness, so `"false"` read as true.
Boolean = Annotated[bool, BeforeValidator(_yaml_boolean)]


def _not_blank(text: str) -> str:
    if not text.strip():
        raise ValueError("must not be blank")
    return text


NonBlank = Annotated[str, AfterValidator(_not_blank)]

#: A credential. Its repr, its dump and its problems never show the value.
Secret = SecretStr

_K = TypeVar("_K")
_V = TypeVar("_V")

#: A map with free keys, typed by its key and value, that cannot be changed after the model is built.
FrozenMap = Annotated[
    Mapping[_K, _V],
    AfterValidator(MappingProxyType),
    WrapSerializer(lambda value, serialize: serialize(dict(value))),
]


def _items(raw: Any) -> Any:
    if not isinstance(raw, list):
        raise ValueError(f"must be a list, got {type(raw).__name__}")
    return tuple(raw)


#: A list, typed by its entries, that cannot be changed after the model is built.
FrozenList = Annotated[tuple[_V, ...], BeforeValidator(_items)]


def reads_as(read: Callable[[Any], Any]) -> WrapValidator:
    """In 2.x, keep a value the strict type rejects as *read* reads it, *read* being the 2.41.0 reader's conversion.

    A value *read* raises on, or whose reading the type still rejects, refuses. A number
    that came from `${VAR}` is a string, and reading it is no problem at all.
    """

    def validate(raw: Any, strict: Callable[[Any], Any]) -> Any:
        try:
            return strict(raw)
        except ValidationError as rejected:
            try:
                kept = strict(read(raw))
            except (TypeError, ValueError, OverflowError):  # a ValidationError is a ValueError
                raise rejected from None
            number = isinstance(raw, str) and raw != "" and isinstance(kept, int | float)
            context = {"message": described(rejected.errors()[0]), "refuses": False, "kept": kept, "number": number}
            raise PydanticCustomError(KEPT, "{message}", context) from None

    return WrapValidator(validate)
