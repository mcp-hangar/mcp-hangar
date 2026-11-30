"""A stored tool-access row of an earlier server does not govern a later server under its id (#2331).

The REST endpoint stores a policy by scope and id. The replay at startup and at
reload put every row over the policies the file declares, so a server the file
declared under an id an earlier server had used was governed by the earlier
server's row: narrower or broader than its own policy, with the file's deny or
approval patterns gone.

A row now carries the server it was written for (its upstream), and the replay
applies it only to that server. A row written before the stamp may only narrow
what the file declares. A row written for the server that still holds the id
goes over the file's policy, as before (#915, #1430).

Through the real `SetToolAccessPolicyHandler`, `ReloadConfigurationHandler`,
`ServerConfigLoader`, `_replay_tap_policies` and `ToolAccessPolicyProjection`.
On SQLite always, and on PostgreSQL when ``HANGAR_TEST_POSTGRES_DSN`` names one
(the `live` CI job has it). The black-box run over streamable HTTP is in
`tests/live`.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
import yaml

from mcp_hangar.application.commands import ReloadConfigurationCommand
from mcp_hangar.application.commands.reload_handler import ReloadConfigurationHandler
from mcp_hangar.auth.bootstrap import _replay_tap_policies
from mcp_hangar.auth.commands.commands import SetToolAccessPolicyCommand
from mcp_hangar.auth.commands.handlers import SetToolAccessPolicyHandler
from mcp_hangar.auth.infrastructure.sqlite_tap_store import SQLiteToolAccessPolicyStore
from mcp_hangar.domain.events import ToolAccessPolicySet
from mcp_hangar.domain.model import McpServer
from mcp_hangar.domain.services.tool_access_resolver import get_tool_access_resolver, reset_tool_access_resolver
from mcp_hangar.domain.value_objects import ToolAccessPolicy
from mcp_hangar.infrastructure.persistence.log_buffer import remove_log_buffer
from mcp_hangar.server import config as server_config
from mcp_hangar.server.config import ServerConfigLoader, load_configuration
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS, get_runtime

DSN = os.environ.get("HANGAR_TEST_POSTGRES_DSN", "")
SERVER = "reused"
#: Two upstreams: the earlier server and the later one the file declares under the same id.
EARLIER = ["python", "-c", "pass"]
LATER = ["python", "-c", "pass", "later"]
#: The later server's own policy.
FILE_TOOLS = {"deny_list": ["internal_*"], "approval_list": ["refund_*"]}

#: The shapes a row of the earlier server can have, as written to the store.
ROWS = {
    "narrower": ToolAccessPolicy(deny_list=("internal_*", "add")),
    "broader": ToolAccessPolicy(allow_list=("*",)),
    "unrestricted": ToolAccessPolicy(),
    "own_approval_list": ToolAccessPolicy(deny_list=("add",), approval_list=("other_*",)),
}
#: The earlier server's file, which gives a row set over REST its approval list.
EARLIER_TOOLS = {"own_approval_list": {"approval_list": ["other_*"]}}


def _sqlite(tmp_path: Path) -> Iterator[Any]:
    store = SQLiteToolAccessPolicyStore(tmp_path / "auth.db")
    yield store
    store.close()


def _postgres(_tmp_path: Path) -> Iterator[Any]:
    psycopg2 = pytest.importorskip("psycopg2", reason="the postgres extra is not installed")
    from mcp_hangar.infrastructure.persistence.backends.postgresql.tool_access_policy_store import (
        PostgresToolAccessPolicyStore,
    )

    class _DirectFactory:
        @contextmanager
        def get_connection(self) -> Iterator[Any]:
            conn = psycopg2.connect(DSN)
            try:
                yield conn
            finally:
                conn.close()

    factory = _DirectFactory()

    def drop() -> None:
        with factory.get_connection() as conn, conn.cursor() as cur:
            cur.execute("DROP TABLE IF EXISTS tool_access_policies")
            conn.commit()

    drop()
    store = PostgresToolAccessPolicyStore(factory)
    store.initialize()
    yield store
    drop()


@pytest.fixture(
    params=[
        pytest.param(_sqlite, id="sqlite"),
        pytest.param(
            _postgres,
            id="postgresql",
            marks=[pytest.mark.live, pytest.mark.skipif(not DSN, reason="HANGAR_TEST_POSTGRES_DSN is not set")],
        ),
    ]
)
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    yield from request.param(tmp_path)


def _reset() -> None:
    reset_tool_access_resolver()
    server_config._BUILT_FROM.clear()
    repository = get_runtime().repository
    remove_log_buffer(SERVER)
    if repository.exists(SERVER):
        repository.remove(SERVER)
    GROUPS.clear()


def _server(command: list[str], tools: dict[str, Any] | None = None) -> dict[str, Any]:
    """A server that is never started: reload only builds, stops and replaces it."""
    return {"mode": "subprocess", "command": command, **({"tools": tools} if tools else {})}


class _Gateway:
    """One config file and one policy store, started, reloaded and restarted."""

    def __init__(self, tmp_path: Path, store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.path = tmp_path / "config.yaml"
        self.store = store
        monkeypatch.setattr(get_context(), "auth_components", SimpleNamespace(tap_store=store))

    def start(self, servers: dict[str, Any]) -> None:
        """A process start: the file, then the stored policies."""
        _reset()
        self._write(servers)
        load_configuration(str(self.path))
        _replay_tap_policies(self.store)

    def reload(self, servers: dict[str, Any]) -> dict[str, Any]:
        self._write(servers)
        handler = ReloadConfigurationHandler(
            get_runtime().repository, Mock(), str(self.path), config_loader=ServerConfigLoader(), groups=GROUPS
        )
        return handler.handle(ReloadConfigurationCommand(requested_by="test"))

    def set_over_rest(self, policy: ToolAccessPolicy) -> None:
        """What `POST /api/auth/policies/provider/<id>` does; the approval list comes from the server's file."""
        SetToolAccessPolicyHandler(tap_store=self.store, event_bus=Mock()).handle(
            SetToolAccessPolicyCommand(
                scope="provider",
                target_id=SERVER,
                allow_list=list(policy.allow_list),
                deny_list=list(policy.deny_list),
            )
        )

    def deny_over_rest(self, *tools: str) -> None:
        self.set_over_rest(ToolAccessPolicy(deny_list=tools))

    def run_over_the_api(self, command: list[str]) -> None:
        """A server made over REST, or updated to another upstream: the running object under the id."""
        repository = get_runtime().repository
        if repository.exists(SERVER):
            repository.remove(SERVER)
        repository.add(SERVER, McpServer(mcp_server_id=SERVER, mode="subprocess", command=command))

    def _write(self, servers: dict[str, Any]) -> None:
        self.path.write_text(yaml.safe_dump({"mcp_servers": servers}, sort_keys=False))


