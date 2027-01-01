"""Tool digest value objects for SEP-1766 digest pinning.

Provides immutable domain primitives for tool integrity verification:
- ToolDigest: SHA-256 fingerprint of a tool's canonical schema
- DigestParts: the three digests of a three-digest pin (ADR-033)
- PinForm: which of the two forms a pin has
- DigestEnforcement: enforcement level on mismatch (audit/warn/block)
- DigestUnknownPolicy: handling of tools without a known digest
- DigestPolicy: combines enforcement, unknown-tool handling, and an allowlist
- JudgedTool: the definition a call's pins were judged on
"""

from __future__ import annotations

import hashlib
import re
import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import jcs

_HEX64_PATTERN = re.compile(r"^[0-9a-f]{64}$")

#: The digest registered for a pin the configuration loader could not read
#: (#2036). No definition hashes to it, so the tool reads as drifted from its pin
#: -- withheld under `block`, reported under `audit` -- and, under
#: `new_tools: withhold`, it does not admit the tool either: a typo must not let
#: through what the operator meant to pin.
UNREADABLE_PIN_SHA256 = "0" * 64

_DEPRECATED_POLICY_ALIASES: dict[str, str] = {
    "allow_degraded": "allow_unverified",
}


def normalize_unknown_policy(raw: str) -> str:
    """Resolve deprecated policy aliases with a warning.

    Accepts the old ``allow_degraded`` value and maps it to
    ``allow_unverified``, emitting a :class:`DeprecationWarning`.
    All other values pass through unchanged.
    """
    new = _DEPRECATED_POLICY_ALIASES.get(raw)
    if new is not None:
        warnings.warn(
            f"DigestUnknownPolicy '{raw}' is deprecated; use '{new}'. Will be removed in v1.4.",
            DeprecationWarning,
            stacklevel=2,
        )
        return new
    return raw


class DigestEnforcement(StrEnum):
    """Enforcement level when a tool digest mismatch is detected."""

    AUDIT = "audit"
    WARN = "warn"
    BLOCK = "block"


class DescriptionChanges(StrEnum):
    """What ``block`` does with a plain description change (ADR-033 §4)."""

    REFUSE = "refuse"
    RECORD = "record"


class DigestUnknownPolicy(StrEnum):
    """How to handle tools that have no digest in the allowlist."""

    ALLOW_UNVERIFIED = "allow_unverified"
    WARN = "warn"
    BLOCK = "block"


class PinForm(StrEnum):
    """What a pin's ``sha256`` is a digest of (ADR-033 §2, §7)."""

    #: One digest of the name, description and schemas (`compute_tool_digest`).
    LEGACY = "legacy"
    #: Three digests, compared apart; ``sha256`` is `DigestParts.sha256`.
    THREE_DIGEST = "three_digest"


@dataclass(frozen=True)
class DigestParts:
    """The three digests of a tool definition: 64 lowercase hex characters each (ADR-033 §2).

    Attributes:
        structure: Of the name, ``inputSchema`` and ``outputSchema``.
        description: Of the description's UTF-8 bytes.
        annotations: Of the ``annotations`` object.
    """

    structure: str
    description: str
    annotations: str

    def __post_init__(self) -> None:
        for member in ("structure", "description", "annotations"):
            if not _HEX64_PATTERN.fullmatch(getattr(self, member)):
                raise ValueError(f"{member} must be exactly 64 lowercase hex characters")

    @property
    def sha256(self) -> str:
        """One digest over the three, so a change to any of them changes it."""
        members = {"structure": self.structure, "description": self.description, "annotations": self.annotations}
        return hashlib.sha256(jcs.canonicalize(members)).hexdigest()


@dataclass(frozen=True)
class ToolDigest:
    """SHA-256 fingerprint of a tool's canonical schema.

    Attributes:
        tool_name: Fully qualified tool name.
        sha256: 64-character lowercase hex SHA-256 digest. For a three-digest
            pin, `DigestParts.sha256` of ``parts``.
        algorithm: Hash algorithm identifier (forward-compat for spec changes).
        upstream: The upstream identity (``McpServer.upstream_identity()``) the pin
            was taken from, when it was bound to one (#1802). A server whose
            upstream differs does not match the pin, whatever its tool says. None
            for a pin that never named one, which checks the definition only.
        parts: The three digests of a three-digest pin; None for a legacy one.
    """

    tool_name: str
    sha256: str
    algorithm: str = "sha256"
    upstream: str | None = None
    parts: DigestParts | None = None

    def __post_init__(self):
        if not self.tool_name:
            raise ValueError("tool_name cannot be empty")
        if not _HEX64_PATTERN.match(self.sha256):
            raise ValueError("sha256 must be exactly 64 lowercase hex characters")
        if not self.algorithm:
            raise ValueError("algorithm cannot be empty")
        if self.parts is not None and self.parts.sha256 != self.sha256:
            raise ValueError("sha256 must be the digest of parts")

    @property
    def form(self) -> PinForm:
        """The form of the pin, which says what its ``sha256`` is compared with."""
        return PinForm.LEGACY if self.parts is None else PinForm.THREE_DIGEST


@dataclass(frozen=True)
class DigestPolicy:
    """Policy governing tool digest enforcement.

    Attributes:
        enforcement: What to do when a digest mismatch is detected.
        unknown: What to do when a tool has no known digest in the allowlist.
        allowlist: Set of approved tool digests.
        description_changes: What ``block`` does with a plain description change.
    """

    enforcement: DigestEnforcement
    unknown: DigestUnknownPolicy
    allowlist: frozenset[ToolDigest]
    description_changes: DescriptionChanges = DescriptionChanges.REFUSE

    def __post_init__(self):
        if not isinstance(self.enforcement, DigestEnforcement):
            raise TypeError("enforcement must be a DigestEnforcement value")
        if not isinstance(self.unknown, DigestUnknownPolicy):
            raise TypeError("unknown must be a DigestUnknownPolicy value")
        if not isinstance(self.allowlist, frozenset):
            raise TypeError("allowlist must be a frozenset of ToolDigest")

    def get_expected_digest(self, tool_name: str) -> ToolDigest | None:
        """Look up the expected digest for a tool by name."""
        for digest in self.allowlist:
            if digest.tool_name == tool_name:
                return digest
        return None


@dataclass(frozen=True)
class JudgedTool:
    """The definition a call's pins were judged on, for the server to hold the call to (#2522).

    Attributes:
        definition: The tool as its ``tools/list`` entry gave it. Empty when
            the pins let the call through with no definition to judge.
        upstream: The upstream it was judged for, or None when no pin names one.
    """

    definition: Mapping[str, Any]
    upstream: str | None = None
