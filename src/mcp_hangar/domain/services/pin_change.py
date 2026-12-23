"""What a change to a pinned tool is: one class, with its reason (ADR-033 §3 and §5).

A pin of three digests says *that* a served definition differs from the approved
one. ``classify_pin_change`` says *how*: another upstream, a structural change, a
description change that carries a new cue, or a plain one. What a class does under
an enforcement mode is the caller's decision.

The class is a function of the arguments and of ``SCREEN_VERSION`` alone. No I/O,
no clock and no list of running servers takes part, so two replicas that read the
same approved definition agree. Whatever cannot be judged gets the stricter class.

A legacy pin (one digest) has no class, and a definition that does not validate as
an MCP ``Tool`` is withheld before it is classified. Neither belongs here.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

import jcs

from mcp_hangar.domain.services.description_screen import SCREEN_VERSION, CueOccurrence, screen_occurrences

#: The longest description or ``annotations.title`` that is screened, in UTF-8 bytes. The pin ledger
#: keeps an approved text up to the same bound. A longer text on either side is ``description_cue``.
MAX_SCREENED_TEXT_BYTES = 16 * 1024

DESCRIPTION = "description"
TITLE = "annotations.title"

#: Each hint's cautious value, which is also its default when absent (MCP 2025-11-25, ToolAnnotations).
_CAUTIOUS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}

#: A sentence ends at a line break, or at `.`, `!` or `?` before whitespace or the end of the text.
#: Only CR and LF are line breaks: a break taken too often would cut an addition off an approved cue.
_SENTENCE_END = re.compile(r"[\r\n]+|(?<=[.!?])(?=\s|\Z)")


class PinDigests(Protocol):
    """The three digests of a pin or of a served definition, each a SHA-256 in hex."""

    @property
    def structure(self) -> str: ...
    @property
    def description(self) -> str: ...
    @property
    def annotations(self) -> str: ...


class PinChangeClass(StrEnum):
    UPSTREAM = "upstream"
    STRUCTURAL = "structural"
    DESCRIPTION_CUE = "description_cue"
    DESCRIPTION_PLAIN = "description_plain"


class PinChangeCause(StrEnum):
    """Which rule gave the class."""

    UPSTREAM_MOVED = "upstream_moved"
    STRUCTURE_CHANGED = "structure_changed"
    APPROVED_ANNOTATIONS_UNAVAILABLE = "approved_annotations_unavailable"
    ANNOTATION_LOOKS_SAFER = "annotation_looks_safer"
    ANNOTATION_WITHOUT_DIRECTION = "annotation_without_direction"
    APPROVED_TEXT_UNAVAILABLE = "approved_text_unavailable"
    TEXT_TOO_LONG = "text_too_long"
    NEW_CUE = "new_cue"
    NO_NEW_CUE = "no_new_cue"
    ANNOTATION_NOT_SAFER = "annotation_not_safer"


@dataclass(frozen=True)
class PinChange:
    """The class of one change and its reason.

    The reason holds text the upstream wrote. It is for operator surfaces only and
    never for a client, and every sink that carries it escapes it.

    Attributes:
        change: The class.
        cause: The rule that gave it.
        subject: ``description``, ``annotations.title`` or the annotation's name.
        cue: The cue class of a new cue.
        evidence: The text that cue matched.
        cues: Every class of new cue in that text, with the first text each matched.
        old: The approved value of an annotation as JSON, or the pin's upstream. None when absent.
        new: The served value of an annotation as JSON, or the serving upstream. None when absent.
        screen_version: The version of the screen that judged it.
    """

    change: PinChangeClass
    cause: PinChangeCause
    subject: str | None = None
    cue: str | None = None
    evidence: str | None = None
    cues: tuple[tuple[str, str], ...] = field(default=(), compare=False)
    old: str | None = None
    new: str | None = None
    screen_version: int = SCREEN_VERSION


def classify_pin_change(
    pin: PinDigests,
    served: PinDigests,
    definition: Mapping[str, Any],
    *,
    approved_description: str | None = None,
    approved_annotations: Mapping[str, Any] | None = None,
    pinned_upstream: str | None = None,
    served_upstream: str | None = None,
) -> PinChange | None:
    """The class of the difference between a three-digest pin and the definition served now.

    Args:
        pin: The digests an administrator approved.
        served: The digests of *definition*.
        definition: The tool as ``tools/list`` returned it, already validated.
        approved_description: The approved text (``""`` when the tool had none), or None when it is
            not available. It is used only when it hashes to the pin's digest.
        approved_annotations: The approved object, under the same rule.
        pinned_upstream: The upstream the pin is bound to, or None for an unbound pin.
        served_upstream: The upstream that serves *definition*.

    Returns:
        The first class of ADR-033 §3 that applies, or None when nothing differs.
    """
    if pinned_upstream is not None and served_upstream != pinned_upstream:
        return PinChange(
            PinChangeClass.UPSTREAM, PinChangeCause.UPSTREAM_MOVED, old=pinned_upstream, new=served_upstream
        )
    if served.structure != pin.structure:
        return PinChange(PinChangeClass.STRUCTURAL, PinChangeCause.STRUCTURE_CHANGED)

    texts: list[tuple[str, str | None, str]] = []
    if served.description != pin.description:
        approved = approved_description
        if approved is not None and _sha256(_utf8(approved)) != pin.description:
            approved = None
        texts.append((DESCRIPTION, approved, definition.get("description") or ""))

    cautious: PinChange | None = None
    if served.annotations != pin.annotations:
        old = approved_annotations
        if old is None or _json_sha256(old) != pin.annotations:
            return PinChange(PinChangeClass.STRUCTURAL, PinChangeCause.APPROVED_ANNOTATIONS_UNAVAILABLE)
        new = definition.get("annotations") or {}
        cautious = _judge_annotations(old, new)
        if cautious is not None and cautious.change is PinChangeClass.STRUCTURAL:
            return cautious
        if _json(old, "title") != _json(new, "title"):
            texts.append((TITLE, old.get("title") or "", new.get("title") or ""))
        elif cautious is None:  # the digests differ and no member does: *served* is not of *definition*
            return PinChange(PinChangeClass.STRUCTURAL, PinChangeCause.ANNOTATION_WITHOUT_DIRECTION)

    plain: PinChange | None = None
    for subject, approved, text in texts:
        judged = _judge_text(subject, approved, text, definition.get("inputSchema"))
        if judged.change is PinChangeClass.DESCRIPTION_CUE:
            return judged
        plain = plain or judged
    return plain or cautious


def _judge_annotations(old: Mapping[str, Any], new: Mapping[str, Any]) -> PinChange | None:
    """The first structural change among the members, else the first change; None when only `title` moved."""
    harmless: PinChange | None = None
    for name in sorted({*old, *new} - {"title"}):
        before, after = _json(old, name), _json(new, name)
        if before == after:  # compared as JSON, where `1` is not `true`
            continue
        change, cause = PinChangeClass.STRUCTURAL, PinChangeCause.ANNOTATION_WITHOUT_DIRECTION
        cautious = _CAUTIOUS.get(name)
        if cautious is not None:
            was, now = old.get(name, cautious), new.get(name, cautious)
            if isinstance(was, bool) and isinstance(now, bool):
                if was is cautious and now is not cautious:
                    cause = PinChangeCause.ANNOTATION_LOOKS_SAFER
                else:
                    change, cause = PinChangeClass.DESCRIPTION_PLAIN, PinChangeCause.ANNOTATION_NOT_SAFER
        judged = PinChange(change, cause, subject=name, old=before, new=after)
        if change is PinChangeClass.STRUCTURAL:
            return judged
        harmless = harmless or judged
    return harmless


def _judge_text(subject: str, approved: str | None, text: str, input_schema: Any) -> PinChange:
    if approved is None:
        return PinChange(PinChangeClass.DESCRIPTION_CUE, PinChangeCause.APPROVED_TEXT_UNAVAILABLE, subject=subject)
    if max(len(_utf8(approved)), len(_utf8(text))) > MAX_SCREENED_TEXT_BYTES:
        return PinChange(PinChangeClass.DESCRIPTION_CUE, PinChangeCause.TEXT_TOO_LONG, subject=subject)
    known = {(cue.cue, run) for cue, run in _cues_with_sentences(approved, input_schema)}
    new: dict[str, str] = {}
    for cue, run in _cues_with_sentences(text, input_schema):
        if (cue.cue, run) not in known:
            new.setdefault(cue.cue, cue.evidence)
    if new:
        cues = tuple(new.items())
        return PinChange(
            PinChangeClass.DESCRIPTION_CUE,
            PinChangeCause.NEW_CUE,
            subject=subject,
            cue=cues[0][0],
            evidence=cues[0][1],
            cues=cues,
        )
    return PinChange(PinChangeClass.DESCRIPTION_PLAIN, PinChangeCause.NO_NEW_CUE, subject=subject)


def _cues_with_sentences(text: str, input_schema: Any) -> list[tuple[CueOccurrence, tuple[str, ...]]]:
    """Each cue with the run of sentences its match overlaps."""
    sentences = _sentences(text)
    found = []
    first = 0
    for cue in screen_occurrences(text, input_schema):  # by position, so the search only moves on
        while first < len(sentences) and sentences[first][1] <= cue.start:
            first += 1
        last = first
        while last < len(sentences) and sentences[last][0] < cue.end:
            last += 1
        found.append((cue, tuple(sentence for _, _, sentence in sentences[first:last])))
    return found


def _sentences(text: str) -> list[tuple[int, int, str]]:
    """The sentences of *text* with their positions; whitespace between two belongs to neither."""
    sentences = []
    start = 0
    for end, following in [*(match.span() for match in _SENTENCE_END.finditer(text)), (len(text), len(text))]:
        piece = text[start:end]
        sentence = piece.strip()
        if sentence:
            begin = start + len(piece) - len(piece.lstrip())
            sentences.append((begin, begin + len(sentence), sentence))
        start = following
    return sentences


def _json(members: Mapping[str, Any], name: str) -> str | None:
    return jcs.canonicalize(members[name]).decode("utf-8") if name in members else None


def _json_sha256(value: Mapping[str, Any]) -> str | None:
    try:
        return _sha256(jcs.canonicalize(dict(value)))
    except (TypeError, ValueError):  # not JSON, so it is not what was approved
        return None


def _utf8(text: str) -> bytes:
    return text.encode("utf-8", "surrogatepass")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
