"""`init` keeps an existing config, so it first asks whether a gateway starts on it (#2475).

It used to keep a refused one, move the client's servers behind Hangar and exit 0,
which left the client with one entry: a gateway that does not start.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import yaml
from click.testing import Result
from typer.testing import CliRunner

from mcp_hangar.server.cli.commands import init as init_module
from mcp_hangar.server.cli.commands.config import startup_problems
from mcp_hangar.server.cli.errors import CLIError
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services.dependency_detector import DependencyStatus, RuntimeInfo

SERVER = Path(__file__).resolve().parents[2] / "fixtures" / "named_tool_server.py"
NAME = "HANGAR_TEST_NOT_SET"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A machine with npx, and one project client that has a server of its own."""
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    for name in ("MCP_CONFIG", "HANGAR_CONFIG_STRICT", NAME):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    found = {name: RuntimeInfo(name, f"/usr/bin/{name}", True) for name in ("npx", "uvx")}
    missing = {name: RuntimeInfo(name, None, False) for name in ("docker", "podman")}
    monkeypatch.setattr(init_module, "detect_dependencies", lambda: DependencyStatus(**found, **missing))
    client = {"mcpServers": {"beta": {"command": sys.executable, "args": [str(SERVER), "beta_echo"]}}}
    (tmp_path / ".mcp.json").write_text(json.dumps(client))
    return tmp_path


def _config(**sections: Any) -> dict[str, Any]:
    old = {"command": [sys.executable, str(SERVER), "old_echo"], "tool_projection": {"flat": ["old_echo"]}}
    return {"mcp_servers": {"old": old}, "tool_access": {"mode": "front_door"}, **sections}


def _init(home: Path, config: dict[str, Any], *args: str) -> Result:
    (home / "config.yaml").write_text(yaml.safe_dump(config))
    options = ["--client", "claude-code-project", "--config-path", str(home / "config.yaml"), *args]
    return CliRunner().invoke(app, ["init", "-y", *options])


