"""Config-driven, opt-in registration of built-in interceptors (validators).

Operators enable specific built-in validators via an ``interceptors:`` config
section (see ``config.yaml.example``). This is **off by default**: an empty or
absent spec list produces an empty :class:`ValidatorPipeline`, so nothing runs
and behavior is unchanged.

The spec shape (v1)::

    interceptors:
      validators:
        - type: payload_size
          max_bytes: 1000000

Registration order follows source order (deterministic). The configuration model
(`domain.config_model.trust`) holds the types there are and what each takes.
"""

from __future__ import annotations

from collections.abc import Iterable

from mcp_hangar.application.services.validator_pipeline import ValidatorPipeline
from mcp_hangar.application.validators.payload_size import PayloadSizeValidator
from mcp_hangar.domain.config_model import PayloadSizeBlock


def build_validator_pipeline(specs: Iterable[PayloadSizeBlock] = ()) -> ValidatorPipeline:
    """Build a :class:`ValidatorPipeline` from the checked specs, in source order. None registers no validators."""
    pipeline = ValidatorPipeline()
    for spec in specs:
        pipeline.register(PayloadSizeValidator(max_bytes=spec.max_bytes, priority_hint=spec.priority_hint))
    return pipeline


__all__ = ["build_validator_pipeline"]
