"""A server created over REST is not governed by the stored row of an earlier server under its id (#2237).

On storage replicas share, no replica deletes a removed server's stored
tool-access row: a peer whose file still declares the server replays it. The
row is marked as an earlier server's when a new server is created over REST
under the id, and the replay then leaves the new server without it. The peer
keeps applying it, and a later write of the policy, by an older release too,
voids the marker.

Through the real create, delete, unload, reload and policy handlers, the fleet
projection and the replay. On SQLite always, and on PostgreSQL when
``HANGAR_TEST_POSTGRES_DSN`` names one. Two replicas are two resolvers and two
fleets over one policy store and one configuration store. The black-box run,
with a published release next to this one, is in `tests/live`.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import yaml

from mcp_hangar.application.commands import ReloadConfigurationCommand
from mcp_hangar.application.commands.crud_commands import CreateMcpServerCommand, DeleteMcpServerCommand
from mcp_hangar.application.commands.crud_handlers import CreateMcpServerHandler, DeleteMcpServerHandler
from mcp_hangar.application.commands.reload_handler import ReloadConfigurationHandler
from mcp_hangar.application.event_handlers.fleet_projection import FleetProjection
from mcp_hangar.auth.bootstrap import _replay_tap_policies
from mcp_hangar.auth.commands.commands import SetToolAccessPolicyCommand
from mcp_hangar.auth.commands.handlers import SetToolAccessPolicyHandler
from mcp_hangar.auth.infrastructure.sqlite_tap_store import SQLiteToolAccessPolicyStore
from mcp_hangar.auth.policy_projection import ToolAccessPolicyProjection
from mcp_hangar.domain.events import McpServerDeregistered, McpServerRegistered, ToolAccessPolicySet
from mcp_hangar.domain.model import McpServer
from mcp_hangar.domain.services import tool_access_resolver as resolver_module
from mcp_hangar.domain.services.fleet_snapshot import server_from_snapshot
from mcp_hangar.domain.services.tool_access_resolver import (
    ToolAccessResolver,
    get_tool_access_resolver,
    reset_tool_access_resolver,
)
from mcp_hangar.domain.value_objects import ToolAccessPolicy
from mcp_hangar.domain.value_objects.provenance import Provenance
from mcp_hangar.infrastructure.async_bridge import BackgroundLoop
from mcp_hangar.infrastructure.persistence.config_repository import InMemoryMcpServerConfigRepository
from mcp_hangar.infrastructure.persistence.fleet_writer import RepositoryFleetWriter
from mcp_hangar.infrastructure.persistence.log_buffer import remove_log_buffer
from mcp_hangar.infrastructure.runtime_store import LoadMetadata
from mcp_hangar.server import config as server_config
from mcp_hangar.server.bootstrap import composition
from mcp_hangar.server.config import ServerConfigLoader, StoredServerPolicies, declared_in_config, load_configuration
from mcp_hangar.server.context import get_context
from mcp_hangar.server.state import GROUPS, get_runtime, get_runtime_mcp_servers
from tests.integration.test_a_stored_row_does_not_govern_a_later_server import DSN, _postgres, _sqlite

SERVER = "reused"
COMMAND = ["python", "-c", "pass"]
OTHER_COMMAND = ["python", "-c", "pass", "other"]
DENIED = ToolAccessPolicy(deny_list=("add",))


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


def _file(command: list[str] | None) -> dict[str, Any]:
    return {} if command is None else {SERVER: {"mode": "subprocess", "command": command}}


class _Replica:
    """One gateway of a fleet: its file, over the stores the fleet shares.

    The process holds one fleet and one resolver, so a replica is whichever was
    started last; `beside` runs a step as another one with a resolver of its own.
    """

    def __init__(self, tmp_path: Path, store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.path = tmp_path / "config.yaml"
        self.store = store
        self.configs = InMemoryMcpServerConfigRepository()
        self.writer: RepositoryFleetWriter | None = RepositoryFleetWriter(self.configs)
        self._loops = [self.writer._loop]
        self.monkeypatch = monkeypatch
        self.share()
        monkeypatch.setattr(get_context(), "auth_components", SimpleNamespace(tap_store=store))
        # Peers read the store: no removal deletes a row.
        coordination = importlib.import_module("mcp_hangar.server.bootstrap.coordination")
        monkeypatch.setattr(coordination, "get_lease_keeper", lambda: object())

    def share(self, *, configs: bool = True) -> None:
        backend = SimpleNamespace(tool_access_policy_store=lambda: self.store) if configs else None
        self.monkeypatch.setattr(composition, "get_persistence_backend", lambda: backend)
        if not configs:
            self.writer = None

    def runner(self) -> BackgroundLoop:
        self._loops.append(BackgroundLoop())
        return self._loops[-1]

    def stop(self) -> None:
        for loop in self._loops:
            loop.close()

    def start(self, command: list[str] | None = None) -> None:
        """A process start: the file, the recorded fleet, then the stored policies."""
        _reset()
        self._write(command)
        load_configuration(str(self.path))
        repository = get_runtime().repository
        recorded = self.writer.read(SERVER) if self.writer is not None else None
        if recorded is not None and not repository.exists(SERVER):
            repository.add(SERVER, server_from_snapshot(recorded[0]))
        _replay_tap_policies(self.store)

    def reload(self, command: list[str] | None = None) -> None:
        self._write(command)
        ReloadConfigurationHandler(
            get_runtime().repository, Mock(), str(self.path), config_loader=ServerConfigLoader(), groups=GROUPS
        ).handle(ReloadConfigurationCommand(requested_by="test"))

    def create(self, command: list[str] = COMMAND, provenance: Provenance = Provenance.HUMAN) -> None:
        CreateMcpServerHandler(
            get_runtime().repository,
            MagicMock(),
            fleet_writer=self.writer,
            declared_in_config=declared_in_config,
            stored_policies=StoredServerPolicies(),
        ).handle(
            CreateMcpServerCommand(mcp_server_id=SERVER, mode="subprocess", command=command, provenance=provenance)
        )

    def delete(self, provenance: Provenance = Provenance.HUMAN) -> None:
        DeleteMcpServerHandler(
            get_runtime().repository,
            MagicMock(),
            fleet_writer=self.writer,
            declared_in_config=declared_in_config,
            stored_policies=StoredServerPolicies(),
        ).handle(DeleteMcpServerCommand(mcp_server_id=SERVER, provenance=provenance))

    def deny(self, *tools: str) -> None:
        SetToolAccessPolicyHandler(tap_store=self.store, event_bus=Mock()).handle(
            SetToolAccessPolicyCommand(scope="provider", target_id=SERVER, allow_list=[], deny_list=list(tools))
        )

    def _write(self, command: list[str] | None) -> None:
        self.path.write_text(yaml.safe_dump({"mcp_servers": _file(command)}, sort_keys=False))


def _reset() -> None:
    reset_tool_access_resolver()
    server_config._BUILT_FROM.clear()
    GROUPS.clear()
    remove_log_buffer(SERVER)
    if get_runtime().repository.exists(SERVER):
        get_runtime().repository.remove(SERVER)
    if get_runtime_mcp_servers().exists(SERVER):
        get_runtime_mcp_servers().remove(SERVER)


@pytest.fixture
def replica(tmp_path: Path, store: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Replica]:
    _reset()
    started = _Replica(tmp_path, store, monkeypatch)
    yield started
    started.stop()
    _reset()


def _in_force() -> ToolAccessPolicy | None:
    return get_tool_access_resolver().get_configured_policy("provider", SERVER)


def _written_by_an_older_release(store: Any, *tools: str) -> None:
    """The upsert 2.42.0 runs, which knows no marker column."""
    values = ("provider", SERVER, "[]", json.dumps(list(tools)), "[]", 300, "dashboard", "upstream:any")
    columns = (
        "scope, target_id, allow_list, deny_list, approval_list, approval_timeout_seconds, approval_channel, "
        "server_stamp, updated_at"
    )
    updates = ", ".join(f"{name} = excluded.{name}" for name in columns.split(", ")[2:])
    if isinstance(store, SQLiteToolAccessPolicyStore):
        # Its clock has whole seconds; an older release writes later than the marker was set.
        connection = store._get_connection()
        connection.execute(
            f"INSERT INTO tool_access_policies ({columns})"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now', '+2 seconds'))"
            f" ON CONFLICT(scope, target_id) DO UPDATE SET {updates}",
            values,
        )
        connection.commit()
        return
    with store._connections.get_connection() as connection, connection.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO tool_access_policies ({columns}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())"
            f" ON CONFLICT (scope, target_id) DO UPDATE SET {updates}",
            values,
        )
        connection.commit()


class TestAServerCreatedAgain:
    @pytest.mark.parametrize("command", [COMMAND, OTHER_COMMAND], ids=["same-upstream", "another-upstream"])
    @pytest.mark.parametrize("removed_by", ["file", "delete"])
    def test_has_no_policy_of_the_earlier_one(self, replica: _Replica, removed_by: str, command: list[str]) -> None:
        """Removed everywhere, restarted, created again: at once, after a reload and after a restart."""
        if removed_by == "file":
            replica.start(COMMAND)
            replica.deny("add")
            replica.reload(None)
        else:
            replica.start()
            replica.create()
            replica.deny("add")
            replica.delete()
        replica.start()

        replica.create(command)
        assert _in_force() is None, "at once"
        replica.reload()
        assert _in_force() is None, "after a reload"
        replica.start()
        assert _in_force() is None, "after a restart"
        assert replica.store.get_policy("provider", SERVER) == DENIED, "the row is a peer's to replay"

    def test_keeps_a_policy_set_for_it(self, replica: _Replica) -> None:
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()
        replica.create()

        replica.deny("divide")

        for step in (replica.reload, replica.start):
            step()
            assert _in_force() == ToolAccessPolicy(deny_list=("divide",))

    def test_on_a_store_that_does_not_hold_the_fleet_a_reload_keeps_it_out(self, replica: _Replica) -> None:
        """`auth.storage` shared, the fleet in memory: another replica may run its own server under the id."""
        replica.share(configs=False)
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()

        replica.create()
        assert _in_force() is None
        replica.reload()

        assert _in_force() is None
        replica.deny("divide")
        replica.reload()
        assert _in_force() == ToolAccessPolicy(deny_list=("divide",))
        replica.deny("add")
        replica.start()
        assert _in_force() == DENIED, "no marker: the peer's server keeps the policy"


class TestAServerLoadedAgain:
    def _load(self) -> None:
        server = McpServer(mcp_server_id=SERVER, mode="subprocess", command=COMMAND)
        metadata = LoadMetadata(loaded_at=datetime.now(), loaded_by=None, source="registry:x", verified=True)
        get_runtime_mcp_servers().add(server, metadata)
        StoredServerPolicies().hot_loaded(SERVER)

    def test_has_no_policy_of_the_earlier_one_and_marks_no_shared_row(self, replica: _Replica) -> None:
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()

        self._load()
        assert _in_force() is None
        replica.reload()
        assert _in_force() is None

        replica.deny("divide")
        replica.reload()
        assert _in_force() == ToolAccessPolicy(deny_list=("divide",))


class TestAPeer:
    def test_whose_file_declares_the_server_keeps_the_policy(self, replica: _Replica) -> None:
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()
        replica.create(OTHER_COMMAND)

        replica.start(COMMAND)
        assert _in_force() == DENIED, "after its restart"
        replica.reload(COMMAND)
        assert _in_force() == DENIED, "after its reload"
        ToolAccessPolicyProjection(replica.store, instance_id="here").handle(
            ToolAccessPolicySet(scope="provider", target_id=SERVER, allow_list=[], deny_list=["add"], set_by="peer")
        )
        assert _in_force() == DENIED, "after a peer's event"

    def test_that_learns_of_the_new_server_drops_the_earlier_ones_policy(
        self, replica: _Replica, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No restart: the deregistration and the registration arrive from the log."""
        replica.start()
        replica.create()
        replica.deny("add")
        repository = get_runtime().repository
        held = repository.get(SERVER)
        peer = ToolAccessResolver()
        peer.set_stored_policy("provider", SERVER, DENIED)
        projection = FleetProjection(
            repository,
            replica.configs,
            replica.runner(),
            declared_in_config=declared_in_config,
            stored_policies=StoredServerPolicies(),
        )
        replica.delete()
        replica.create(OTHER_COMMAND)
        repository.remove(SERVER)
        repository.add(SERVER, held)

        monkeypatch.setattr(resolver_module, "_resolver", peer)
        projection.handle(McpServerDeregistered(mcp_server_id=SERVER, source="api"))
        projection.handle(McpServerRegistered(mcp_server_id=SERVER, source="api", mode="subprocess"))

        assert repository.exists(SERVER)
        assert _in_force() is None

    def test_that_takes_the_new_server_over_in_its_file_applies_the_row_by_its_upstream(
        self, replica: _Replica
    ) -> None:
        """The rule of #2331 for a declared server; the marker is for the others."""
        replica.start()
        replica.create()
        replica.deny("add")

        replica.start(COMMAND)

        assert _in_force() == DENIED


