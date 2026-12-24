"""Standalone digest validator for non-cloud mode (SEP-1766).

Validates tool digests against an in-process allowlist defined by DigestPolicy.
Produces DigestMismatchEvent when observed digest differs from expected.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from mcp_hangar.domain.events import DigestMismatchEvent
from mcp_hangar.domain.services.digest_computation import compute_digest_as, compute_three_digests, compute_tool_digest
from mcp_hangar.domain.services.pin_change import PinChange, PinChangeCause, PinChangeClass, classify_pin_change
from mcp_hangar.domain.value_objects.tool_digest import (
    UNREADABLE_PIN_SHA256,
    DescriptionChanges,
    DigestEnforcement,
    DigestPolicy,
    DigestUnknownPolicy,
    ToolDigest,
)

#: The longest matched text or annotation value a mismatch event carries, in characters. Its digests are whole.
_MAX_VALUE = 1024


class ApprovedText(Protocol):
    """What a pin approved, each None when nothing proves it (``pin_ledger.ApprovedDefinition``)."""

    @property
    def description(self) -> str | None: ...
    @property
    def annotations(self) -> Mapping[str, Any] | None: ...


@dataclass(frozen=True)
class PinVerdict:
    """A served definition that differs from its pin: the class, and whether it is refused (ADR-033 §4).

    Attributes:
        refused: Whether the call is refused and the tool withheld.
        change: The class and its reason, or None for a pin that cannot be classified.
        detail: The same for the mismatch event, with the three digests of each side. It
            holds text the upstream wrote: for operator surfaces only.
    """

    refused: bool
    change: PinChange | None
    detail: dict[str, Any]


def judge_pin(
    policy: DigestPolicy,
    pin: ToolDigest,
    observed: str,
    definition: dict[str, Any],
    *,
    upstream: str | None,
    approved: Callable[[], ApprovedText] | None = None,
) -> PinVerdict | None:
    """The one decision every surface that compares a pin asks; None when the definition matches.

    Args:
        policy: The mode and ``description_changes`` of the scope that holds *pin*.
        observed: The digest of *definition* in the form of *pin*.
        upstream: The identity of the upstream that serves *definition*.
        approved: Reads what *pin* approved. Called only when the class depends on it.
            Without it the change gets the stricter class.
    """
    moved = pin.upstream is not None and upstream != pin.upstream
    if observed == pin.sha256 and not moved:
        return None
    change: PinChange | None = None
    digests: dict[str, Any] = {}
    if pin.parts is not None:
        served = compute_three_digests(definition)
        digests = {"expected": asdict(pin.parts), "observed": asdict(served)}
        text = approved() if approved and not moved and served.structure == pin.parts.structure else None
        change = classify_pin_change(
            pin.parts,
            served,
            definition,
            approved_description=text.description if text else None,
            approved_annotations=text.annotations if text else None,
            pinned_upstream=pin.upstream,
            served_upstream=upstream,
        )
    elif moved:
        change = PinChange(PinChangeClass.UPSTREAM, PinChangeCause.UPSTREAM_MOVED, old=pin.upstream, new=upstream)
    served_anyway = (
        policy.description_changes is DescriptionChanges.RECORD
        and change is not None
        and change.change is PinChangeClass.DESCRIPTION_PLAIN
    )
    return PinVerdict(
        refused=policy.enforcement is DigestEnforcement.BLOCK and not served_anyway,
        change=change,
        detail={**_reason(pin, change), **digests},
    )


def _reason(pin: ToolDigest, change: PinChange | None) -> dict[str, Any]:
    if change is None:
        return {"class": None, "reason": "unreadable_pin" if pin.sha256 == UNREADABLE_PIN_SHA256 else "legacy_pin"}
    return {
        "class": change.change.value,
        "reason": change.cause.value,
        "subject": change.subject,
        "cues": [{"cue": cue, "matched_text": text[:_MAX_VALUE]} for cue, text in change.cues],
        "old": change.old and change.old[:_MAX_VALUE],
        "new": change.new and change.new[:_MAX_VALUE],
        "screen_version": change.screen_version,
    }


@dataclass(frozen=True)
class DigestValidationResult:
    """Result of validating a single tool's digest against the policy."""

    tool_name: str
    valid: bool
    blocked: bool
    event: DigestMismatchEvent | None


