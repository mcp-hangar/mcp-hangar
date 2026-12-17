"""L7 egress policy: deterministic tool-call and argument enforcement.

This is the core-side half of ``MCPEgressPolicy`` (operator epic #53, ADR-013).
The operator enforces L3/L4 (which upstream hosts a server may reach); this
module enforces the L7 semantics *on the connections Hangar already proxies*:

- **Tool-call matching** -- glob on the MCP tool name, resolving to allow / deny
  / require-approval, with a policy-level default action for names no rule
  matches.
- **Argument scanning** -- deterministic secret-pattern detection and a payload
  size limit on tool-call arguments, and on a SEP-2322 retry's
  ``inputResponses`` with them (#2342).

It is intentionally **pure and deterministic**: no I/O, no ML, no heuristics
that need tuning. Full DLP and ML-based classification are explicit non-goals
(see ADR-013 and the repo positioning). Secret detection reuses the same
value-regexes as the output redactor, so what the redactor masks on the way out
is what this refuses on the way in.

Wiring this evaluator into the tool-invocation path (fed by the operator's
compiled policy document over the existing config-pull channel) is a follow-up;
this module is the engine and its contract.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from fnmatch import fnmatchcase
from typing import Any

from ...context import PARAM_VALIDATION_KEY, PARAM_VALIDATION_PARTIAL, PARAM_VALIDATION_RAN, predates_param_validation
from ...redactor import OutputRedactor

logger = logging.getLogger(__name__)


class ToolAction(StrEnum):
    """Outcome of evaluating a tool call against a policy."""

    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class PolicyMode(StrEnum):
    """How a policy's verdict is applied (ADR-013).

    - ``ENFORCE`` blocks: a DENY/REQUIRE_APPROVAL verdict stops the call.
    - ``AUDIT`` observes: the same verdict is recorded but the call proceeds.

    ``ENFORCE`` is the safe default. A programmatically-built policy with no
    mode, or a mode-less/unrecognized wire payload from an older operator,
    resolves to ``ENFORCE`` -- it keeps blocking (fail-closed).
    """

    AUDIT = "Audit"
    ENFORCE = "Enforce"


# --- Secret-pattern groups -------------------------------------------------
#
# The policy names *groups* (e.g. "aws-keys"); each maps to one or more compiled
# value-regexes. We source the regexes from the output redactor by name so the
# two stay in lockstep, and add PEM private-key blocks, which the redactor does
# not carry.

_BUILTIN: dict[str, re.Pattern] = {p.name: p.pattern for p in OutputRedactor.BUILTIN_PATTERNS}

_PEM_PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----")


def _group(*names: str) -> tuple[re.Pattern, ...]:
    return tuple(_BUILTIN[n] for n in names)


SECRET_PATTERN_GROUPS: dict[str, tuple[re.Pattern, ...]] = {
    "aws-keys": _group("aws_access_key"),
    "jwt": _group("jwt_token"),
    "pem-blocks": (_PEM_PRIVATE_KEY,),
    "github-tokens": _group(
        "github_pat",
        "github_oauth",
        "github_user_token",
        "github_server_token",
        "github_refresh_token",
        "github_fine_grained_pat",
    ),
    "stripe-keys": _group(
        "stripe_live_key",
        "stripe_test_key",
        "stripe_restricted_key",
        "stripe_restricted_test_key",
    ),
    "slack-tokens": _group("slack_token"),
    "google-api-keys": _group("google_api_key"),
    "bearer-tokens": _group("bearer_token"),
    "npm-tokens": _group("npm_token"),
    "pypi-tokens": _group("pypi_token"),
}

KNOWN_SECRET_PATTERN_GROUPS: frozenset[str] = frozenset(SECRET_PATTERN_GROUPS)


@dataclass(frozen=True)
class ToolRules:
    """Glob rules over MCP tool names. Precedence: deny > require_approval > allow."""

    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    require_approval: tuple[str, ...] = ()


#: The SEP-2243 prefix every parameter header carries. Matched
#: case-insensitively: HTTP header names are not case-sensitive, and the
#: operator writes them in the CRD in whatever case reads best.
MCP_PARAM_PREFIX = "mcp-param-"

#: The verdict reason recorded when a policy carries header selectors and none
#: of them could be consulted, because this request's ``Mcp-Param-*`` headers
#: were never validated against its body (ADR-025).
HEADER_RULES_NOT_CONSULTED = (
    "header rules not consulted: this request's Mcp-Param-* headers could not be validated against its body"
)


@dataclass(frozen=True)
class HeaderMatch:
    """Globs over one ``Mcp-Param-<Token>`` header's value."""

    name: str
    values: tuple[str, ...] = ()

    def matches(self, headers: Mapping[str, str]) -> bool:
        value = headers.get(self.name.lower())
        return value is not None and any(fnmatchcase(value, g) for g in self.values)


