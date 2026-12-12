"""Export, backup and diff redact a remote upstream's `http.headers` values (#2393).

`McpServer.to_config_dict` copied the `http` block unchanged, so `POST
/config/export` and a backup wrote every header value as configured, after
`${VAR}` resolution, while `env` and the remote `auth` block were redacted. On
`GET /config/diff` the key-name pass redacted `Authorization` but left a header
such as `X-Custom` as configured. A header value is secret by type (ADR-032
§6): every value is redacted, whatever the header is called, and the names are
kept so the output is still a readable configuration.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from starlette.testclient import TestClient

from mcp_hangar.domain.contracts.persistence import McpServerConfigSnapshot
from mcp_hangar.domain.model import McpServer
from mcp_hangar.domain.value_objects import McpServerMode
from mcp_hangar.server.bootstrap.composition import set_running_config_path

FROM_ENV = "upstream-header-value-from-the-environment"
LITERAL = "plain-custom-header-value"
ENDPOINT = "https://upstream.example.test/mcp"
REDACTED_HEADERS = {"Authorization": "[REDACTED]", "X-Custom": "[REDACTED]"}


def _upstream() -> McpServer:
    # As the loader builds it: `${UPSTREAM_HEADER}` is already resolved.
    return McpServer(
        mcp_server_id="upstream",
        mode=McpServerMode.REMOTE,
        endpoint=ENDPOINT,
        http={"headers": {"Authorization": FROM_ENV, "X-Custom": LITERAL}, "read_timeout": 45},
    )


class TestTheSpec:
    def test_every_header_value_is_redacted_and_every_name_kept(self) -> None:
        spec = _upstream().to_config_dict()

        assert spec["http"]["headers"] == REDACTED_HEADERS

    def test_the_rest_of_the_http_block_survives(self) -> None:
        assert _upstream().to_config_dict()["http"]["read_timeout"] == 45

    def test_the_aggregate_keeps_the_values_it_connects_with(self) -> None:
        server = _upstream()
        server.to_config_dict()

        assert server.http_config == {"headers": {"Authorization": FROM_ENV, "X-Custom": LITERAL}, "read_timeout": 45}


@pytest.fixture
def surfaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The four configuration surfaces, over one running file and one live server."""
    from mcp_hangar.server.api.router import create_api_router

    server = _upstream()
    monkeypatch.setenv("UPSTREAM_HEADER", FROM_ENV)
    on_disk = server.to_config_dict()
    on_disk["http"] = {"headers": {"Authorization": "${UPSTREAM_HEADER}", "X-Custom": LITERAL}, "read_timeout": 45}
    path = tmp_path / "running.yaml"
    path.write_text(yaml.safe_dump({"mcp_servers": {"upstream": on_disk}}))
    set_running_config_path(str(path))

    ctx = MagicMock()
    ctx.auth_components = None
    ctx.repository.get_all.return_value = {"upstream": server}
    ctx.groups = {}
    ctx.full_config = {}
    ctx.runtime.config_repository = MagicMock(
        get_all=AsyncMock(
            return_value=[McpServerConfigSnapshot(mcp_server_id="upstream", mode="remote", endpoint=ENDPOINT)]
        )
    )
    manager = MagicMock(global_limit=0, default_mcp_server_limit=0)
    with (
        patch("mcp_hangar.server.api.middleware.get_context", return_value=ctx),
        patch("mcp_hangar.server.api.config.get_context", return_value=ctx),
        patch("mcp_hangar.server.config_serializer.get_context", return_value=ctx),
        patch("mcp_hangar.server.tools.batch.concurrency.get_concurrency_manager", return_value=manager),
    ):
        yield TestClient(create_api_router(auth_components=None), raise_server_exceptions=False), path
    set_running_config_path(None)


def test_export_backup_get_and_diff_agree(surfaces) -> None:
    client, path = surfaces

    exported = client.post("/config/export")
    backed_up = client.post("/config/backup")
    served = client.get("/config/")
    diffed = client.get("/config/diff")

    for response in (exported, backed_up, served, diffed):
        assert response.status_code == 200, response.text
    backup_text = Path(backed_up.json()["path"]).read_text()
    for text in (exported.text, backup_text, served.text, diffed.text):
        assert FROM_ENV not in text
        assert LITERAL not in text

    export = yaml.safe_load(exported.json()["yaml"])["mcp_servers"]["upstream"]
    backup = yaml.safe_load(backup_text)["mcp_servers"]["upstream"]
    diff = diffed.json()
    on_disk, in_memory = (diff[side]["mcp_servers"]["upstream"] for side in ("on_disk", "in_memory"))
    for spec in (export, backup, on_disk, in_memory):
        assert spec["http"] == {"headers": REDACTED_HEADERS, "read_timeout": 45}
    # The stored record carries no `http` block, so `GET /config` has no header to show.
    assert "http" not in served.json()["config"]["mcp_servers"][0]


def test_an_unchanged_file_with_headers_reports_no_diff(surfaces) -> None:
    client, _ = surfaces

    body = client.get("/config/diff").json()

    assert body["has_diff"] is False, body["diff"]


def test_an_inline_group_members_headers_are_redacted_on_the_files_side(surfaces) -> None:
    client, path = surfaces
    member = {"id": "member", "mode": "remote", "endpoint": ENDPOINT, "http": {"headers": {"X-Custom": LITERAL}}}
    document = yaml.safe_load(path.read_text())
    document["mcp_servers"]["pool"] = {"mode": "group", "members": [member]}
    path.write_text(yaml.safe_dump(document))

    response = client.get("/config/diff")

    assert response.status_code == 200, response.text
    assert LITERAL not in response.text
    [served_member] = response.json()["on_disk"]["mcp_servers"]["pool"]["members"]
    assert served_member["http"] == {"headers": {"X-Custom": "[REDACTED]"}}
