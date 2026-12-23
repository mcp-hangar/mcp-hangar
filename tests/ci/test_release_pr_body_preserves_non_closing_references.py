"""Merging a release PR closes only the issues its commits close.

release-please renders every issue footer of a commit, `Refs #N` included, as
`, closes [#N](...)` in the release PR body, and GitHub acts on that when the PR
merges. #1811 closed #1705 and #1572 closed the epic #1264 that way (#1822).

`scripts/sanitize_release_pr_body.py` rewrites the references the commit does
not close, and `scripts/assemble_release_changelog.sh` applies it to the open
release PR. The second half of this file runs the real assembler against a
throwaway repository and a stub `gh`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SANITIZER = _ROOT / "scripts" / "sanitize_release_pr_body.py"
_BRANCH = "release-please--branches--main--components--mcp-hangar"
_URL = "https://github.com/mcp-hangar/mcp-hangar"
_UNKNOWN_SHA = "f" * 40

_HEADER = ":robot: I have created a release *beep* *boop*\n---\n\n\n"
_FOOTER = (
    "\n\n---\nThis PR was generated with [Release Please](https://github.com/googleapis/release-please). "
    "See [documentation](https://github.com/googleapis/release-please#release-please)."
)


def _link(issue: int) -> str:
    return f"[#{issue}]({_URL}/issues/{issue})"


def _bullet(sha: str, tail: str, subject: str = "name the running release") -> str:
    return f"* **core:** {subject} ([#1810]({_URL}/issues/1810)) ([{sha[:7]}]({_URL}/commit/{sha})){tail}"


def _body(*bullets: str) -> str:
    title = f"## [2.27.3]({_URL}/compare/v2.27.2...v2.27.3) (2026-10-13)\n\n\n### Fixed\n\n"
    return _HEADER + title + "\n".join(bullets) + _FOOTER


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.invalid")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    return work


def _sanitize(repo: Path, body: str) -> str:
    """The body the release PR ends up with. No output means "leave it alone"."""
    result = subprocess.run(
        [sys.executable, str(_SANITIZER), "--repo", "mcp-hangar/mcp-hangar"],
        cwd=repo,
        input=json.dumps({"number": 1811, "body": body}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    if not result.stdout:
        return body
    payload = json.loads(result.stdout)
    assert set(payload) == {"body"}, "the payload may change nothing but the body"
    assert isinstance(payload["body"], str)
    return payload["body"]


@pytest.mark.parametrize(
    ("message", "issue"),
    [
        # 66221a9e (#1810): a partial fix, closed by release PR #1811.
        ("fix(core): name the running release (#1810)\n\nThe cost fields #1705 names are left.\n\nRefs #1705", 1705),
        # 09839155 (#1575): child work of an epic, closed by release PR #1572.
        ("feat(core): trace health checks (#1575)\n\nRefs #1264", 1264),
    ],
    ids=["partial-fix-1705", "parent-epic-1264"],
)
def test_a_refs_footer_does_not_close_its_issue(repo: Path, message: str, issue: int) -> None:
    sha = _commit(repo, message)

    result = _sanitize(repo, _body(_bullet(sha, f", closes {_link(issue)}")))

    assert result == _body(_bullet(sha, f", refs {_link(issue)}"))


def test_a_child_is_closed_and_its_parent_epic_is_not(repo: Path) -> None:
    sha = _commit(repo, "feat(core): trace health checks\n\nCloses #1296\nRefs #1264")

    # Whatever order release-please lists them in.
    for tail in (f"{_link(1296)} {_link(1264)}", f"{_link(1264)} {_link(1296)}"):
        result = _sanitize(repo, _body(_bullet(sha, f", closes {tail}")))
        assert result == _body(_bullet(sha, f", closes {_link(1296)}, refs {_link(1264)}"))


@pytest.mark.parametrize(
    "footer",
    ["Closes #7", "closes: #7", "FIXES #7", "Resolved mcp-hangar/mcp-hangar#7", f"Fix {_URL}/issues/7"],
)
def test_every_closing_form_github_accepts_is_kept(repo: Path, footer: str) -> None:
    body = _body(_bullet(_commit(repo, f"fix(core): x\n\n{footer}"), f", closes {_link(7)}"))

    assert _sanitize(repo, body) == body


@pytest.mark.parametrize("footer", ["Closes #70", "Closes other/project#7", "Closes #8, #7", "Part of #7"])
def test_a_near_miss_is_not_a_closing_reference(repo: Path, footer: str) -> None:
    sha = _commit(repo, f"fix(core): x\n\n{footer}")

    result = _sanitize(repo, _body(_bullet(sha, f", closes {_link(7)}")))

    assert result == _body(_bullet(sha, f", refs {_link(7)}"))


def test_an_unknown_commit_closes_nothing(repo: Path) -> None:
    _commit(repo, "fix(core): x\n\nCloses #7")

    result = _sanitize(repo, _body(_bullet(_UNKNOWN_SHA, f", closes {_link(7)}")))

    assert result == _body(_bullet(_UNKNOWN_SHA, f", refs {_link(7)}"))


def test_each_bullet_is_judged_by_its_own_commit(repo: Path) -> None:
    closing = _commit(repo, "fix(core): x\n\nCloses #7")
    partial = _commit(repo, "fix(core): y\n\nRefs #7")

    result = _sanitize(repo, _body(*(_bullet(sha, f", closes {_link(7)}") for sha in (closing, partial))))

    assert result == _body(_bullet(closing, f", closes {_link(7)}"), _bullet(partial, f", refs {_link(7)}"))


def test_everything_else_survives_and_a_second_run_changes_nothing(repo: Path) -> None:
    """release-please parses the merged body to cut the release, so its header,
    delimiters, version heading and footer must come through byte for byte."""
    sha = _commit(repo, "fix(core): x\n\nCloses #7\nRefs #8")
    other = _bullet(sha, "", subject='it closes the stream, "quoted" \u2014 & <kept>')
    crlf = _body(other, _bullet(sha, f", closes {_link(7)} {_link(8)}")).replace("\n", "\r\n")

    once = _sanitize(repo, crlf)

    assert once == crlf.replace(f" {_link(8)}", f", refs {_link(8)}")
    assert _sanitize(repo, once) == once


@pytest.mark.parametrize("stdin", ["", "not json", "{}", '{"body": null}', '{"body": ""}'])
def test_unusable_input_fails_without_a_payload(repo: Path, stdin: str) -> None:
    result = subprocess.run(
        [sys.executable, str(_SANITIZER), "--repo", "mcp-hangar/mcp-hangar"],
        cwd=repo,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert result.stdout == ""


# --- the assembler, end to end against a stub `gh` ---------------------------

_STUB_GH = r"""#!/usr/bin/env bash
printf '%s|%s\n' "$GH_TOKEN" "$*" >> "$STUB/calls.log"
case "$*" in
  *"pr list"*"headRefName"*) printf '%s\n' "$STUB_BRANCH" ;;
  *"pr list"*"body"*) cat "$STUB/pr.json"; exit "${STUB_LIST_EXIT:-0}" ;;
  *"PATCH"*) cat "${@: -1}" > "$STUB/patched.json"; exit "${STUB_PATCH_EXIT:-0}" ;;
  *"check-runs"*) echo 5 ;;
