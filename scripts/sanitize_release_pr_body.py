#!/usr/bin/env python3
"""Stop a release PR from closing issues its commits only refer to.

release-please renders every issue footer of a commit as `, closes [#N](...)`
in the release PR body, `Refs #N` included, and GitHub closes those issues when
the release PR merges (#1822). This rewrites each such reference to
`, refs [#N](...)` unless the bullet's own commit message closes the issue.

Reads the pull request as JSON (`{"body": ...}`) on stdin. Writes the
`{"body": ...}` update payload on stdout, or nothing when the body is already
right. Runs in a clone with full history: the commit messages come from git.
A commit that cannot be read closes nothing. That is safe, because a commit
that does close an issue closed it when it reached main.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

_ISSUE_LINK = r"\[[^\]\s]*#\d+\]\([^)\s]+/issues/\d+\)"
_CLOSES = re.compile(
    r"(?P<commit>\(\[[0-9a-f]+\]\([^)\s]+/commit/(?P<sha>[0-9a-f]{7,40})\)\))"
    rf", closes (?P<links>{_ISSUE_LINK}(?: {_ISSUE_LINK})*)"
)
_LINK = re.compile(r"\[[^\]\s]*#\d+\]\(https?://[^/\s]+/(?P<repo>[^/\s]+/[^/\s]+)/issues/(?P<issue>\d+)\)")

# The closing forms GitHub documents: a keyword directly before each reference.
_CLOSING_REFERENCE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    r"(?:https?://[^/\s]+/(?P<url_repo>[\w.-]+/[\w.-]+)/issues/|(?P<repo>[\w.-]+/[\w.-]+)?#)(?P<issue>\d+)\b",
    re.IGNORECASE,
)


def closed_issues(message: str, repo: str) -> set[tuple[str, int]]:
    """The `(owner/name, number)` of every issue a commit message closes."""
    return {
        ((match["url_repo"] or match["repo"] or repo).lower(), int(match["issue"]))
        for match in _CLOSING_REFERENCE.finditer(message)
    }


def commit_message(sha: str) -> str:
    """The full message of a commit, or an empty one when git does not have it."""
    result = subprocess.run(
        ["git", "log", "-1", "--format=%B", sha, "--"], capture_output=True, text=True, encoding="utf-8", check=False
    )
    if result.returncode != 0:
        print(f"commit {sha} cannot be read; its issues are listed as refs", file=sys.stderr)
        return ""
    return result.stdout


def sanitize(body: str, repo: str) -> str:
    """The body with `closes` left only on issues the bullet's commit closes."""

    def rewrite(match: re.Match[str]) -> str:
        closed = closed_issues(commit_message(match["sha"]), repo)
        closing, referring = [], []
        for link in _LINK.finditer(match["links"]):
            genuine = (link["repo"].lower(), int(link["issue"])) in closed
            (closing if genuine else referring).append(link[0])
        parts = [match["commit"]]
        if closing:
            parts.append("closes " + " ".join(closing))
        if referring:
            parts.append("refs " + " ".join(referring))
        return ", ".join(parts)

    return _CLOSES.sub(rewrite, body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="owner/name that a bare #N refers to")
    args = parser.parse_args()

    try:
        body = json.load(sys.stdin)["body"]
    except (ValueError, KeyError, TypeError) as exc:
        print(f"no pull request body on stdin: {exc!r}", file=sys.stderr)
        return 1
    if not isinstance(body, str) or not body:
        print("the pull request body is empty", file=sys.stderr)
        return 1

    sanitized = sanitize(body, args.repo)
    if sanitized != body:
        json.dump({"body": sanitized}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
