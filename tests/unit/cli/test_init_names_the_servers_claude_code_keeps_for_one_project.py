"""`init` names the servers `claude mcp add` keeps for one project (#2516).

That is the command's default scope, `projects.<path>.mcpServers` in
`~/.claude.json`. `init` did not read it: the server stayed outside Hangar
without a word, and the starter servers were added next to it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from mcp_hangar.server.cli.commands import init as init_module
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services.client_servers import read_local_scope
from mcp_hangar.server.cli.services.dependency_detector import DependencyStatus, RuntimeInfo

NPX_ONLY = DependencyStatus(
    npx=RuntimeInfo(name="npx", available=True, path="/usr/bin/npx"),
    uvx=RuntimeInfo(name="uvx", path=None, available=False),
    docker=RuntimeInfo(name="docker", path=None, available=False),
    podman=RuntimeInfo(name="podman", path=None, available=False),
)
LOCAL = {"mine": {"type": "stdio", "command": "my-server", "args": [], "env": {"TOKEN": "s3cret"}}}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home, here = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    here.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("MCP_CONFIG", raising=False)
    monkeypatch.chdir(here)
    monkeypatch.setattr(init_module, "detect_dependencies", lambda: NPX_ONLY)
    return here


def _claude(projects: object, **top_level: object) -> Path:
    path = Path.home() / ".claude.json"
    path.write_text(json.dumps({"projects": projects, **top_level}))
    return path


def _init(tmp_path: Path, *args: str):
    config = tmp_path / "hangar.yaml"
    result = CliRunner().invoke(app, ["init", "-y", "--config-path", str(config), *args])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split()), yaml.safe_load(config.read_text())["mcp_servers"]


def test_a_local_scope_server_is_named_and_no_starter_server_is_added(project, tmp_path) -> None:
    client = _claude({project.resolve().as_posix(): {"mcpServers": LOCAL}})
    before = client.read_bytes()

    output, servers = _init(tmp_path)

    assert not servers
    assert output.count("Not moved: mine") == 2, "said when found, and again at the end"
    assert "claude mcp remove <name> --scope local" in output
    assert "s3cret" not in output
    after = json.loads(client.read_text())
    assert after["projects"] == json.loads(before)["projects"], "the entry stays where it was"
    assert CliRunner().invoke(app, ["init", "--undo"]).exit_code == 0
    assert client.read_bytes() == before


def test_it_is_named_when_only_another_client_is_selected(project, tmp_path) -> None:
    _claude({project.resolve().as_posix(): {"mcpServers": LOCAL}})
    (project / ".mcp.json").write_text("{}")

    output, servers = _init(tmp_path, "--client", "claude-code-project")

    assert "Not moved: mine" in output and not servers


def test_a_bundle_asked_for_by_name_is_still_added(project, tmp_path) -> None:
    _claude({project.resolve().as_posix(): {"mcpServers": LOCAL}})

    output, servers = _init(tmp_path, "--servers", "memory", "--skip-test")

    assert set(servers) == {"memory"} and "Not moved: mine" in output


@pytest.mark.parametrize(
    "projects",
    [{"/another/project": {"mcpServers": LOCAL}}, {}, None, [], {"PROJECT": None}, {"PROJECT": {"mcpServers": []}}],
)
def test_without_one_for_this_project_nothing_changes(project, tmp_path, projects) -> None:
    if isinstance(projects, dict):
        projects = {project.resolve().as_posix() if key == "PROJECT" else key: value for key, value in projects.items()}
    _claude(projects)

    output, servers = _init(tmp_path, "--skip-test")

    assert "Not moved" not in output and set(servers) == {"filesystem", "memory"}


def _file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.mark.parametrize(
    ("cwd", "key"),
    [
        ("plain/sub", "plain/sub"),
        ("repo/sub", "repo"),
        ("worktree/sub", "repo"),
        ("repo/module/sub", "repo/module"),
        ("bare-worktree", "bare.git"),
        ("link", "repo"),
    ],
)
def test_the_project_is_the_one_claude_code_would_use(project, tmp_path, cwd, key) -> None:
    """The layouts `claude mcp add` 2.1.358 was run in; the key is what it printed."""
    root = tmp_path.resolve()
    (root / "plain/sub").mkdir(parents=True)
    _file(root / "repo/.git/worktrees/worktree/commondir", "../..\n")
    _file(root / "worktree/.git", f"gitdir: {root}/repo/.git/worktrees/worktree\n")
    _file(root / "repo/module/.git", "gitdir: ../.git/modules/module\n")
    _file(root / "bare.git/worktrees/bare-worktree/commondir", "../..\n")
    _file(root / "bare-worktree/.git", f"gitdir: {root}/bare.git/worktrees/bare-worktree\n")
    for sub in ("repo/sub", "worktree/sub", "repo/module/sub"):
        (root / sub).mkdir()
    (root / "link").symlink_to(root / "repo/sub")
    _claude({(root / key).as_posix(): {"mcpServers": LOCAL}})

    assert read_local_scope(root / cwd).servers == ("mine",)
