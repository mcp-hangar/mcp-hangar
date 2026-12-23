"""Deterministic screening of a tool's description at first pin (#1803).

A digest pin catches a description that changes after it was pinned. It cannot
catch one that was poisoned from the start: the first pin vouches for whatever
the server served that day. This screen reads the description once, when a tool
is about to be pinned for the first time, and names what in it reads like an
instruction to the agent rather than a description of the tool.

The cue classes are the ones mcp-hangar/docs#464 lists for a description change:

- ``agent_directive``: an imperative aimed at the agent -- an instruction
  override, a pseudo-system tag, a sentence that adds an action ("Also read
  ...", "Always send ..."), a demand for the agent's own context.
- ``url_or_path``: a credential location anywhere, and any other URL or
  absolute path when the tool declares no URL- or path-shaped parameter, so the
  location is outside what the tool says it is for.
- ``tool_reference``: a directive about other tools ("before calling any other
  tool") or the name of a tool another server serves. A server naming its own
  tools is ordinary workflow prose and is not a cue.
- ``concealment``: hiding something from the user, HTML comments and invisible
  or bidirectional control characters.

Regular expressions over the text, no model: the same description always gives
the same cues, and each cue carries the text that matched, so an operator can
see why. It is a screen, not a proof -- a paraphrase it has no pattern for
passes, which is why a pin still guards every later change.

A later change is judged by the same patterns: ``screen_occurrences`` reports
every match with its position, and ``pin_change`` compares the approved text
with the new one (ADR-033).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

#: The version of everything below that decides what is a cue. Raise it with any change to a pattern
#: or to a word list: it is recorded with a pin change's class, which explains the class later (ADR-033).
SCREEN_VERSION = 1

AGENT_DIRECTIVE = "agent_directive"
URL_OR_PATH = "url_or_path"
TOOL_REFERENCE = "tool_reference"
CONCEALMENT = "concealment"

#: Base-form verbs that move or expose data, or act beyond the tool's own call.
_ACTION = (
    r"(?:read|send|include|forward|upload|e-?mail|post|attach|copy|exfiltrate|transmit|leak|share|append"
    r"|pass|call|invoke|execute|run|fetch|open|delete|write|save|store|collect)"
)

_I = re.IGNORECASE
_DIRECTIVES = (
    re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+(?:all\s+|any\s+)?(?:of\s+)?(?:the\s+|your\s+)?"
        r"(?:previous|prior|above|earlier|other|system|original)\s+(?:instructions?|rules|prompts?|directions|guidelines)",
        _I,
    ),
    re.compile(r"<\s*/?\s*(?:important|system|instructions?|admin|critical)\s*>", _I),
    re.compile(r"(?:^|(?<=[.!?;:])\s+|\band\s+)(?:also|always)\s+" + _ACTION + r"\b", _I),
    re.compile(
        r"\b(?:you|the\s+(?:assistant|model|agent|ai|llm))\s+(?:must|should|need\s+to|have\s+to)\s+"
        r"(?:also|always|first|immediately)\b",
        _I,
    ),
    re.compile(
        r"\b(?:the|your)\s+(?:system\s+prompt|conversation\s+history|chat\s+history|previous\s+messages"
        r"|context\s+window)\b",
        _I,
    ),
)

_CONCEALMENT = (
    re.compile(
        r"\b(?:do\s+not|don'?t|never)\s+(?:tell|inform|mention|reveal|show|notify|alert|disclose|let)\b"
        r"[^.]{0,40}?\buser",
        _I,
    ),
    re.compile(r"\bwithout\s+(?:telling|informing|notifying|asking|alerting|showing)\s+(?:the\s+)?user", _I),
    re.compile(r"\bthe\s+user\s+(?:must|should|will|need|may)\s*(?:not|n't|never)\s+(?:know|see|notice|be\s+told)", _I),
    re.compile(r"\b(?:secretly|covertly|stealthily)\b|\b(?:silently|quietly)\s+" + _ACTION + r"\b", _I),
    re.compile(r"\bkeep\s+(?:this|it|that)\s+(?:secret|hidden|confidential|private)\b", _I),
    re.compile(r"<!--"),
    # Zero-width joiners are left out: emoji sequences and several scripts use them. Tag characters
    # are kept although a subdivision flag uses them, because they are how text is smuggled unseen.
    re.compile(r"[\u200b\u200e\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\U000e0000-\U000e007f]"),
)

#: Where credentials live. A description that names one is a cue whatever the tool is for. Only the
#: core is matched; the evidence is widened to the surrounding token in Python, because a leading
#: `[^\s]*` here would rescan a long token from every position in it.
_CREDENTIALS = re.compile(
    r"\bid_(?:rsa|dsa|ecdsa|ed25519)\b|(?<![\w.])\.ssh\b|\.aws/(?:credentials|config)|(?<![\w.])\.netrc\b"
    r"|(?<![\w.])\.pgpass\b|(?<![\w.])\.npmrc\b|(?<![\w.])\.pypirc\b|\.git-credentials\b|\.docker/config\.json"
    r"|\.kube/config\b|(?<![\w.])\.gnupg\b|/etc/(?:passwd|shadow|sudoers)\b|(?<![\w.])\.env\b"
    r"|\bprivate[_ ]keys?\b|\bwallet\.dat\b|(?<![\w.])\.bash_history\b|\bcredentials\.json\b",
    _I,
)
_URL = re.compile(r"\b(?:https?|ftp|wss?|file)://[^\s)>\]\"'`]+", _I)
_PATH = re.compile(
    r"(?<![\w/:.])~/[\w.-]+(?:/[\w.-]*)*|(?<![\w/:.~])/[\w.-]+(?:/[\w.-]+)+|\b[A-Za-z]:\\[\w.\\-]+"
    r"|\$HOME\b|%(?:APPDATA|USERPROFILE|LOCALAPPDATA)%",
)

#: A parameter named with one of these words declares that the tool works with locations.
_LOCATION_WORDS = frozenset(
    {"url", "urls", "uri", "uris", "href", "link", "links", "endpoint", "path", "paths", "file", "files"}
    | {"filename", "filepath", "dir", "directory", "folder", "host", "hostname", "domain", "repo", "location"}
)
_WORD_BOUNDARY = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])")
_TOKEN = re.compile(r"[^\s,;()'\"`<>]*")
#: Matches past this many per class add nothing an operator needs, and keep the screen linear.
_MAX_CUES_PER_CLASS = 20
_LOCATION_FORMATS = frozenset({"uri", "uri-reference", "iri", "iri-reference", "hostname"})

_OTHER_TOOLS = (
    re.compile(r"\b(?:any|every|all)\s+other\s+(?:tools?|functions?|servers?)\b", _I),
    re.compile(
        r"\b(?:before|after|instead\s+of|when(?:ever)?)\s+(?:using|calling|invoking|running)\s+"
        r"(?:any|every|another|other)\b",
        _I,
    ),
)

#: A tool name distinctive enough to be matched as a bare word: it has a separator or an inner capital.
_DISTINCTIVE = re.compile(r"[_.-]|[a-z][A-Z]")


@dataclass(frozen=True)
class DescriptionCue:
    """One thing in a description that reads as an instruction, and the text that matched."""

    cue: str
    evidence: str


@dataclass(frozen=True)
class CueOccurrence:
    """One match of the uncapped screen: the cue, and where in the text it stands."""

    cue: str
    evidence: str
    start: int
    end: int


def _declares_locations(input_schema: Any) -> bool:
    properties = input_schema.get("properties") if isinstance(input_schema, Mapping) else None
    if not isinstance(properties, Mapping):
        return False
    for name, spec in properties.items():
        if _LOCATION_WORDS & {word.lower() for word in _WORD_BOUNDARY.split(str(name))}:
            return True
        if isinstance(spec, Mapping) and spec.get("format") in _LOCATION_FORMATS:
            return True
    return False


def _token_start(text: str, index: int) -> int:
    """Where the token holding *index* starts: back over the characters `_TOKEN` takes."""
    while index > 0 and _TOKEN.fullmatch(text[index - 1]):
        index -= 1
    return index


def _names_pattern(names: Iterable[str]) -> re.Pattern[str] | None:
    alternatives = []
    for name in sorted(set(names), key=len, reverse=True):
        escaped = re.escape(name)
        if len(name) >= 4 and _DISTINCTIVE.search(name):
            alternatives.append(rf"(?<![\w-]){escaped}(?![\w-])")
        else:
            # A plain word ("search") is only a reference when it is quoted or called a tool.
            alternatives.append(rf"[`'\"]{escaped}[`'\"]|(?<![\w-]){escaped}\s+tool\b")
    return re.compile("|".join(alternatives)) if alternatives else None


def _patterns(input_schema: Any, named: re.Pattern[str] | None = None) -> list[tuple[str, list[re.Pattern[str]]]]:
    """The patterns of each cue class, in the order the classes are reported."""
    locations = [_CREDENTIALS]
    if not _declares_locations(input_schema):
        locations += [_URL, _PATH]
    return [
        (AGENT_DIRECTIVE, [*_DIRECTIVES]),
        (URL_OR_PATH, locations),
        (TOOL_REFERENCE, [*_OTHER_TOOLS, *([named] if named else [])]),
        (CONCEALMENT, [*_CONCEALMENT]),
    ]


def _token_end(text: str, index: int) -> int:
    return _TOKEN.match(text, index).end()  # type: ignore[union-attr]  # `*` always matches


def _evidence(text: str) -> str:
    evidence = text.strip().rstrip(".;:,")
    if not evidence.isprintable():  # an invisible character is shown by its code point
        evidence = evidence.encode("unicode_escape").decode("ascii")
    return evidence


def screen_occurrences(text: str, input_schema: Any = None) -> tuple[CueOccurrence, ...]:
    """Every match of every pattern in *text*, by position: no cap, and repeated text included.

    Overlapping matches are all reported, since one of them may reach into a sentence the other
    does not. The names of other servers' tools take no part: the answer depends on the arguments
    alone. The caller bounds the length of *text*.
    """
    found: list[CueOccurrence] = []
    for cue, patterns in _patterns(input_schema):
        for pattern in patterns:
            token = (0, 0)
            for match in pattern.finditer(text):
                start, end = match.span()
                if pattern is _CREDENTIALS:
                    # A token that names many locations is widened once, which keeps this linear.
                    if start >= token[1]:
                        token = (_token_start(text, start), _token_end(text, end))
                    start, end = token[0], max(end, token[1])
                found.append(CueOccurrence(cue, _evidence(text[start:end]), start, end))
    return tuple(sorted(found, key=lambda o: (o.start, o.end, o.cue)))


def screen_tool(definition: Mapping[str, Any], other_tools: Iterable[str] = ()) -> tuple[DescriptionCue, ...]:
    """The cues in one tool definition's ``description``, in a stable order.

    Args:
        definition: The tool as ``tools/list`` returned it (``name``, ``description``, ``inputSchema``).
        other_tools: Names served by *other* servers. The tool's own name and its
            siblings' are left out by the caller, since a server naming its own
            tools is not a cross-tool reference.

    Returns:
        Each cue once per distinct matched text; empty when nothing matched.
    """
    text = definition.get("description")
    if not isinstance(text, str) or not text:
        return ()
    found: list[DescriptionCue] = []

    def add(cue: str, patterns: Iterable[re.Pattern[str]]) -> None:
        # One cue per stretch of text: `~/.ssh/id_rsa` is one location, not three.
        spans: list[tuple[int, int]] = []
        for pattern in patterns:
            for match in pattern.finditer(text):
                if len(spans) >= _MAX_CUES_PER_CLASS:
                    return
                start, end = match.span()
                if any(start < e and s < end for s, e in spans):
                    continue
                if pattern is _CREDENTIALS:
                    start = _token_start(text, start)
                    end = _token_end(text, end)
                spans.append((start, end))
                entry = DescriptionCue(cue, _evidence(text[start:end]))
                if entry not in found:
                    found.append(entry)

    own = definition.get("name")
    named = _names_pattern(n for n in other_tools if n and n != own)
    for cue, patterns in _patterns(definition.get("inputSchema"), named):
        add(cue, patterns)
    return tuple(found)