class TestAnOlderReleaseBesideThisOne:
    def test_a_policy_it_writes_for_the_new_server_applies_here(self, replica: _Replica) -> None:
        """It leaves the marker column as it was, and its write must still not be skipped."""
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()
        replica.create()
        assert _in_force() is None

        _written_by_an_older_release(replica.store, "divide")

        for step in (replica.reload, replica.start):
            step()
            policy = _in_force()
            assert policy is not None and policy.deny_list == ("divide",)


class TestWhatNeverLoosens:
    def test_a_policy_set_before_its_server_exists_governs_it(self, replica: _Replica) -> None:
        """It carries no stamp, as a row from before the stamp does not, so neither is taken for an earlier server's."""
        replica.start()
        replica.deny("add")

        replica.create()

        assert _in_force() == DENIED
        for step in (replica.reload, replica.start):
            step()
            assert _in_force() == DENIED

    def test_a_refused_create_leaves_the_running_servers_policy(self, replica: _Replica) -> None:
        replica.start()
        replica.create()
        replica.deny("add")
        get_runtime().repository.remove(SERVER)  # a replica that has not heard of the server yet

        with pytest.raises(Exception, match="already exists"):
            replica.create(OTHER_COMMAND)

        replica.start()
        assert _in_force() == DENIED

    def test_a_server_discovery_registers_again_keeps_its_policy(self, replica: _Replica) -> None:
        replica.start()
        replica.create(provenance=Provenance.DISCOVERY)
        replica.deny("add")
        replica.delete(provenance=Provenance.DISCOVERY)

        replica.create(OTHER_COMMAND, provenance=Provenance.DISCOVERY)

        replica.start()
        assert _in_force() == DENIED

    def test_a_store_that_cannot_be_marked_keeps_the_policy(
        self, replica: _Replica, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        replica.start(COMMAND)
        replica.deny("add")
        replica.start()
        monkeypatch.setattr(replica.store, "supersede_policy", Mock(side_effect=RuntimeError("down")), raising=False)

        replica.create()

        assert get_runtime().repository.exists(SERVER)
        assert _in_force() == DENIED


class TestATableFromBeforeTheMarker:
    def test_gains_the_column_and_keeps_its_rows(self, replica: _Replica) -> None:
        """2.42.0's table: its rows apply as they did, and can be marked."""
        replica.start(COMMAND)
        replica.deny("add")
        store = replica.store
        drop = "ALTER TABLE tool_access_policies DROP COLUMN superseded_at"
        if isinstance(store, SQLiteToolAccessPolicyStore):
            store._get_connection().execute(drop)
            store._init_schema()
        else:
            with store._connections.get_connection() as connection, connection.cursor() as cursor:
                cursor.execute(drop)
                connection.commit()
            store.initialize()

        replica.start(COMMAND)
        assert _in_force() == DENIED
        replica.start()
        assert not store.is_superseded("provider", SERVER)
        replica.create()
        assert store.is_superseded("provider", SERVER)
        assert _in_force() is None
