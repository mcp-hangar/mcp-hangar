"""A server's command is its program and argument count on every config route (#2481).

`GET /config`, `GET /config/diff` and `POST /config/export` returned it whole,
while the `env` value beside it was redacted. An argument has no name to tell a
credential by, so none is served. The backup file keeps the command: it is
written beside the configuration that holds it already.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest
import yaml
from starlette.testclient import TestClient

from mcp_hangar.domain.contracts.persistence import McpServerConfigSnapshot
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.domain.model.mcp_server import McpServer
from mcp_hangar.server.api.router import create_api_router
from mcp_hangar.server.bootstrap.composition import set_running_config_path
from mcp_hangar.server.config import _load_mcp_server_config

SENTINEL = "SENTINEL-ARGUMENT"
COMMAND = ["python", "-m", "srv", f"--token={SENTINEL}"]


@pytest.fixture
def ctx(tmp_path: Path):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "mcp_servers": {
                    "srv": {"mode": "subprocess", "command": COMMAND[:3], "args": COMMAND[3:]},
                    "image": {"mode": "docker", "image": "tool:1", "args": [SENTINEL, "x"]},
                    "text": {"mode": "subprocess", "command": f"python {SENTINEL}"},
                    "group": {"mode": "group", "members": [{"id": "m", "mode": "subprocess", "command": COMMAND}]},
                    "named": {"mode": "subprocess", "command": ["python"], "env": {"command": "a b", "args": "c"}},
                }
            }
        )
    )
    set_running_config_path(str(path))
    server = McpServer(mcp_server_id="srv", mode="subprocess", command=COMMAND)
    context = Mock(auth_components=None, groups={}, full_config={})
    context.repository.get_all.return_value = {"srv": server}
    snapshot = McpServerConfigSnapshot(mcp_server_id="srv", mode="subprocess", command=COMMAND)
    context.runtime.config_repository = Mock(get_all=AsyncMock(return_value=[snapshot]))
    with (
        patch("mcp_hangar.server.api.middleware.get_context", return_value=context),
        patch("mcp_hangar.server.api.config.get_context", return_value=context),
        patch("mcp_hangar.server.config_serializer.get_context", return_value=context),
    ):
        yield context
    set_running_config_path(None)


def _ask(method: str, path: str) -> dict[str, Any]:
    client = TestClient(create_api_router(auth_components=None), raise_server_exceptions=False)
    response = client.request(method, path)
    assert response.status_code == 200, response.text
    assert SENTINEL not in response.text
    return response.json()


def test_get_config(ctx: Mock) -> None:
    record = _ask("GET", "/config/")["config"]["mcp_servers"][0]

    assert (record["command"], record["argument_count"]) == (["python"], 3)


def test_export(ctx: Mock) -> None:
    record = yaml.safe_load(_ask("POST", "/config/export")["yaml"])["mcp_servers"]["srv"]

    assert (record["command"], record["argument_count"]) == (["python"], 3)


def test_diff_on_both_sides(ctx: Mock) -> None:
    body = _ask("GET", "/config/diff")

    assert body["in_memory"]["mcp_servers"]["srv"]["argument_count"] == 3
    on_disk = body["on_disk"]["mcp_servers"]
    assert on_disk["srv"] == {"mode": "subprocess", "command": ["python"], "argument_count": 3}
    assert on_disk["image"] == {"mode": "docker", "image": "tool:1", "argument_count": 2}
    assert on_disk["text"] == {"mode": "subprocess", "command": ["python"], "argument_count": 1}
    assert on_disk["group"]["members"] == [
        {"id": "m", "mode": "subprocess", "command": ["python"], "argument_count": 3}
    ]
    assert on_disk["named"]["env"] == {"command": "a b", "args": "c"}


@pytest.mark.parametrize(("running", "differs"), [(COMMAND, False), ([*COMMAND[:3], "--token=other"], True)])
def test_a_changed_argument_is_still_a_difference(ctx: Mock, running: list[str], differs: bool) -> None:
    on_disk = {"mcp_servers": {"srv": {"command": COMMAND}}}
    in_memory = {"mcp_servers": {"srv": {"command": running}}}
    with (
        patch("mcp_hangar.server.config.load_config_from_file", return_value=on_disk),
        patch("mcp_hangar.server.api.config.serialize_full_config", return_value=in_memory),
    ):
        body = _ask("GET", "/config/diff")

    assert body["has_diff"] is differs
    assert body["diff"] == ""


def test_the_backup_file_keeps_the_command(ctx: Mock) -> None:
    written = Path(_ask("POST", "/config/backup")["path"])

    assert yaml.safe_load(written.read_text())["mcp_servers"]["srv"]["command"] == COMMAND


@pytest.mark.parametrize(
    ("args", "found"),
    [(f"--token={SENTINEL}", "str"), ({"token": SENTINEL}, "dict"), ([SENTINEL, 7], "a list with int in it")],
)
def test_args_of_the_wrong_type_are_refused_by_type(args: Any, found: str) -> None:
    with pytest.raises(ConfigurationError) as raised:
        _load_mcp_server_config("srv", {"mode": "subprocess", "command": ["python"], "args": args})

    assert str(raised.value) == f"mcp_server 'srv': args must be a list of strings, got {found}"
