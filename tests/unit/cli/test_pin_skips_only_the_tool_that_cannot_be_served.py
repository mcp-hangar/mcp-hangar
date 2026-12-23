"""`mcp-hangar pin` and the `init` smoke test skip only the tool the gateway cannot serve (#2405).

The gateway withholds a tool whose definition does not encode as UTF-8 JSON,
does not validate as an MCP ``Tool`` or cannot be hashed, and serves the rest
of the server (#2404). Pinning reads the same tools, so it judges each one the
same way: the others are digested and pinned, the skipped tool is named with
the error type and never its definition, and the command exits 2.

The server is stubbed at `build_mcp_server`, so `observe_digests`,
`_observe_one` and the smoke test's own reading run as they do for a real one.

Naming: neutral placeholders only.
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import structlog
import yaml
from rich.console import Console
from typer.testing import CliRunner

from mcp_hangar.domain.model.tool_catalog import ToolSchema
from mcp_hangar.domain.services.digest_computation import compute_tool_digest
from mcp_hangar.domain.value_objects import McpServerState
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.cli.services import pinning, smoke_test
from mcp_hangar.server.cli.services.pinning import Drift, Observation, find_drift, three_digest_pin

SERVER = "store"
SCHEMA = {"type": "object"}
OLD_PIN = "a" * 64
UNSERVABLE_TEXT = "Read an item \ud800 now."


def _tool(name: str, **fields: Any) -> ToolSchema:
    return ToolSchema(name=name, description=fields.pop("description", "An item."), input_schema=SCHEMA, **fields)


GOOD = _tool("write_item")
GOOD_DIGEST = compute_tool_digest(GOOD.to_dict()).sha256
GOOD_PIN = three_digest_pin(GOOD.to_dict())
SERVED = [
    _tool("read_item", description=UNSERVABLE_TEXT),  # no UTF-8 encoding
    _tool("count_item", description=42),  # hashes, but is not an MCP Tool
    GOOD,
]


@pytest.fixture(autouse=True)
def isolated_logging(monkeypatch):
    """Each run calls `setup_logging`, which rewrites process-global state; put it back."""
    for name in ("MCP_LOG_LEVEL", "MCP_CONFIG", "MCP_JSON_LOGS"):
        monkeypatch.delenv(name, raising=False)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    config = structlog.get_config()
    yield
    root.handlers[:] = handlers
    root.setLevel(level)
    structlog.configure(**config)


@pytest.fixture(autouse=True)
def stub_server(monkeypatch) -> list[ToolSchema]:
    served = list(SERVED)

    def build(mcp_server_id: str, spec: dict[str, Any]) -> Mock:
        server = Mock(state=McpServerState.READY)
        server.get_tool_schemas.return_value = list(served)
        server.upstream_identity.return_value = "stub"
        return server

    def load(path: str) -> dict[str, Any]:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))

    for module in (pinning, smoke_test):
        monkeypatch.setattr(module, "build_mcp_server", build)
        monkeypatch.setattr(module, "load_configuration", load)
    return served


def write_config(tmp_path: Path, pins: dict[str, str] | None = None) -> Path:
    spec: dict[str, Any] = {"mode": "subprocess", "command": ["true"]}
    if pins:
        spec["tool_projection"] = {"pins": pins}
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"mcp_servers": {SERVER: spec}}), encoding="utf-8")
    return path


def pins_in(path: Path) -> dict[str, str]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["mcp_servers"][SERVER]["tool_projection"]["pins"]


def test_write_pins_the_other_tools_and_names_the_skipped_ones(tmp_path):
    config = write_config(tmp_path)

    result = CliRunner().invoke(app, ["pin", "--config", str(config), "--write"])

    assert result.exit_code == 2, result.output
    assert pins_in(config) == {"write_item": GOOD_PIN}
    assert "pinned store: 1 tool(s)" in result.stdout
    assert "skipped store.read_item: its definition cannot be served (UnicodeEncodeError)" in result.stdout
    assert "skipped store.count_item: its definition cannot be served (ValidationError)" in result.stdout
    assert "Read an item" not in result.stdout


def test_write_keeps_the_pin_a_skipped_tool_already_has(tmp_path):
    # Dropping it would unpin the tool silently, as for a server that did not answer.
    config = write_config(tmp_path, pins={"read_item": OLD_PIN, "write_item": OLD_PIN})

    result = CliRunner().invoke(app, ["pin", "--config", str(config), "--write"])

    assert result.exit_code == 2, result.output
    assert pins_in(config) == {"read_item": OLD_PIN, "write_item": GOOD_PIN}


def test_json_names_each_skipped_tool_and_its_error_type(tmp_path):
    result = CliRunner().invoke(app, ["pin", "--config", str(write_config(tmp_path)), "--json"])

    assert result.exit_code == 2, result.output
    answer = json.loads(result.stdout)
    assert answer["digests"] == {SERVER: {"write_item": GOOD_PIN}}
    assert answer["skipped"] == {SERVER: {"count_item": "ValidationError", "read_item": "UnicodeEncodeError"}}
    assert answer["unreachable"] == {}


def test_check_reports_a_pinned_skipped_tool_as_skipped_not_gone(tmp_path):
    config = write_config(tmp_path, pins={"read_item": OLD_PIN, "write_item": GOOD_DIGEST})

    result = CliRunner().invoke(app, ["pin", "--config", str(config), "--check"])

    assert result.exit_code == 2, result.output
    assert "no longer served" not in result.stdout
    assert "skipped store.read_item: its definition cannot be served (UnicodeEncodeError)" in result.stdout


def test_a_name_with_a_lone_surrogate_is_shown_escaped(tmp_path, stub_server):
    stub_server.append(_tool("drop_\ud800"))

    result = CliRunner().invoke(app, ["pin", "--config", str(write_config(tmp_path)), "--json"])

    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["skipped"][SERVER]["drop_\\ud800"] == "UnicodeEncodeError"


def test_the_init_smoke_test_pins_the_other_tools_and_names_the_skipped_ones(tmp_path):
    out = io.StringIO()

    result = smoke_test.run_smoke_test(write_config(tmp_path), console=Console(file=out, width=200))

    [server] = result.results
    assert server.success
    assert server.digests == {"write_item": GOOD_PIN}
    assert set(server.definitions) == {"write_item"}
    assert server.skipped == {"count_item": "ValidationError", "read_item": "UnicodeEncodeError"}
    assert (
        "SKIPPED store.read_item: its definition cannot be served (UnicodeEncodeError) -- not pinned" in out.getvalue()
    )
    assert "Read an item" not in out.getvalue()


def test_a_group_pin_a_member_skipped_is_not_reported_as_unserved():
    config = {
        "mcp_servers": {
            "pool": {"mode": "group", "members": [{"id": SERVER}], "tool_projection": {"pins": {"read_item": OLD_PIN}}},
            SERVER: {"mode": "subprocess", "command": ["true"]},
        }
    }
    skipped = Observation(SERVER, {"write_item": GOOD_DIGEST}, skipped={"read_item": "UnicodeEncodeError"})

    assert find_drift(config, [skipped]) == []
    assert find_drift(config, [Observation(SERVER, {"write_item": GOOD_DIGEST})]) == [
        Drift("pool", "read_item", OLD_PIN, None)
    ]
