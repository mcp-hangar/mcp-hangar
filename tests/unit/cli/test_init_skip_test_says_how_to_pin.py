"""After `init --skip-test` the next steps lead to pinned, served tools (#2475).

Nothing is pinned by such a run. `pin --check` then has nothing to compare and
reports that every pinned tool still matches, so it is not the step to name.
After a merge the command names the servers this run added: a plain
`pin --write` would also approve what changed in the servers already there.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from mcp_hangar.server.cli.commands import init as init_module
from mcp_hangar.server.cli.commands import pin as pin_module
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services.dependency_detector import DependencyStatus, RuntimeInfo

SERVER = Path(__file__).resolve().parents[2] / "fixtures" / "named_tool_server.py"
FLAT_STEP = (
    "Copy the tool names it writes under pins into the same server's flat list: your client is served only those"
)
LAST_STEPS = [
    "Restart your MCP client to activate the new configuration",
    "Run mcp-hangar status to verify the servers are healthy",
]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file every command here reads, on a machine with npx, uvx and no MCP client."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("MCP_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    found = {name: RuntimeInfo(name, f"/usr/bin/{name}", True) for name in ("npx", "uvx")}
    missing = {name: RuntimeInfo(name, None, False) for name in ("docker", "podman")}
    deps = DependencyStatus(**found, **missing)
    monkeypatch.setattr(init_module, "detect_dependencies", lambda: deps)
    # `pin` sets up process-wide logging, onto a stream that closes with the test.
    monkeypatch.setattr(pin_module, "_configure_logging", lambda *_: None)
    return tmp_path / "config.yaml"


def _next_steps(config: Path, *args: str) -> list[str]:
    """The numbered steps `init -y --skip-test` prints, one per line, without their numbers."""
    result = CliRunner().invoke(app, ["init", "-y", "--skip-test", "--config-path", str(config), *args])
    assert result.exit_code == 0, result.output
    lines = result.output.split("Next steps:")[1].split("Need help?")[0].strip().splitlines()
    assert [line.split(".")[0].strip() for line in lines] == [str(n) for n in range(1, len(lines) + 1)]
    return [line.split(". ", 1)[1].strip() for line in lines]


def _stdio(tool: str) -> dict[str, object]:
    return {"mode": "subprocess", "command": [sys.executable, str(SERVER), tool], "tool_projection": {"flat": []}}


def _write(config: Path, servers: dict[str, object], mode: str = "front_door") -> None:
    config.write_text(yaml.safe_dump({"mcp_servers": servers, "tool_access": {"mode": mode}}))


def test_a_new_config_is_pinned_whole(config: Path) -> None:
    steps = _next_steps(config, "--skip-clients", "--servers", "fetch,memory")

    assert steps == ["Run mcp-hangar pin --write to pin what your servers serve", FLAT_STEP, *LAST_STEPS]


def test_a_reset_config_is_a_new_one(config: Path) -> None:
    _write(config, {"old": _stdio("old_echo")})

    steps = _next_steps(config, "--skip-clients", "--servers", "fetch", "--reset")

    assert steps[0] == "Run mcp-hangar pin --write to pin what your servers serve"


def test_a_merge_names_only_the_servers_it_added(config: Path) -> None:
    _write(config, {"old": _stdio("old_echo"), "fetch": _stdio("fetch_echo")})

    steps = _next_steps(config, "--skip-clients", "--servers", "fetch,memory,filesystem")

    command = "mcp-hangar pin --write --server memory --server filesystem"
    assert steps == [f"Run {command} to pin what the added servers serve", FLAT_STEP, *LAST_STEPS]


def test_without_a_front_door_there_is_no_flat_list_to_fill(config: Path) -> None:
    _write(config, {"old": {"command": ["old"]}}, mode="egress")

    steps = _next_steps(config, "--skip-clients", "--servers", "fetch")

    assert steps == ["Run mcp-hangar pin --write --server fetch to pin what the added servers serve", *LAST_STEPS]


@pytest.mark.parametrize("args", [[], ["--servers", "fetch"]], ids=["nothing asked for", "already there"])
def test_a_merge_that_adds_nothing_has_no_pin_step(config: Path, args: list[str]) -> None:
    _write(config, {"fetch": _stdio("fetch_echo")})

    assert _next_steps(config, "--skip-clients", *args) == LAST_STEPS


def test_a_tool_access_that_is_no_mapping_does_not_break_the_summary(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("HANGAR_TEST_NOT_SET", raising=False)
    unset = "${HANGAR_TEST_NOT_SET}"
    config.write_text(yaml.safe_dump({"mcp_servers": {"fetch": _stdio("fetch_echo")}, "tool_access": unset}))

    assert _next_steps(config, "--skip-clients") == LAST_STEPS


def test_a_new_config_without_servers_has_no_pin_step(config: Path) -> None:
    """The client's own servers stay in the client under `--skip-test`, and `pin` exits 2 on an empty config."""
    client = config.with_name(".mcp.json")
    client.write_text(json.dumps({"mcpServers": {"alpha": {"command": "alpha"}}}))

    assert _next_steps(config, "--client", "claude-code-project") == LAST_STEPS


def test_the_printed_command_pins_the_added_servers_and_no_other(config: Path) -> None:
    """Followed as printed, it leaves the outdated pin of a server that was already there alone."""
    old = _stdio("old_echo")
    old["tool_projection"] = {"flat": ["old_echo"], "pins": {"old_echo": "0" * 64}}
    _write(config, {"old": old})
    command = _next_steps(config, "--skip-clients", "--servers", "fetch,memory")[0]
    document = yaml.safe_load(config.read_text())
    # The registry's packages are not installed here; the entries keep their names and get a local server.
    document["mcp_servers"].update(fetch=_stdio("fetch_echo"), memory=_stdio("memory_echo"))
    config.write_text(yaml.safe_dump(document))

    args = command.removeprefix("Run mcp-hangar ").split(" to pin ")[0].split()
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0, result.output
    servers = yaml.safe_load(config.read_text())["mcp_servers"]
    assert servers["old"] == old
    assert list(servers["fetch"]["tool_projection"]["pins"]) == ["fetch_echo"]
    assert list(servers["memory"]["tool_projection"]["pins"]) == ["memory_echo"]