esac
"""


@pytest.fixture
def release(repo: Path, tmp_path: Path) -> tuple[Path, Path, str]:
    """A clone whose release branch is up to date with main and has no fragments left."""
    (repo / "scripts").mkdir()
    for script in (_ROOT / "scripts").iterdir():
        if script.is_file():
            shutil.copy(script, repo / "scripts")
    (repo / ".release-please-manifest.json").write_text('{".": "2.27.3"}\n')
    for name in ("CHANGELOG.md", "UPGRADE.md"):
        shutil.copy(_ROOT / name, repo)
    for name in ("changelog.d", "upgrade.d"):
        (repo / name).mkdir()
        shutil.copy(_ROOT / name / "README.md", repo / name)
    _git(repo, "add", "-A")
    sha = _commit(repo, "fix(core): name the running release (#1810)\n\nRefs #1705")
    _git(repo, "branch", _BRANCH)
    _git(repo, "remote", "add", "origin", str(repo))

    stub = tmp_path / "stub"
    stub.mkdir()
    (stub / "gh").write_text(_STUB_GH)
    (stub / "gh").chmod(0o755)
    body = _body(_bullet(sha, f", closes {_link(1705)}"))
    (stub / "pr.json").write_text(json.dumps({"number": 1811, "body": body}))
    return repo, stub, sha


def _assemble(repo: Path, stub: Path, **extra: str) -> subprocess.CompletedProcess[str]:
    env = dict(
        os.environ,
        PATH=f"{stub}:{os.environ['PATH']}",
        STUB=str(stub),
        STUB_BRANCH=_BRANCH,
        RUNNER_TEMP=str(stub),
        GITHUB_REPOSITORY="mcp-hangar/mcp-hangar",
        GITHUB_SHA=_git(repo, "rev-parse", "main"),
        GH_TOKEN="job-token",
        PUSH_TOKEN="app-token",
        CHECK_GRACE_S="0",
    )
    env.update(extra)
    return subprocess.run(
        ["bash", "scripts/assemble_release_changelog.sh"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_release_pr_is_corrected_when_there_is_nothing_to_assemble(release: tuple[Path, Path, str]) -> None:
    repo, stub, sha = release

    result = _assemble(repo, stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Nothing to commit" in result.stdout
    patched = json.loads((stub / "patched.json").read_text())
    assert patched == {"body": _body(_bullet(sha, f", refs {_link(1705)}"))}
    calls = (stub / "calls.log").read_text().splitlines()
    assert any(re.match(r"app-token\|api .*PATCH repos/mcp-hangar/mcp-hangar/pulls/1811 ", c) for c in calls), calls


def test_the_release_pr_is_corrected_when_its_branch_is_behind_main(release: tuple[Path, Path, str]) -> None:
    repo, stub, _ = release
    _commit(repo, "docs: y")

    result = _assemble(repo, stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "it is behind main" in result.stdout
    assert (stub / "patched.json").exists()


def test_a_correct_body_is_not_written(release: tuple[Path, Path, str]) -> None:
    repo, stub, sha = release
    (stub / "pr.json").write_text(json.dumps({"number": 1811, "body": _body(_bullet(sha, ""))}))

    result = _assemble(repo, stub)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" not in result.stdout
    assert not (stub / "patched.json").exists()


@pytest.mark.parametrize("failure", ["list", "patch", "empty", "garbage", "crash"])
def test_a_failure_warns_and_does_not_stop_the_release(release: tuple[Path, Path, str], failure: str) -> None:
    repo, stub, _ = release
    extra = {}
    if failure == "list":
        extra["STUB_LIST_EXIT"] = "1"
    elif failure == "patch":
        extra["STUB_PATCH_EXIT"] = "1"
    elif failure == "empty":
        (stub / "pr.json").write_text("")
    elif failure == "garbage":
        (stub / "pr.json").write_text("<html>")
    else:
        # Half a payload, then a crash: it must not reach the PR.
        (repo / "scripts" / "sanitize_release_pr_body.py").write_text('print(\'{"body": "x\')\nraise SystemExit(1)\n')

    result = _assemble(repo, stub, **extra)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" in result.stdout
    assert "Nothing to commit" in result.stdout, "the assembly itself must still run"
    if failure != "patch":
        assert not (stub / "patched.json").exists()