@pytest.fixture
def gateway(tmp_path: Path, store: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Gateway]:
    _reset()
    yield _Gateway(tmp_path, store, monkeypatch)
    _reset()


def _in_force() -> ToolAccessPolicy | None:
    return get_tool_access_resolver().get_configured_policy("provider", SERVER)


def _assert_exactly_the_files_policy() -> None:
    policy = _in_force()
    assert policy is not None, "the later server runs with no policy"
    assert policy.deny_list == ("internal_*",)
    assert policy.approval_list == ("refund_*",)
    assert policy.allow_list == ()
    assert not policy.is_tool_allowed("internal_audit")
    assert policy.requires_approval("refund_payment")
    assert policy.is_tool_allowed("add")


class TestALaterServerUnderTheId:
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_a_restart_gives_it_exactly_its_files_policy(self, gateway: _Gateway, shape: str) -> None:
        gateway.start({SERVER: _server(EARLIER, EARLIER_TOOLS.get(shape))})
        gateway.set_over_rest(ROWS[shape])
        assert gateway.store.get_policy("provider", SERVER) == ROWS[shape]

        gateway.start({SERVER: _server(LATER, FILE_TOOLS)})

        _assert_exactly_the_files_policy()
        assert gateway.store.get_policy("provider", SERVER) == ROWS[shape], "the row is kept for a peer"

    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_a_reload_that_replaces_it_gives_it_exactly_its_files_policy(self, gateway: _Gateway, shape: str) -> None:
        """The id stays in the file, so the reload updates it and forgets no row."""
        gateway.start({SERVER: _server(EARLIER, EARLIER_TOOLS.get(shape))})
        gateway.set_over_rest(ROWS[shape])

        result = gateway.reload({SERVER: _server(LATER, FILE_TOOLS)})

        assert result["mcp_servers_updated"] == [SERVER]
        _assert_exactly_the_files_policy()

    def test_a_row_set_over_rest_and_a_restart_after_the_server_left_the_file(self, gateway: _Gateway) -> None:
        """The reported sequence: REST write, the server dropped while stopped, the id reused."""
        gateway.start({SERVER: _server(EARLIER, {"approval_list": ["subtract"]})})
        gateway.deny_over_rest("divide")
        gateway.start({})
        gateway.start({SERVER: _server(LATER, FILE_TOOLS)})

        _assert_exactly_the_files_policy()

    def test_a_peers_row_for_its_own_server_is_not_applied_here(self, gateway: _Gateway) -> None:
        """A replica whose file still declares the earlier server writes a row; this one runs the later server."""
        from mcp_hangar.auth.policy_projection import ToolAccessPolicyProjection, server_stamp

        gateway.start({SERVER: _server(LATER, FILE_TOOLS)})
        earlier = server_stamp(SimpleNamespace(upstream_identity=lambda: f"stdio:python:{'0' * 16}"))
        gateway.store.set_policy("provider", SERVER, ROWS["broader"], server_stamp=earlier)

        ToolAccessPolicyProjection(gateway.store, instance_id="here").handle(
            ToolAccessPolicySet(scope="provider", target_id=SERVER, allow_list=["*"], deny_list=[], set_by="peer")
        )

        _assert_exactly_the_files_policy()