class DigestValidator:
    """Validates tool digests against a DigestPolicy allowlist.

    Stateless service: instantiate with a policy, call validate_tool() per tool.
    Emits DigestMismatchEvent objects for each mismatch (caller publishes them).
    """

    def __init__(self, policy: DigestPolicy) -> None:
        self._policy = policy

    @property
    def policy(self) -> DigestPolicy:
        return self._policy

    def validate_tool(
        self,
        tool: dict[str, Any],
        mcp_server_id: str,
        correlation_id: str,
        tenant_id: str | None = None,
        upstream: str | None = None,
        approved: Callable[[], ApprovedText] | None = None,
    ) -> DigestValidationResult:
        """Validate a single tool schema against the digest policy.

        Args:
            tool: Tool schema dict (from tools/list response).
            mcp_server_id: Identifier of the MCP server providing the tool.
            correlation_id: Request correlation ID for audit trail.
            tenant_id: Tenant whose pin is being checked (per-tenant pinning);
                recorded on any emitted DigestMismatchEvent.
            upstream: The identity of the upstream that served the tool
                (``McpServer.upstream_identity()``). A pin bound to an upstream
                (``ToolDigest.upstream``) is a mismatch for any other, however
                identical the definition (#1802).
            approved: Reads what the pin approved, see `judge_pin`.

        Returns:
            DigestValidationResult with validation outcome and optional event.
        """
        observed = compute_tool_digest(tool)
        expected = self._policy.get_expected_digest(observed.tool_name)

        if expected is None:
            return self._handle_unknown_tool(
                observed.tool_name, observed.sha256, mcp_server_id, correlation_id, tenant_id
            )

        observed_sha256 = compute_digest_as(expected.form, tool)
        verdict = judge_pin(self._policy, expected, observed_sha256, tool, upstream=upstream, approved=approved)
        if verdict is None:
            return DigestValidationResult(tool_name=observed.tool_name, valid=True, blocked=False, event=None)

        moved = expected.upstream is not None and upstream != expected.upstream
        event = DigestMismatchEvent(
            tool_name=observed.tool_name,
            expected_digest=expected.sha256,
            observed_digest=observed_sha256,
            enforcement=self._policy.enforcement.value,
            mcp_server_id=mcp_server_id,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
            expected_upstream=expected.upstream if moved else None,
            observed_upstream=upstream if moved else None,
            refused=verdict.refused,
            change=verdict.detail,
        )
        return DigestValidationResult(observed.tool_name, valid=False, blocked=verdict.refused, event=event)

    def validate_tool_list(
        self,
        tools: list[dict[str, Any]],
        mcp_server_id: str,
        correlation_id: str,
    ) -> list[DigestValidationResult]:
        """Validate all tools from a tools/list response.

        Returns a list of results, one per tool. Only tools with issues
        will have event != None.
        """
        return [self.validate_tool(tool, mcp_server_id, correlation_id) for tool in tools]

    def _handle_unknown_tool(
        self,
        tool_name: str,
        observed_digest: str,
        mcp_server_id: str,
        correlation_id: str,
        tenant_id: str | None = None,
    ) -> DigestValidationResult:
        unknown_policy = self._policy.unknown

        if unknown_policy == DigestUnknownPolicy.ALLOW_UNVERIFIED:
            return DigestValidationResult(tool_name=tool_name, valid=True, blocked=False, event=None)

        event = DigestMismatchEvent(
            mcp_server_id=mcp_server_id,
            tool_name=tool_name,
            expected_digest=None,
            observed_digest=observed_digest,
            enforcement=unknown_policy.value,
            correlation_id=correlation_id,
            tenant_id=tenant_id,
        )

        blocked = unknown_policy == DigestUnknownPolicy.BLOCK
        return DigestValidationResult(tool_name=tool_name, valid=False, blocked=blocked, event=event)
