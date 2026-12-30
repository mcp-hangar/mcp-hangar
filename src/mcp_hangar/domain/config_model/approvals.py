"""The `approvals` section, a trust boundary, with the blocks of its delivery channels (ADR-032 §1 and §5)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any, Self

from pydantic import ConfigDict, Field, ValidationError, ValidationInfo, model_validator

from .base import UNKNOWN_KEY, RefusingModel
from .fields import Boolean
from .plugins import NotLoaded, PluginModels, checked_block, problem

#: Channels that were core's own through 1.x. Their blocks are known keys with no plugin installed.
_FORMER_CHANNELS = frozenset({"slack", "webhook"})


class ApprovalDeliveryBlock(RefusingModel):
    """`approvals.delivery` (#914)."""

    required: Boolean = False


class ApprovalsBlock(RefusingModel):
    """`approvals`. An extra key is a channel's block when `channel`, a policy or an installed plugin names it."""

    model_config = ConfigDict(extra="allow")

    enabled: Boolean = True
    #: Any name: a channel nothing provides degrades with a warning (ADR-016).
    channel: str = "event_stream"
    delivery: ApprovalDeliveryBlock = ApprovalDeliveryBlock()
    #: How long a call stays held over stdio. Below the 60 s the MCP TypeScript SDK gives a
    #: request by default, the shortest limit measured; the Python SDK sets none. A client that
    #: times out first takes the refusal with it (ADR-029 s12.4).
    # No `reads_as`: its reader took the default for a `${VAR}`.
    stdio_wait_seconds: Annotated[int, Field(gt=0)] = 50

    def settings(self, channel: str) -> Any:
        """The block of *channel*: its plugin's sub-model, or as written when the plugin registers none."""
        return (self.model_extra or {}).get(channel)

    @model_validator(mode="after")
    def _check_the_channel_blocks(self, info: ValidationInfo) -> Self:
        plugins: PluginModels = (info.context or {}).get("channels", {})
        blocks = self.model_extra or {}
        problems = []
        for name, raw in blocks.items():
            model = plugins.get(name)
            if model is not None and model is not NotLoaded:
                blocks[name], found = checked_block(name, raw, model)
                problems += found
            elif name not in {self.channel, *_FORMER_CHANNELS, *plugins}:
                keys = sorted(type(self).model_fields)
                message = f"unknown key; allowed keys: {keys} and the block of a used or an installed channel"
                problems.append(problem(str(name), (), UNKNOWN_KEY, message))
        if problems:
            raise ValidationError.from_exception_data(type(self).__name__, problems, hide_input=True)
        return self

    def __repr_args__(self) -> Iterable[tuple[str | None, Any]]:
        """Without the channel blocks, which may hold a credential."""
        return [(name, value) for name, value in super().__repr_args__() if name in type(self).model_fields]
