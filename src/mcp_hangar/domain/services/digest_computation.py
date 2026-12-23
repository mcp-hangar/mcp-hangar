"""Digest computation for MCP tool schemas (SEP-1766).

Produces deterministic SHA-256 fingerprints from tool schema dicts,
enabling drift detection and allowlist-based pinning.

Uses RFC 8785 (JCS) canonicalization for cross-SDK interoperability.
"""

from __future__ import annotations

import hashlib
from typing import Any

import jcs

from mcp_hangar.domain.value_objects.tool_digest import DigestParts, PinForm, ToolDigest


def _is_meaningful(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (dict, list, str)) and len(value) == 0:
        return False
    return True


def compute_tool_digest(tool: dict[str, Any]) -> ToolDigest:
    """Compute the canonical SHA-256 digest of a tool schema.

    Canonical form: RFC 8785 JCS-serialized JSON containing only the
    fields {name, description, inputSchema, outputSchema}.
    Fields that are None, empty dict, empty list, or empty string
    are treated as absent and omitted from the canonical payload.

    Args:
        tool: Tool schema dict as returned by MCP tools/list.
              Expected keys: name, description, inputSchema, outputSchema.

    Returns:
        ToolDigest with the computed sha256 hex string.

    Raises:
        ValueError: If tool has no 'name' key or name is not a non-empty string.
    """
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("tool missing required string field 'name'")

    canonical_payload: dict[str, Any] = {"name": name}

    for field in ("description", "inputSchema", "outputSchema"):
        value = tool.get(field)
        if _is_meaningful(value):
            canonical_payload[field] = value

    serialized = jcs.canonicalize(canonical_payload)  # bytes, RFC 8785
    sha256_hex = hashlib.sha256(serialized).hexdigest()

    return ToolDigest(tool_name=name, sha256=sha256_hex)


def compute_digest_parts(tool: dict[str, Any]) -> tuple[str, str | None]:
    """The two halves of a tool's definition, hashed apart: ``(structure, description)`` (#1800).

    The structure is the name and the schemas, the description the text a model
    reads. A pin records both beside the whole, so a history can say which half
    changed. The description is ``None`` when the tool has none. The whole-tool
    digest (``compute_tool_digest``) stays what is pinned and compared.
    """
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("tool missing required string field 'name'")
    structure: dict[str, Any] = {"name": name}
    for field in ("inputSchema", "outputSchema"):
        value = tool.get(field)
        if _is_meaningful(value):
            structure[field] = value
    description = tool.get("description")
    return (
        hashlib.sha256(jcs.canonicalize(structure)).hexdigest(),
        hashlib.sha256(description.encode("utf-8")).hexdigest()
        if isinstance(description, str) and _is_meaningful(description)
        else None,
    )


def compute_three_digests(tool: dict[str, Any]) -> DigestParts:
    """The three digests a three-digest pin holds (ADR-033 §2).

    Unlike the whole digest, the structure tells an absent ``outputSchema`` from
    ``{}``: "no output schema" and "the empty schema" promise different things.
    A ``null`` member is an absent one. An absent description has the digest of
    the empty string, and absent ``annotations`` that of ``{}``.

    Raises:
        ValueError: The tool has no name, or a value RFC 8785 cannot represent.
        TypeError: The description is not a string.
    """
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError("tool missing required string field 'name'")
    description = tool.get("description")
    if description is not None and not isinstance(description, str):
        raise TypeError("tool description is not a string")
    structure: dict[str, Any] = {"name": name}
    structure.update({key: tool[key] for key in ("inputSchema", "outputSchema") if tool.get(key) is not None})
    annotations = tool.get("annotations")
    return DigestParts(
        structure=hashlib.sha256(jcs.canonicalize(structure)).hexdigest(),
        description=hashlib.sha256((description or "").encode("utf-8")).hexdigest(),
        annotations=hashlib.sha256(jcs.canonicalize({} if annotations is None else annotations)).hexdigest(),
    )


def compute_digest_as(form: PinForm, tool: dict[str, Any]) -> str:
    """The digest of *tool* to compare with the ``sha256`` of a pin of *form*."""
    if form is PinForm.THREE_DIGEST:
        return compute_three_digests(tool).sha256
    return compute_tool_digest(tool).sha256