@dataclass(frozen=True)
class HeaderRules:
    """``Mcp-Param-*`` selectors, same precedence as the tool-name globs.

    Region, tenant and priority -- the SEP's own examples -- are the dimensions
    L7 egress wants, and they are on the wire without parsing the body. Reading
    them here is what keeps this a header matcher rather than DPI.
    """

    allow: tuple[HeaderMatch, ...] = ()
    deny: tuple[HeaderMatch, ...] = ()
    require_approval: tuple[HeaderMatch, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.allow or self.deny or self.require_approval)


@dataclass(frozen=True)
class ArgumentRules:
    """Deterministic constraints on tool-call arguments."""

    secret_patterns: tuple[str, ...] = ()
    max_payload_bytes: int | None = None


def _header_matches(headers_d: dict[str, Any], key: str) -> tuple[HeaderMatch, ...]:
    """Parse one ``headers.<key>`` list from the wire form. Raises ValueError."""
    raw = headers_d.get(key) or []
    if not isinstance(raw, list):
        raise ValueError(f"headers.{key} must be a list of objects")
    out: list[HeaderMatch] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError(f"headers.{key} entries must be objects")
        name = entry.get("name")
        values = entry.get("values") or []
        if not isinstance(name, str) or not name:
            raise ValueError(f"headers.{key}: 'name' must be a non-empty string")
        # Only Mcp-Param-* is selectable. Any other header is one the policy
        # author does not own -- Authorization above all -- and a selector on it
        # would turn an egress policy into a way to read credentials out of a
        # request by writing globs until one matches.
        if not name.lower().startswith(MCP_PARAM_PREFIX):
            raise ValueError(f"headers.{key}: {name!r} is not an Mcp-Param-* header")
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError(f"headers.{key}: 'values' must be a list of strings")
        if not values:
            raise ValueError(f"headers.{key}: {name!r} has no values to match")
        out.append(HeaderMatch(name=name, values=tuple(values)))
    return tuple(out)