class TestARowWrittenBeforeTheStamp:
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_it_never_lifts_a_deny_or_approval_pattern_the_file_declares(self, gateway: _Gateway, shape: str) -> None:
        gateway.store.set_policy("provider", SERVER, ROWS[shape])

        gateway.start({SERVER: _server(LATER, FILE_TOOLS)})

        policy = _in_force()
        assert policy is not None
        assert not policy.is_tool_allowed("internal_audit")
        assert policy.requires_approval("refund_payment")
        if shape in ("narrower", "own_approval_list"):
            assert not policy.is_tool_allowed("add"), "a narrower row still narrows"

    def test_it_applies_as_before_where_the_file_declares_no_policy(self, gateway: _Gateway) -> None:
        gateway.store.set_policy("provider", SERVER, ROWS["narrower"])

        gateway.start({SERVER: _server(LATER)})

        assert _in_force() == ROWS["narrower"]


class TestTheSameServerKeepsItsRestPolicy:
    def test_across_a_restart_and_a_reload(self, gateway: _Gateway) -> None:
        """#915 and #1430: a REST policy goes over the file's for the server it was set for."""
        declared = _server(LATER, FILE_TOOLS)
        gateway.start({SERVER: declared})
        gateway.deny_over_rest("add")

        for step in ("restart", "reload"):
            if step == "restart":
                gateway.start({SERVER: declared})
            else:
                gateway.reload({SERVER: declared})
            policy = _in_force()
            assert policy is not None
            assert policy.deny_list == ("add",), step
            assert policy.requires_approval("refund_payment"), f"{step} dropped the file's consent gate"

    def test_a_broader_rest_policy_still_goes_over_the_file(self, gateway: _Gateway) -> None:
        declared = _server(LATER, FILE_TOOLS)
        gateway.start({SERVER: declared})
        gateway.set_over_rest(ROWS["broader"])

        gateway.start({SERVER: declared})

        policy = _in_force()
        assert policy is not None
        assert (policy.allow_list, policy.deny_list) == (("*",), ()), "the file's deny list is replaced, as before"
        assert policy.approval_list == ("refund_*",), "a row with no approval list keeps the file's gate (#915)"


class TestAServerTheFileDoesNotDeclare:
    def test_keeps_its_rest_policy_when_its_upstream_changes(self, gateway: _Gateway) -> None:
        """Only a server the file declares is checked: there the file supplies the policy, here nothing would."""
        gateway.start({})
        gateway.run_over_the_api(EARLIER)
        gateway.deny_over_rest("add")
        gateway.run_over_the_api(LATER)

        gateway.reload({})
        assert _in_force() == ToolAccessPolicy(deny_list=("add",)), "the reload dropped the REST deny list"

        gateway.start({})
        gateway.run_over_the_api(LATER)
        _replay_tap_policies(gateway.store)
        assert _in_force() == ToolAccessPolicy(deny_list=("add",)), "the restart dropped the REST deny list"