def _files(home: Path) -> dict[str, bytes]:
    return {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*") if path.is_file()}


@pytest.mark.parametrize(
    ("sections", "named"),
    [
        ({"tool_access": "front_door"}, "tool_access: must be a mapping, got str"),
        ({"tool_access": None}, "tool_access"),
        ({"tool_access": {"mode": "frontdoor"}}, "tool_access.mode"),
        ({"tool_access": {"mode": "front_door", "rules": []}}, "tool_access.rules"),
        ({"ssrf": {"trusted_network": []}}, "ssrf.trusted_network: unknown key; allowed keys: ['trusted_networks']"),
        ({"auth": {"stdoi": {}}}, "auth.stdoi"),
        ({"max_response_bytes": 0, "mcp_servers": {"a": {"command": ["a"], "max_consecutive_failures": 500}}}, "500"),
        # An unset variable elsewhere does not hide it.
        ({"ssrf": {"trusted_network": []}, "logging": {"level": f"${{{NAME}}}"}}, "ssrf.trusted_network"),
    ],
)
@pytest.mark.parametrize("args", [(), ("--skip-test", "--servers", "fetch")], ids=["plain", "skip-test"])
def test_it_names_the_key_and_writes_nothing(
    home: Path, sections: dict[str, Any], named: str, args: tuple[str, ...]
) -> None:
    config = _config(**sections)
    before = {**_files(home), "config.yaml": yaml.safe_dump(config).encode()}

    result = _init(home, config, *args)

    assert isinstance(result.exception, CLIError)
    assert result.exception.exit_code == 1
    assert named in result.exception.reason.replace("\\[", "[")
    assert _files(home) == before


def test_a_refused_tool_access_is_not_read_as_egress(home: Path) -> None:
    """Its default would have the message tell the user to remove `flat`, which is right as it is."""
    result = _init(home, _config(tool_access="front_door"))

    assert isinstance(result.exception, CLIError)
    assert result.exception.reason == "  tool_access: must be a mapping, got str"


def _init_asked(home: Path, monkeypatch: pytest.MonkeyPatch, answer: str) -> Result:
    """Interactive `init` over a refused config, with *answer* to what to do with the file."""
    questions = MagicMock()
    questions.select.return_value.ask.return_value = answer
    monkeypatch.setattr(init_module, "questionary", questions)
    (home / "config.yaml").write_text(yaml.safe_dump(_config(tool_access="front_door")))
    args = ["--skip-clients", "--skip-test", "--servers", "fetch", "--config-path", str(home / "config.yaml")]
    return CliRunner().invoke(app, ["init", *args])


def test_asked_it_names_the_key_and_can_back_up_and_overwrite(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result = _init_asked(home, monkeypatch, "backup")

    assert result.exit_code == 0, result.output
    assert "tool_access: must be a mapping, got str" in result.output
    [backup] = home.glob("config.backup.*.yaml")
    assert yaml.safe_load(backup.read_text()) == _config(tool_access="front_door")
    assert startup_problems(yaml.safe_load((home / "config.yaml").read_text())) == ([], [])


@pytest.mark.parametrize(("answer", "error"), [("merge", CLIError), ("abort", SystemExit)])
def test_asked_it_changes_nothing_when_the_file_stays(
    home: Path, monkeypatch: pytest.MonkeyPatch, answer: str, error: type[BaseException]
) -> None:
    before = {**_files(home), "config.yaml": yaml.safe_dump(_config(tool_access="front_door")).encode()}

    result = _init_asked(home, monkeypatch, answer)

    assert isinstance(result.exception, error)
    assert "tool_access: must be a mapping, got str" in result.output
    assert _files(home) == before


def test_reset_replaces_it(home: Path) -> None:
    result = _init(home, _config(tool_access="front_door"), "--reset", "--skip-test")

    assert result.exit_code == 0, result.output
    assert yaml.safe_load((home / "config.yaml").read_text())["tool_access"] == {"mode": "front_door"}


@pytest.mark.parametrize(
    ("sections", "at"),
    [
        ({"ssrf": {"trusted_networks": [f"${{{NAME}}}"]}}, "ssrf.trusted_networks.0"),
        ({"tool_access": {"mode": f"${{{NAME}}}"}}, "tool_access.mode"),
        ({"interceptors": {"validators": [{"type": f"${{{NAME}}}"}]}}, "interceptors.validators.0.type"),
        ({"hot_loading": {"inherit_env": [f"${{{NAME}}}"]}}, "hot_loading.inherit_env.0"),
        ({"auth": {"oidc": {"issuer": f"${{{NAME}}}", "audience": "a"}}}, "auth.oidc.issuer"),
        ({"mcp_servers": {"old": {"command": ["old"], "env": {"T": f"${{{NAME}}}"}}}}, "mcp_servers.old.env.T"),
        ({"mcp_servers": {"old": {"command": ["old"], "idle_ttl_s": f"${{{NAME}}}"}}}, "mcp_servers.old.idle_ttl_s"),
    ],
)
def test_an_unset_variable_alone_is_only_said(home: Path, sections: dict[str, Any], at: str) -> None:
    config = _config(**sections)

    result = _init(home, config, "--skip-test")

    assert result.exit_code == 0, result.output
    assert "Not set in this shell" in result.output
    assert at in result.output
    assert yaml.safe_load((home / "config.yaml").read_text()) == config
    assert "mcp-hangar" in json.loads((home / ".mcp.json").read_text())["mcpServers"]


def test_a_config_the_gateway_takes_is_not_mentioned(home: Path) -> None:
    result = _init(home, _config(logging={"level": f"${{{NAME}:-INFO}}"}), "--skip-test")

    assert result.exit_code == 0, result.output
    assert "Not set in this shell" not in result.output


@pytest.mark.parametrize("strict", [True, False])
def test_an_unknown_key_stops_it_only_where_the_gateway_is_strict(
    home: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    monkeypatch.setenv("HANGAR_CONFIG_STRICT", str(strict))

    result = _init(home, _config(loging={}), "--skip-test")

    assert isinstance(result.exception, CLIError) is strict