@dataclass(frozen=True)
class L7Policy:
    """The L7 slice of an MCPEgressPolicy, resolved for one target.

    default_action is the policy's spec.defaultAction: the outcome for a tool
    name that no rule in ``tools`` matches.
    """

    tools: ToolRules = field(default_factory=ToolRules)
    headers: HeaderRules = field(default_factory=HeaderRules)
    arguments: ArgumentRules = field(default_factory=ArgumentRules)
    default_action: ToolAction = ToolAction.DENY
    mode: PolicyMode = PolicyMode.ENFORCE

    #: This policy's identity, for the verdicts it produces (#1129). A content
    #: hash over the compiled wire form: ``sha256:`` plus the first 16 hex
    #: digits.
    #:
    #: Derived rather than assigned because the two sources have nothing in
    #: common to assign from. An operator-compiled policy has a Kubernetes
    #: ``resourceVersion`` upstream; a policy from ``config.yaml`` or the REST
    #: channel has no identity at all, and a verdict that names its policy on
    #: one path and not the other is not a record an auditor can use. A hash of
    #: what the policy actually says works for every source and is stable across
    #: restarts and replicas, which a resourceVersion is not.
    #:
    #: It covers ``mode`` as well as the rules, so flipping Audit to Enforce
    #: yields a different id. That is deliberate: the mode is part of what the
    #: policy says, and two verdicts taken either side of that flip should not
    #: claim to come from the same policy.
    #:
    #: Excluded from equality and ``repr``: it is a function of the other
    #: fields, so comparing it would be comparing them twice, and it must not
    #: disturb the ``from_dict(p.to_wire()) == p`` round-trip.
    policy_id: str = field(init=False, compare=False, repr=False, default="")

    def __post_init__(self) -> None:
        # Computed once, here, rather than per call: `evaluate` runs on every
        # tool invocation and this walks the whole rule set.
        wire = json.dumps(self.to_wire(), sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(wire.encode("utf-8")).hexdigest()[:16]
        object.__setattr__(self, "policy_id", f"sha256:{digest}")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> L7Policy:
        """Parse the wire form the operator compiles from an MCPEgressPolicy.

        Wire shape (camelCase, matching the CRD)::

            {
              "tools": {"allow": [...], "deny": [...], "requireApproval": [...]},
              "arguments": {"secretPatterns": [...], "maxPayloadBytes": 262144},
              "defaultAction": "Deny",
              "mode": "Audit"
            }

        Missing sections default to empty; ``defaultAction`` defaults to Deny.
        ``mode`` accepts ``"Audit"``/``"Enforce"`` (case-sensitive, as sent);
        when absent or unrecognized it defaults to ``Enforce`` -- a mode-less
        payload from an older operator keeps blocking (fail-closed).
        Raises ValueError on a malformed payload.
        """
        if not isinstance(data, dict):
            raise ValueError("L7 policy must be a JSON object")

        default_raw = str(data.get("defaultAction", "Deny")).lower()
        if default_raw not in ("allow", "deny"):
            raise ValueError(f"invalid defaultAction {data.get('defaultAction')!r} (want Allow|Deny)")

        tools_d = data.get("tools") or {}
        headers_d = data.get("headers") or {}
        args_d = data.get("arguments") or {}
        if not isinstance(tools_d, dict) or not isinstance(args_d, dict) or not isinstance(headers_d, dict):
            raise ValueError("L7 policy 'tools', 'headers' and 'arguments' must be objects")

        def _globs(key: str) -> tuple[str, ...]:
            raw = tools_d.get(key) or []
            if not isinstance(raw, list) or not all(isinstance(g, str) for g in raw):
                raise ValueError(f"tools.{key} must be a list of strings")
            return tuple(raw)

        secret_patterns = args_d.get("secretPatterns") or []
        if not isinstance(secret_patterns, list) or not all(isinstance(p, str) for p in secret_patterns):
            raise ValueError("arguments.secretPatterns must be a list of strings")

        # A group name this build does not know detects nothing. Rejecting the
        # policy at parse time is the only point where that is visible: at scan
        # time the unknown group is just absent, so the policy reports enforcing
        # while a detector the author asked for is silently off.
        #
        # The CRD does not catch this. spec...secretPatterns is declared as
        # `items: {type: string}` with maxItems, and carries no enum, so
        # `github-token` (singular) is accepted by the API server and lands here
        # intact. Validating here also covers the REST channel, which the CRD
        # never sees at all.
        unknown = sorted(set(secret_patterns) - KNOWN_SECRET_PATTERN_GROUPS)
        if unknown:
            known = ", ".join(sorted(KNOWN_SECRET_PATTERN_GROUPS))
            raise ValueError(f"unknown arguments.secretPatterns group(s): {', '.join(unknown)} (known groups: {known})")

        max_bytes = args_d.get("maxPayloadBytes")
        if max_bytes is not None and (not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 0):
            raise ValueError("arguments.maxPayloadBytes must be a non-negative integer")

        # Mode is parsed exactly as sent ("Audit"/"Enforce"); anything absent or
        # unrecognized fails closed to Enforce (keeps blocking).
        mode = PolicyMode.AUDIT if data.get("mode") == "Audit" else PolicyMode.ENFORCE

        return cls(
            tools=ToolRules(allow=_globs("allow"), deny=_globs("deny"), require_approval=_globs("requireApproval")),
            headers=HeaderRules(
                allow=_header_matches(headers_d, "allow"),
                deny=_header_matches(headers_d, "deny"),
                require_approval=_header_matches(headers_d, "requireApproval"),
            ),
            arguments=ArgumentRules(secret_patterns=tuple(secret_patterns), max_payload_bytes=max_bytes),
            default_action=ToolAction(default_raw),
            mode=mode,
        )

    def to_wire(self) -> dict[str, Any]:
        """Serialize back to the wire form ``from_dict`` parses.

        This is what the fleet snapshot persists (#991): the policy has to
        survive a restart and reach peer replicas, and the wire shape is the
        one representation every producer and consumer already agrees on.
        Round-trip invariant: ``L7Policy.from_dict(p.to_wire()) == p``.
        """
        return {
            "tools": {
                "allow": list(self.tools.allow),
                "deny": list(self.tools.deny),
                "requireApproval": list(self.tools.require_approval),
            },
            "headers": {
                key: [{"name": m.name, "values": list(m.values)} for m in matches]
                for key, matches in (
                    ("allow", self.headers.allow),
                    ("deny", self.headers.deny),
                    ("requireApproval", self.headers.require_approval),
                )
            },
            "arguments": {
                "secretPatterns": list(self.arguments.secret_patterns),
                "maxPayloadBytes": self.arguments.max_payload_bytes,
            },
            "defaultAction": self.default_action.value.capitalize(),
            "mode": "Audit" if self.mode is PolicyMode.AUDIT else "Enforce",
        }


@dataclass(frozen=True)
class Decision:
    """The evaluated outcome, with human-readable reasons (audit-friendly).

    ``policy_id`` names the policy that produced it (#1129), so two records
    taken from different days can be told apart when the policy changed in
    between -- without joining by timestamp against the ``EgressPolicySet``
    stream, which is a reconstruction rather than a record.
    """

    action: ToolAction
    reasons: tuple[str, ...] = ()
    policy_id: str | None = None
    #: Which part of the policy decided: ``header``, ``tool`` or ``arguments``.
    #: An argument violation overrides whatever the ladders said, because deny
    #: always wins, so this names the rule the verdict actually rests on rather
    #: than the first one consulted (#1128).
    rule_kind: str = "tool"
    #: The arguments could not be inspected, so this is a fail-closed deny and
    #: not the policy's own answer (#1295). Observational only.
    inspection_failed: bool = False


def evaluate_tool(tool_name: str, rules: ToolRules, default_action: ToolAction) -> tuple[ToolAction, str]:
    """Resolve a tool name to an action by glob precedence: deny, then
    require-approval, then allow; if nothing matches, the policy default.
    """
    if any(fnmatchcase(tool_name, g) for g in rules.deny):
        return ToolAction.DENY, f"tool {tool_name!r} matched a deny rule"
    if any(fnmatchcase(tool_name, g) for g in rules.require_approval):
        return ToolAction.REQUIRE_APPROVAL, f"tool {tool_name!r} matched a require-approval rule"
    if any(fnmatchcase(tool_name, g) for g in rules.allow):
        return ToolAction.ALLOW, f"tool {tool_name!r} matched an allow rule"
    return default_action, f"tool {tool_name!r} matched no rule; applying default action"


def evaluate_headers(
    headers: Mapping[str, str] | None,
    rules: HeaderRules,
) -> tuple[ToolAction, str] | None:
    """Resolve ``Mcp-Param-*`` selectors, or ``None`` when none applies.

    Precedence is the tool-name ladder: deny, then require-approval, then
    allow. ``None`` means no rule matched -- it is not an allow, so the caller
    falls through to the tool verdict and, failing that, the policy default.

    A request whose ``Mcp-Param-*`` headers nobody checked against the body
    never satisfies a selector. Nothing then stops a caller routing on one value
    and executing another; SEP-2243 says an intermediary enforcing policy on
    mirrored headers must not treat them as trusted unless it knows they were
    checked. Refusing to *match* is the honest shape of that here: the request
    is left to the tool rules and the default action, rather than being handed
    an allow it did not earn or a deny some other caller's header wrote
    (ADR-025).

    Two facts disqualify a request, and they are not the same fact:

    * :data:`PARAM_VALIDATION_KEY` does not say validation ran: it says it was
      skipped, or it is absent. The SDK's pre-dispatch ladder is fail-open by
      design -- a ``tools/list`` that raises means no schema, no check, and
      dispatch continues anyway -- so this is reachable on a perfectly modern
      request. An absent key is not read as a pass (#1599).
    * the ``MCP-Protocol-Version`` predates mandatory header-body validation, so
      the ladder was never entered at all.
    """
    if not rules:
        return None
    # Fail-closed on the key (#1599): only a stated check admits the headers, and
    # a ``partial`` mapping carries only the headers that were checked.
    if headers is None or headers.get(PARAM_VALIDATION_KEY) not in (PARAM_VALIDATION_RAN, PARAM_VALIDATION_PARTIAL):
        return None
    if predates_param_validation(headers):
        return None

    for matches, action, label in (
        (rules.deny, ToolAction.DENY, "deny"),
        (rules.require_approval, ToolAction.REQUIRE_APPROVAL, "require-approval"),
        (rules.allow, ToolAction.ALLOW, "allow"),
    ):
        hit = next((m for m in matches if m.matches(headers)), None)
        if hit is not None:
            return action, f"header {hit.name!r} matched an {label} rule"
    return None


def _serialize_arguments(arguments: Any) -> str | None:
    """Canonicalize tool-call arguments to a string for size and secret scanning.

    A string is used as-is; anything else is JSON-serialized deterministically
    (sorted keys), with non-JSON values coerced via ``str``. Returns None if the
    payload cannot be serialized at all, so the caller can fail closed rather
    than crash.

    Caught by class rather than by name, which the earlier
    ``except (TypeError, ValueError)`` did not do. Two things it missed, both
    reachable from a tool call:

    * ``RecursionError`` from nesting the encoder cannot walk. About 992 levels
      does it -- roughly 7 KB of JSON, so ``maxPayloadBytes`` is no defence:
      the size check runs on the string this function returns, i.e. behind the
      thing that breaks.
    * anything ``default=str`` raises. That calls an arbitrary ``__str__``,
      which is somebody else's code.

    A serialization failure is not silent: the reason goes to the log, while the
    caller's verdict stays the deliberately unspecific "could not be serialized"
    -- what an operator needs in an audit record is that the call was refused
    uninspected, and the encoder's own message belongs in the log beside it.
    """
    if isinstance(arguments, str):
        return arguments
    try:
        return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    except Exception as exc:  # noqa: BLE001 -- a policy decision must not depend on the encoder
        logger.warning(
            "argument_serialization_failed error=%s: %s -- the call is refused uninspected",
            type(exc).__name__,
            exc,
        )
        return None


#: The violation `scan_arguments` reports for arguments it could not serialize.
_UNSERIALIZABLE = "arguments could not be serialized for policy inspection"
#: The same, for a SEP-2322 retry's answers (#2342).
_UNSERIALIZABLE_ANSWERS = "inputResponses could not be serialized for policy inspection"


def scan_arguments(arguments: Any, rules: ArgumentRules, input_responses: Any = None) -> list[str]:
    """Return a list of violation reasons for a tool call's arguments, and a retry's answers.

    Empty list means the arguments are clean. Arguments that cannot be
    serialized for inspection fail closed (a violation).

    A SEP-2322 retry's ``inputResponses`` are scanned with the same secret
    patterns, each violation naming the part it was found in, and count against
    the same ``max_payload_bytes`` as the arguments: one budget for what the
    upstream receives (#2342). ``None`` means the call carries no answers.

    Unknown secret-pattern group names are skipped here, but that is a residual
    safety net rather than the contract: ``L7Policy.from_dict`` rejects a policy
    naming a group this build does not know, so an unknown group should be
    unreachable at scan time. It used to be reachable, and the old docstring
    deferred to "CRD validation" that does not exist -- the CRD declares
    secretPatterns as a plain string array with no enum.
    """
    # Nothing to check -- avoid serializing (and any cost/crash) when unconstrained.
    if not rules.secret_patterns and rules.max_payload_bytes is None:
        return []

    parts = [("arguments", arguments, _UNSERIALIZABLE)]
    if input_responses is not None:
        parts.append(("inputResponses", input_responses, _UNSERIALIZABLE_ANSWERS))
    serialized: list[tuple[str, str]] = []
    for label, value, unserializable in parts:
        payload = _serialize_arguments(value)
        if payload is None:
            return [unserializable]
        serialized.append((label, payload))

    violations: list[str] = []

    if rules.max_payload_bytes is not None:
        size = sum(len(payload.encode("utf-8")) for _, payload in serialized)
        if size > rules.max_payload_bytes:
            what = "argument payload" if input_responses is None else "argument payload with inputResponses"
            violations.append(f"{what} {size} bytes exceeds limit of {rules.max_payload_bytes}")

    for group in rules.secret_patterns:
        patterns = SECRET_PATTERN_GROUPS.get(group)
        if not patterns:
            continue
        for label, payload in serialized:
            if any(p.search(payload) for p in patterns):
                violations.append(f"{label} contain a secret matching {group!r}")

    return violations


def _argument_violations(arguments: Any, rules: ArgumentRules, input_responses: Any) -> tuple[list[str], bool]:
    """``scan_arguments``, total: its violations, and whether inspection itself failed."""
    try:
        violations = scan_arguments(arguments, rules, input_responses)
    except Exception as exc:  # noqa: BLE001 -- see below
        # A tool call that cannot be inspected must end in a verdict the caller
        # can act on, because an exception here is not fail-closed: it aborts
        # the call before dispatch in EVERY mode, which silently turns Audit
        # into a hard block (ADR-013 promises Audit observes and lets the call
        # through), and in Enforce produces no `EgressPolicyDeniedError`, no
        # `EgressPolicyViolationObserved` and no audit entry -- the call dies
        # unattributed. Denying here keeps Enforce blocking with a reason, and
        # lets Audit record and proceed.
        logger.exception("argument_inspection_failed error=%s", type(exc).__name__)
        return ["arguments could not be inspected for policy violations"], True
    return violations, bool({_UNSERIALIZABLE, _UNSERIALIZABLE_ANSWERS} & set(violations))


def evaluate_answers(input_responses: Any, policy: L7Policy) -> Decision:
    """Evaluate a SEP-2663 ``tasks/update``'s answers against the policy's argument rules (#2388).

    The secret patterns and ``max_payload_bytes`` read them as they read a
    ``tools/call`` retry's ``inputResponses`` (#2342). An update carries no
    arguments, so the budget holds the answers and an empty arguments object,
    as for a retry of a call that had none.

    Only the argument rules decide. The tool-name ladder and the header
    selectors judged the call that created the task; an update is new input
    for that call, and whether its tool may still be used is the task's tool
    access (#1473). A clean update is ``ALLOW``.
    """
    violations, inspection_failed = _argument_violations({}, policy.arguments, input_responses)
    return Decision(
        action=ToolAction.DENY if violations else ToolAction.ALLOW,
        reasons=tuple(violations),
        policy_id=policy.policy_id,
        rule_kind="arguments",
        inspection_failed=inspection_failed,
    )


def evaluate(
    tool_name: str,
    arguments: Any,
    policy: L7Policy,
    headers: Mapping[str, str] | None = None,
    *,
    input_responses: Any = None,
) -> Decision:
    """Evaluate a full tool call against a policy.

    ``input_responses`` are a SEP-2322 retry's answers, which the argument rules
    read too (#2342); ``None`` on a call that carries none. Header selectors do
    not read them: SEP-2243 mirrors only ``inputSchema`` properties into
    ``Mcp-Param-*`` headers, an answer has no such schema, and the retry's
    arguments, which the headers mirror, are bound by its sealed state.

    A secret or oversized payload in the arguments DENIES the call even when the
    tool itself would be allowed or gated for approval -- deny always wins.

    ``headers`` carries this request's ``Mcp-Param-*`` values, its
    ``MCP-Protocol-Version`` and whether those values were validated against the
    body, lower-cased. An ``Mcp-Param-*`` selector that matches decides the call
    the way a tool-name rule does, and takes precedence over the tool ladder: it
    is the more specific statement, and it is the one an operator writes to say
    "this region, never". A request that matches no selector -- including every
    request whose headers nobody checked against its body -- is resolved by the
    tool rules alone.

    When selectors exist but could not be consulted, the reason says so. "No
    rule matched" and "the rules were not consulted because nothing validated
    the headers" are different verdicts, and an operator reading an audit record
    of a policy that silently stopped selecting has nothing else to go on
    (ADR-025).
    """
    header_verdict = evaluate_headers(headers, policy.headers)
    rule_kind = "header"
    if header_verdict is not None:
        action, reason = header_verdict
        reasons = [reason]
    else:
        rule_kind = "tool"
        action, reason = evaluate_tool(tool_name, policy.tools, policy.default_action)
        reasons = [reason]
    # Any header dropped as unchecked is a rule not consulted, even beside a checked one (#1599).
    if policy.headers and headers is not None and headers.get(PARAM_VALIDATION_KEY) != PARAM_VALIDATION_RAN:
        reasons.append(HEADER_RULES_NOT_CONSULTED)

    inspection_failed = False
    if action is not ToolAction.DENY:
        violations, inspection_failed = _argument_violations(arguments, policy.arguments, input_responses)
        if violations:
            action = ToolAction.DENY
            reasons.extend(violations)
            rule_kind = "arguments"

    return Decision(
        action=action,
        reasons=tuple(reasons),
        policy_id=policy.policy_id,
        rule_kind=rule_kind,
        inspection_failed=inspection_failed,
    )
