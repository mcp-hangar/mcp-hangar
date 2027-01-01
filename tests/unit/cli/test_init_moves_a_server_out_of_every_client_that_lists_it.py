"""One server in several clients leaves each of them in one `init` run, or none (#2504).

Only the first client lost its direct entry. The others got the Hangar entry beside
theirs, listed the server twice, and `init` said nothing about it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from click.testing import Result
from typer.testing import CliRunner

from mcp_hangar.server.cli.commands import init as init_module
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services.dependency_detector import DependencyStatus, RuntimeInfo

SERVER = Path(__file__).resolve().parents[2] / "fixtures" / "named_tool_server.py"
CLIENTS = (".claude.json", ".mcp.json", ".cursor/mcp.json")  # in the order `init` reads them


def _server(tool: str) -> dict[str, object]:
    return {"command": sys.executable, "args": [str(SERVER), tool], "env": {}}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.delenv("MCP_CONFIG", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    found = {"npx": RuntimeInfo("npx", "/usr/bin/npx", True)}
    missing = {name: RuntimeInfo(name, None, False) for name in ("uvx", "docker", "podman")}
    monkeypatch.setattr(init_module, "detect_dependencies", lambda: DependencyStatus(**found, **missing))
    return tmp_path


def _path(home: Path, client: str) -> Path:
    return home / "project" / client if client == ".mcp.json" else home / client


def _list(home: Path, *servers: dict[str, object]) -> dict[str, bytes]:
    """Write one client file per item of *servers*, and return what each holds."""
    for client, entries in zip(CLIENTS, servers, strict=False):
        path = _path(home, client)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"mcpServers": entries}))
    return {client: _path(home, client).read_bytes() for client in CLIENTS[: len(servers)]}


def _run(home: Path, *args: str) -> Result:
    result = CliRunner().invoke(app, ["init", *args])
    assert result.exit_code == 0, result.output
    return result


def _entries(home: Path, client: str) -> dict[str, object]:
    return json.loads(_path(home, client).read_text())["mcpServers"]


def test_every_client_keeps_only_the_hangar_entry_and_undo_restores_them(home: Path) -> None:
    before = _list(home, *[{"shared": _server("shared_echo")}] * 3)
    config = home / "hangar.yaml"

    _run(home, "-y", "--config-path", str(config))

    assert {client: list(_entries(home, client)) for client in CLIENTS} == dict.fromkeys(CLIENTS, ["mcp-hangar"])
    assert list(yaml.safe_load(config.read_text())["mcp_servers"]) == ["shared"]

    _run(home, "--undo")

    assert {client: _path(home, client).read_bytes() for client in CLIENTS} == before


def test_a_server_that_does_not_start_stays_in_every_client_and_is_named_for_each(home: Path) -> None:
    broken = {"command": str(home / "no-such-server")}
    _list(home, {"broken": broken}, {"broken": broken})

    result = _run(home, "-y", "--config-path", str(home / "hangar.yaml"))

    for client in CLIENTS[:2]:
        assert _entries(home, client)["broken"] == broken
    assert result.output.count("broken -- did not start") == 2


def test_another_server_under_the_same_name_stays_and_is_reported(home: Path) -> None:
    other = _server("other_echo")
    _list(home, {"shared": _server("shared_echo")}, {"shared": other}, {"shared": _server("shared_echo")})

    result = _run(home, "-y", "--config-path", str(home / "hangar.yaml"))

    assert list(_entries(home, CLIENTS[0])) == list(_entries(home, CLIENTS[2])) == ["mcp-hangar"]
    assert _entries(home, CLIENTS[1])["shared"] == other
    assert "lists a different server under this name" in " ".join(result.output.split())
