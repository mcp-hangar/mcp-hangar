"""A stored group or member tool-access row does not govern a later group or member under its id (#2337).

The REST endpoint stores a group's policy under the group id and a member's
under ``group_id:member_id``. The replay at startup and at reload put every row
over the policies the file declares, so a group or member the file declared
under an id an earlier one had used was governed by the earlier one's row, with
the file's deny or approval patterns gone. #2331 fixed this for a server's row.

- A member row now carries the member's server (its upstream), as a server's
  row does, and is applied only to that server. A row written before the stamp
  may only narrow what the file declares.
- A group has no upstream, so a group row may only narrow what the file
  declares for a group it declares, wherever and whenever it was written.

Through the real `SetToolAccessPolicyHandler`, `DeleteGroupHandler`,
`RemoveGroupMemberHandler`, `ReloadConfigurationHandler`, `ServerConfigLoader`,
`_replay_tap_policies` and `ToolAccessPolicyProjection`. On SQLite always, and
on PostgreSQL when ``HANGAR_TEST_POSTGRES_DSN`` names one (the `live` CI job
has it). The black-box run over streamable HTTP is in `tests/live`.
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
from mcp_hangar.application.commands.crud_commands import (
    AddGroupMemberCommand,
    CreateGroupCommand,
    DeleteGroupCommand,
    RemoveGroupMemberCommand,
)
from mcp_hangar.application.commands.crud_handlers import (
    AddGroupMemberHandler,
    CreateGroupHandler,
    DeleteGroupHandler,
    RemoveGroupMemberHandler,
)
from mcp_hangar.application.commands.reload_handler import ReloadConfigurationHandler
from mcp_hangar.auth import policy_projection
from mcp_hangar.auth.bootstrap import _replay_tap_policies
from mcp_hangar.auth.commands.commands import ClearToolAccessPolicyCommand, SetToolAccessPolicyCommand
from mcp_hangar.auth.commands.handlers import ClearToolAccessPolicyHandler, SetToolAccessPolicyHandler
from mcp_hangar.auth.infrastructure.sqlite_tap_store import SQLiteToolAccessPolicyStore
from mcp_hangar.domain.events import ToolAccessPolicySet
from mcp_hangar.domain.services.tool_access_resolver import get_tool_access_resolver, reset_tool_access_resolver
from mcp_hangar.domain.value_objects import ToolAccessPolicy
from mcp_hangar.infrastructure.persistence.log_buffer import remove_log_buffer
from mcp_hangar.server import config as server_config
from mcp_hangar.server.config import ServerConfigLoader, load_configuration
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS, get_runtime

DSN = os.environ.get("HANGAR_TEST_POSTGRES_DSN", "")
GROUP = "pool"
MEMBER = "worker"
MEMBER_TARGET = f"{GROUP}:{MEMBER}"
#: Two upstreams: the earlier member server and the later one the file declares under the same id.
EARLIER = ["python", "-c", "pass"]
LATER = ["python", "-c", "pass", "later"]
#: The later group's or member's own policy.
FILE_TOOLS = {"deny_list": ["internal_*"], "approval_list": ["refund_*"]}

#: The shapes a row of the earlier group or member can have, as written to the store.
ROWS = {
    "narrower": ToolAccessPolicy(deny_list=("internal_*", "add")),
    "broader": ToolAccessPolicy(allow_list=("*",)),
    "unrestricted": ToolAccessPolicy(),
    "own_approval_list": ToolAccessPolicy(deny_list=("add",), approval_list=("other_*",)),
}
#: The earlier file, which gives a row set over REST its approval list.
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
    server_config._DECLARED_GROUPS.clear()
    repository = get_runtime().repository
    for mcp_server_id in (MEMBER, GROUP):
        remove_log_buffer(mcp_server_id)
        if repository.exists(mcp_server_id):
            repository.remove(mcp_server_id)
    GROUPS.clear()


def _server(command: list[str]) -> dict[str, Any]:
    """A server that is never started: reload only builds, stops and replaces it."""
    return {"mode": "subprocess", "command": command}


def _file(
    command: list[str],
    *,
    group_tools: dict[str, Any] | None = None,
    member_tools: dict[str, Any] | None = None,
    inline: bool = False,
) -> dict[str, Any]:
    """The group with its one member: a top-level server the member names, or a member defined inline."""
    member: dict[str, Any] = {"id": MEMBER, **(_server(command) if inline else {})}
    if member_tools:
        member["tools"] = member_tools
    group: dict[str, Any] = {"mode": "group", "auto_start": False, "members": [member]}
    if group_tools:
        group["tools"] = group_tools
    return {GROUP: group} if inline else {MEMBER: _server(command), GROUP: group}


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

    def set_over_rest(self, scope: str, target_id: str, policy: ToolAccessPolicy) -> None:
        """What `POST /api/auth/policies/<scope>/<id>` does; the approval list comes from the file."""
        SetToolAccessPolicyHandler(tap_store=self.store, event_bus=Mock()).handle(
            SetToolAccessPolicyCommand(
                scope=scope,
                target_id=target_id,
                allow_list=list(policy.allow_list),
                deny_list=list(policy.deny_list),
            )
        )

    def _write(self, servers: dict[str, Any]) -> None:
        self.path.write_text(yaml.safe_dump({"mcp_servers": servers}, sort_keys=False))


@pytest.fixture
def gateway(tmp_path: Path, store: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Gateway]:
    _reset()
    yield _Gateway(tmp_path, store, monkeypatch)
    _reset()


def _in_force(scope: str) -> ToolAccessPolicy | None:
    return get_tool_access_resolver().get_configured_policy(scope, MEMBER_TARGET if scope == "member" else GROUP)


def _assert_exactly_the_files_policy(scope: str) -> None:
    policy = _in_force(scope)
    assert policy is not None, f"the later {scope} runs with no policy"
    assert policy.deny_list == ("internal_*",)
    assert policy.approval_list == ("refund_*",)
    assert policy.allow_list == ()


def _assert_keeps_the_files_patterns(scope: str) -> ToolAccessPolicy:
    policy = _in_force(scope)
    assert policy is not None, f"the {scope} runs with no policy"
    assert not policy.is_tool_allowed("internal_audit"), "the file's deny pattern was lifted"
    assert policy.requires_approval("refund_payment"), "the file's approval pattern was lifted"
    return policy


class TestALaterMemberUnderTheId:
    """A member row is bound to the member's server, as a server's row is (#2331)."""

    @pytest.mark.parametrize("inline", [False, True], ids=["top_level", "inline"])
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_a_restart_gives_it_exactly_its_files_policy(self, gateway: _Gateway, shape: str, inline: bool) -> None:
        gateway.start(_file(EARLIER, member_tools=EARLIER_TOOLS.get(shape), inline=inline))
        gateway.set_over_rest("member", MEMBER_TARGET, ROWS[shape])
        assert gateway.store.get_policy("member", MEMBER_TARGET) == ROWS[shape]

        gateway.start(_file(LATER, member_tools=FILE_TOOLS, inline=inline))

        _assert_exactly_the_files_policy("member")
        assert gateway.store.get_policy("member", MEMBER_TARGET) == ROWS[shape], "the row is kept for a peer"

    @pytest.mark.parametrize("inline", [False, True], ids=["top_level", "inline"])
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_a_reload_that_replaces_it_gives_it_exactly_its_files_policy(
        self, gateway: _Gateway, shape: str, inline: bool
    ) -> None:
        gateway.start(_file(EARLIER, member_tools=EARLIER_TOOLS.get(shape), inline=inline))
        gateway.set_over_rest("member", MEMBER_TARGET, ROWS[shape])

        gateway.reload(_file(LATER, member_tools=FILE_TOOLS, inline=inline))

        _assert_exactly_the_files_policy("member")

    def test_a_row_set_over_rest_then_the_member_removed_and_the_id_reused(self, gateway: _Gateway) -> None:
        """REST write, the member removed through the group API, a later member under the id."""
        gateway.start(_file(EARLIER))
        gateway.set_over_rest("member", MEMBER_TARGET, ROWS["broader"])
        RemoveGroupMemberHandler(GROUPS, Mock()).handle(RemoveGroupMemberCommand(GROUP, MEMBER))

        gateway.start(_file(LATER, member_tools=FILE_TOOLS))

        _assert_exactly_the_files_policy("member")

    def test_a_peers_row_for_its_own_member_is_not_applied_here(self, gateway: _Gateway) -> None:
        """A replica whose file still declares the earlier member writes a row; this one runs the later one."""
        from mcp_hangar.auth.policy_projection import ToolAccessPolicyProjection, server_stamp

        gateway.start(_file(LATER, member_tools=FILE_TOOLS))
        earlier = server_stamp(SimpleNamespace(upstream_identity=lambda: f"stdio:python:{'0' * 16}"))
        gateway.store.set_policy("member", MEMBER_TARGET, ROWS["broader"], server_stamp=earlier)

        ToolAccessPolicyProjection(gateway.store, instance_id="here").handle(
            ToolAccessPolicySet(scope="member", target_id=MEMBER_TARGET, allow_list=["*"], deny_list=[], set_by="peer")
        )

        _assert_exactly_the_files_policy("member")


class TestAMemberRowWrittenBeforeTheStamp:
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_it_never_lifts_a_deny_or_approval_pattern_the_file_declares(self, gateway: _Gateway, shape: str) -> None:
        gateway.store.set_policy("member", MEMBER_TARGET, ROWS[shape])

        gateway.start(_file(LATER, member_tools=FILE_TOOLS))

        policy = _assert_keeps_the_files_patterns("member")
        if shape in ("narrower", "own_approval_list"):
            assert not policy.is_tool_allowed("add"), "a narrower row still narrows"


class TestTheSameMemberKeepsItsRestPolicy:
    def test_a_broader_rest_policy_goes_over_the_file_across_a_restart_and_a_reload(self, gateway: _Gateway) -> None:
        declared = _file(LATER, member_tools=FILE_TOOLS)
        gateway.start(declared)
        gateway.set_over_rest("member", MEMBER_TARGET, ROWS["broader"])

        for step in ("restart", "reload"):
            if step == "restart":
                gateway.start(declared)
            else:
                gateway.reload(declared)
            policy = _in_force("member")
            assert policy is not None
            assert (policy.allow_list, policy.deny_list) == (("*",), ()), step
            assert policy.approval_list == ("refund_*",), f"{step} dropped the file's consent gate (#915)"


class TestAGroupRow:
    """A group has no upstream to bind a row to: on a group the file declares, a row only narrows."""

    @pytest.mark.parametrize("step", ["restart", "reload"])
    @pytest.mark.parametrize("shape", sorted(ROWS))
    def test_it_never_lifts_a_deny_or_approval_pattern_the_file_declares(
        self, gateway: _Gateway, shape: str, step: str
    ) -> None:
        """Written for an earlier group under the id, or for this one: neither may widen the file's."""
        gateway.start(_file(EARLIER, group_tools=EARLIER_TOOLS.get(shape)))
        gateway.set_over_rest("group", GROUP, ROWS[shape])

        later = _file(LATER, group_tools=FILE_TOOLS)
        if step == "restart":
            gateway.start(later)
        else:
            gateway.reload(later)

        policy = _assert_keeps_the_files_patterns("group")
        assert policy.is_tool_allowed("add") is (shape not in ("narrower", "own_approval_list"))
        assert gateway.store.get_policy("group", GROUP) == ROWS[shape], "the row is kept for a peer"

    def test_a_row_set_over_rest_then_the_group_deleted_and_the_id_reused(self, gateway: _Gateway) -> None:
        """A group made and policed over REST, deleted, and a group the file declares under the id."""
        gateway.start({MEMBER: _server(EARLIER)})
        CreateGroupHandler(GROUPS, Mock()).handle(CreateGroupCommand(group_id=GROUP))
        AddGroupMemberHandler(get_runtime().repository, GROUPS, Mock()).handle(
            AddGroupMemberCommand(group_id=GROUP, mcp_server_id=MEMBER)
        )
        gateway.set_over_rest("group", GROUP, ROWS["broader"])
        DeleteGroupHandler(GROUPS, Mock()).handle(DeleteGroupCommand(group_id=GROUP))

        gateway.start(_file(LATER, group_tools=FILE_TOOLS))

        assert _assert_keeps_the_files_patterns("group").is_tool_allowed("add")

    def test_the_replica_that_takes_the_write_enforces_what_a_restart_does(self, gateway: _Gateway) -> None:
        """The write, its peers and the next restart apply the row by one rule, so they agree."""
        declared = _file(LATER, group_tools=FILE_TOOLS)
        gateway.start(declared)
        gateway.set_over_rest("group", GROUP, ROWS["broader"])

        tools = ("add", "internal_audit", "refund_payment", "other_report")
        written = _assert_keeps_the_files_patterns("group")
        gateway.start(declared)
        restarted = _assert_keeps_the_files_patterns("group")

        for tool in tools:
            assert restarted.is_tool_allowed(tool) is written.is_tool_allowed(tool), tool
            assert restarted.requires_approval(tool) is written.requires_approval(tool), tool

    def test_a_second_write_and_a_clear_on_the_replica_that_took_the_first(self, gateway: _Gateway) -> None:
        """The second write starts from the merged policy in force; the clear gives back exactly the file's."""
        declared = _file(LATER, group_tools=FILE_TOOLS)
        gateway.start(declared)
        gateway.set_over_rest("group", GROUP, ROWS["broader"])
        gateway.set_over_rest("group", GROUP, ToolAccessPolicy(deny_list=("add",)))

        tools = ("add", "internal_audit", "refund_payment", "other_report")
        written = _assert_keeps_the_files_patterns("group")
        assert not written.is_tool_allowed("add"), "the second write did not narrow"
        gateway.start(declared)
        restarted = _assert_keeps_the_files_patterns("group")
        for tool in tools:
            assert restarted.is_tool_allowed(tool) is written.is_tool_allowed(tool), tool
            assert restarted.requires_approval(tool) is written.requires_approval(tool), tool

        ClearToolAccessPolicyHandler(tap_store=gateway.store, event_bus=Mock()).handle(
            ClearToolAccessPolicyCommand(scope="group", target_id=GROUP)
        )
        _assert_exactly_the_files_policy("group")
        assert gateway.store.get_policy("group", GROUP) is None

    def test_a_write_the_file_narrows_is_logged_with_what_it_kept(
        self, gateway: _Gateway, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        gateway.start(_file(LATER, group_tools={"allow_list": ["add", "refund_*"], **FILE_TOOLS}))
        log = Mock()
        monkeypatch.setattr(policy_projection, "logger", log)

        gateway.set_over_rest(
            "group", GROUP, ToolAccessPolicy(allow_list=("refund_*",), deny_list=("internal_*", "add"))
        )
        assert not log.warning.called, "a write that only narrows is not reported as narrowed"

        gateway.set_over_rest("group", GROUP, ToolAccessPolicy(allow_list=("*",)))
        ((event,), fields) = log.warning.call_args
        assert event == "tap_stored_group_policy_narrowed"
        assert fields["kept_patterns"] == ["internal_*"]
        assert fields["kept_allow_list"] is True

    def test_a_peers_row_only_narrows_here(self, gateway: _Gateway) -> None:
        from mcp_hangar.auth.policy_projection import ToolAccessPolicyProjection

        gateway.start(_file(LATER, group_tools=FILE_TOOLS))
        gateway.store.set_policy("group", GROUP, ROWS["broader"])

        ToolAccessPolicyProjection(gateway.store, instance_id="here").handle(
            ToolAccessPolicySet(scope="group", target_id=GROUP, allow_list=["*"], deny_list=[], set_by="peer")
        )

        _assert_keeps_the_files_patterns("group")

    def test_a_narrower_rest_policy_still_narrows_across_a_restart_and_a_reload(self, gateway: _Gateway) -> None:
        declared = _file(LATER, group_tools=FILE_TOOLS)
        gateway.start(declared)
        gateway.set_over_rest("group", GROUP, ToolAccessPolicy(deny_list=("add",)))

        for step in ("restart", "reload"):
            if step == "restart":
                gateway.start(declared)
            else:
                gateway.reload(declared)
            policy = _assert_keeps_the_files_patterns("group")
            assert not policy.is_tool_allowed("add"), f"{step} dropped the REST deny list"

    def test_it_applies_as_before_on_a_group_the_file_declares_no_policy_for(self, gateway: _Gateway) -> None:
        gateway.store.set_policy("group", GROUP, ROWS["narrower"])

        gateway.start(_file(LATER))

        assert _in_force("group") == ROWS["narrower"]

    def test_it_applies_as_before_on_a_group_the_file_does_not_declare(self, gateway: _Gateway) -> None:
        """A group made over REST: the file supplies no policy for it, so nothing would take the row's place."""
        gateway.start({MEMBER: _server(LATER)})
        CreateGroupHandler(GROUPS, Mock()).handle(CreateGroupCommand(group_id=GROUP))
        gateway.set_over_rest("group", GROUP, ROWS["broader"])

        gateway.reload({MEMBER: _server(LATER)})
        assert _in_force("group") == ROWS["broader"], "the reload dropped the REST policy"

        gateway.start({MEMBER: _server(LATER)})
        assert _in_force("group") == ROWS["broader"], "the restart dropped the REST policy"
