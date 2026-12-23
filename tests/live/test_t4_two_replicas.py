"""Tier 4 live verification: two gateways over one PostgreSQL (#1949, ADR-030 §7-§9).

The rows of ADR-030's acceptance table marked live, driven black-box: two real
`mcp-hangar serve --http` processes over one database, MCP servers over HTTPS
pinned by their keys, and calls made the way a client makes them. What a
replica holds is read over its API; what was recorded is read from the
database directly, so a replica cannot vouch for itself.

* T11: a key list or endpoint changed on A reaches B, whose copy is replaced
  without B publishing anything, and the removed key is refused on both.
* T11a: B's writes from a stale copy never bring a removed key back; a create
  on a replica that does not hold the server never overwrites it (#1954); a
  deleted key-pinned name comes back only with its `key_ref` and the
  permission.
* T23 and T24, the two-replica parts: the name record is seen by a second
  replica and a fresh one, and only one of two concurrent registrations of
  one `key_ref` succeeds.
* The forget racing a re-create, from the review of #1975.
* Group changes reach running replicas (#2172): a group, its member and its
  policy made on A hold on B with no restart, leave B again, and come back from
  the rows on a replica that starts later.
* A server or group the file took over and then dropped (#2171): a replica on
  the new file does not restore it, a peer on the old file keeps its policy,
  and a reload on the replica without the lease changes no shared row. A
  reload that declares it again starts it with that policy (#2332).
* A server created over the API under an earlier server's id starts without its
  stored tool access policy on every replica, and a replica whose file declares
  the id keeps it (#2237).
* Mixed-version sets: the published 2.31.0, and 2.42.0 for #2237, next to this
  checkout.

Opt-in twice: `MCP_HANGAR_LIVE_VERIFY=1`, and `HANGAR_TEST_POSTGRES_DSN` naming
a server the test may create databases on. Locally,

    docker run -d --name ha-pg -e POSTGRES_PASSWORD=hangar -e POSTGRES_USER=hangar \\
        -e POSTGRES_DB=hangar -p 55432:5432 docker.io/library/postgres:16-alpine
    HANGAR_TEST_POSTGRES_DSN='host=127.0.0.1 port=55432 user=hangar password=hangar dbname=hangar' \\
        MCP_HANGAR_LIVE_VERIFY=1 uv run pytest tests/live -m "live and t4"
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.live import _two_replicas as tr
from tests.live.conftest import running_hangar

pytestmark = [pytest.mark.live, pytest.mark.t4]

pytest.importorskip("psycopg2", reason="the postgres extra is not installed")

DSN = os.environ.get(tr.DSN_ENV, "")
if not DSN:
    pytest.skip(f"{tr.DSN_ENV} is not set", allow_module_level=True)

OP, DEV, ADMIN = "operator", "developer", "administrator"
_ROLES = {OP: "kubernetes-operator", DEV: "developer", ADMIN: "admin"}

# The release before the peer identity (ADR-030), for the mixed-version run.
_PUBLISHED = "2.31.0"
# The last release that does not mark an earlier server's stored policy (#2237).
_PUBLISHED_WITHOUT_THE_MARKER = "2.42.0"

_POLICY = {"tools": {"allow": ["echo"]}, "defaultAction": "Deny", "mode": "Enforce"}

_REFUSED = "UpstreamPeerKeyMismatchError"
_DENIED = "ToolAccessDeniedError"


@dataclass
class Fleet:
    """Two replicas over one database, two upstreams with a key each, and room for more replicas."""

    database: tr.Database
    workdir: Path
    config: str
    keys: dict[str, str]
    served: tr.TlsKey
    other: tr.TlsKey
    endpoints: dict[str, str]
    stack: ExitStack
    replicas: dict[str, tr.Replica] = field(default_factory=dict)

    def start(self, label: str, binary: str | None = None) -> tr.Replica:
        workdir = self.workdir / label
        workdir.mkdir()
        hangar = self.stack.enter_context(running_hangar(workdir, self.config, binary=binary))
        replica = tr.Replica(label=label, base_url=hangar.base_url, keys=self.keys)
        self.replicas[label] = replica
        return replica

    @property
    def a(self) -> tr.Replica:
        return self.replicas["a"]

    @property
    def b(self) -> tr.Replica:
        return self.replicas["b"]


@pytest.fixture(scope="module")
def fleet(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Fleet]:
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstreams on; the API refuses loopback endpoints")
    workdir = tmp_path_factory.mktemp("two_replicas")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        keys = tr.seed_keys(database, list(_ROLES))
        served, other = tr.make_key(workdir, "served", address), tr.make_key(workdir, "other", address)
        endpoints = {
            "served": stack.enter_context(tr.upstream(served, address, workdir)),
            "other": stack.enter_context(tr.upstream(other, address, workdir)),
            "plain": stack.enter_context(tr.upstream(None, address, workdir)),
        }
        fleet = Fleet(
            database=database,
            workdir=workdir,
            config=tr.replica_config(database, address, _ROLES),
            keys=keys,
            served=served,
            other=other,
            endpoints=endpoints,
            stack=stack,
        )
        fleet.start("a")
        fleet.start("b")
        yield fleet


def _held_by(replica: tr.Replica, server: str, state: str | None = None) -> Callable[[], bool | None]:
    """A probe: ``replica`` holds ``server`` (in ``state``, when given)."""

    def probe() -> bool | None:
        held = replica.state(OP, server)
        return True if held is not None and (state is None or held == state) else None

    return probe


def _gone_from(replica: tr.Replica, server: str) -> Callable[[], bool | None]:
    return lambda: True if replica.state(OP, server) is None else None


def _assert_served(result: dict[str, Any], where: str) -> None:
    assert result.get("success") is True, f"{where} did not serve the call: {result}"


def _assert_refused(result: dict[str, Any], where: str) -> None:
    assert result.get("success") is False and result.get("error_type") == _REFUSED, (
        f"{where} did not refuse the key: {result}"
    )


def _pinned(fleet: Fleet, prefix: str, pins: list[str]) -> tuple[str, str]:
    """A key-pinned server at the `served` upstream, created on A and held by B; its name and key_ref."""
    server, ref = tr.name(prefix), tr.name("ref")
    created = fleet.a.create(OP, tr.peer_key_server(server, fleet.endpoints["served"], ref, pins))
    assert created.status_code == 201, created.text
    tr.eventually(_held_by(fleet.b, server), f"B holds {server}")
    return server, ref


# --- T11 -------------------------------------------------------------------------


def test_t11_a_key_removed_on_one_replica_is_refused_on_both(fleet: Fleet) -> None:
    """T11: A removes a key; B replaces its copy without publishing, and both refuse the removed key."""
    a, b, served, other = fleet.a, fleet.b, fleet.served, fleet.other
    server, ref = _pinned(fleet, "t11-keys", [served.pin])
    _assert_served(a.call(DEV, server), "A")
    _assert_served(b.call(DEV, server), "B")

    # A rotation: add the next key, then remove the current one.
    assert a.update(OP, server, tr.key_list(ref, [served.pin, other.pin])).status_code == 200
    tr.eventually(_held_by(b, server, "cold"), "B replaces its copy after the first edit")
    # Both hold a verified connection on the key about to be removed.
    _assert_served(a.call(DEV, server), "A, on the widened list")
    _assert_served(b.call(DEV, server), "B, on the widened list")

    before = fleet.database.position()
    assert a.update(OP, server, tr.key_list(ref, [other.pin])).status_code == 200
    assert tr.recorded_pins(fleet.database.row(server)) == [other.pin]
    tr.eventually(_held_by(b, server, "cold"), "B replaces its copy with a cold one built from the row")
    assert fleet.database.events_produced_by(b.instance_id(OP), server, before) == [], (
        "B published while replacing its copy"
    )

    _assert_refused(b.call(DEV, server), "B")
    _assert_refused(a.call(DEV, server), "A, the replica that handled the update, with a pooled connection")


def test_t11_an_endpoint_moved_on_one_replica_is_refused_on_both(fleet: Fleet) -> None:
    """T11: A points the server at a peer with an unlisted key; both refuse it."""
    a, b = fleet.a, fleet.b
    server, _ref = _pinned(fleet, "t11-endpoint", [fleet.served.pin])
    _assert_served(b.call(DEV, server), "B")

    assert a.update(OP, server, {"endpoint": fleet.endpoints["other"]}).status_code == 200
    tr.eventually(_held_by(b, server, "cold"), "B replaces its copy")

    _assert_refused(b.call(DEV, server), "B")
    _assert_refused(a.call(DEV, server), "A")


# --- T11a ------------------------------------------------------------------------


def _stale_attempts(attempt: Callable[[], bool], what: str, tries: int = 4) -> None:
    """Run ``attempt`` until one ran against a stale replica.

    The tail delivers a peer's change within its 2 s interval, so a write sent
    right after the change nearly always meets the old copy. ``attempt``
    returns whether it did; its own assertions hold either way.
    """
    if not any(attempt() for _ in range(tries)):
        pytest.fail(f"B was never stale in {tries} tries: {what}")


def test_t11a_stale_writes_never_bring_a_removed_key_back(fleet: Fleet) -> None:
    """T11a: B's description, L7 and endpoint writes from a stale copy leave the removed key removed."""
    a, b, served, other = fleet.a, fleet.b, fleet.served, fleet.other

    def attempt() -> bool:
        server, ref = _pinned(fleet, "t11a-stale", [served.pin, other.pin])
        _assert_served(b.call(DEV, server), "B")

        assert a.update(OP, server, tr.key_list(ref, [other.pin])).status_code == 200
        stale = b.state(OP, server) == "ready"
        writes = [
            b.update(OP, server, {"description": "from a stale copy"}),
            b.request("PUT", f"/{server}/l7_policy", OP, _POLICY),
            b.update(OP, server, {"endpoint": fleet.endpoints["served"]}),
        ]
        for write in writes:
            assert write.status_code in (200, 409), f"{write.request.method} {write.request.url}: {write.text}"
            assert tr.recorded_pins(fleet.database.row(server)) == [other.pin], "a stale write restored the key"

        tr.eventually(_held_by(b, server, "cold"), "B replaces its copy")
        _assert_refused(b.call(DEV, server), "B")
        _assert_refused(a.call(DEV, server), "A")
        return stale

    _stale_attempts(attempt, "a key removal followed by B's writes")


def test_t11a_a_create_on_a_replica_that_does_not_hold_the_server_never_overwrites_it(fleet: Fleet) -> None:
    """#1954: B, not yet holding a plain server A created, cannot create it again over A's row."""
    a, b = fleet.a, fleet.b

    def attempt() -> bool:
        server = tr.name("t11a-create")
        body = {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["other"]}
        assert a.create(OP, {**body, "description": "from a"}).status_code == 201
        stale = b.state(OP, server) is None
        again = b.create(OP, {**body, "description": "from b"})
        assert again.status_code != 201, f"B overwrote the row: {again.text}"
        assert (fleet.database.row(server) or {}).get("description") == "from a"
        return stale

    _stale_attempts(attempt, "a create on A followed by one on B")


def test_t11a_t23_a_deleted_name_comes_back_only_with_its_key_ref_and_the_permission(fleet: Fleet) -> None:
    """T11a, T23: after a delete on A, B and a freshly started replica refuse every create but the right one."""
    a, b, served = fleet.a, fleet.b, fleet.served
    server, ref = _pinned(fleet, "t11a-delete", [served.pin])
    assert a.delete(OP, server).status_code == 200
    tr.eventually(_gone_from(b, server), "B drops the deleted server")
    assert fleet.database.recorded_key_ref(server) == ref, "the name lost its key after the delete"

    plain = {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["served"]}
    fresh = fleet.start("t23-fresh")
    for replica in (b, fresh):
        for principal, body in (
            (DEV, plain),
            (OP, plain),
            (OP, tr.peer_key_server(server, fleet.endpoints["served"], tr.name("ref"), [served.pin])),
            (DEV, tr.peer_key_server(server, fleet.endpoints["served"], ref, [served.pin])),
        ):
            refused = replica.create(principal, body)
            assert refused.status_code in (403, 409, 422), f"{replica.label}/{principal}: {refused.text}"
            assert fleet.database.row(server) is None, f"{replica.label}/{principal} recorded a row"

    created = b.create(OP, tr.peer_key_server(server, fleet.endpoints["served"], ref, [served.pin]))
    assert created.status_code == 201, created.text
    _assert_served(b.call(DEV, server), "B")


# --- T23 / T24 -------------------------------------------------------------------


def test_t23_a_developer_cannot_change_a_key_pinned_server_another_replica_created(fleet: Fleet) -> None:
    """T23: on B, a `developer` key cannot change the key list or endpoint of A's server, or delete it."""
    b = fleet.b
    server, ref = _pinned(fleet, "t23-developer", [fleet.served.pin])
    for response in (
        b.update(DEV, server, tr.key_list(ref, [fleet.served.pin, fleet.other.pin])),
        b.update(DEV, server, {"endpoint": fleet.endpoints["other"]}),
        b.delete(DEV, server),
    ):
        assert response.status_code == 403, f"{response.request.method} {response.request.url}: {response.text}"
    assert tr.recorded_pins(fleet.database.row(server)) == [fleet.served.pin]
    _assert_served(b.call(DEV, server), "B")


def test_t24_one_key_ref_registered_on_both_replicas_at_once_goes_to_one_server(fleet: Fleet) -> None:
    """T24: two replicas registering one `key_ref` for two names concurrently; exactly one succeeds."""
    for _ in range(10):
        ref = tr.name("ref")
        first, second = (
            tr.peer_key_server(tr.name("t24-race"), fleet.endpoints["served"], ref, [fleet.served.pin]) for _ in "ab"
        )
        statuses = [
            r.status_code for r in tr.at_once(partial(fleet.a.create, OP, first), partial(fleet.b.create, OP, second))
        ]
        assert sorted(statuses)[0] == 201 and sorted(statuses)[1] != 201, statuses
        holders = fleet.database.query("SELECT name FROM peer_key_names WHERE key_ref = %s", (ref,))
        assert len(holders) == 1, f"{ref} names {holders}"


def test_t24_a_list_sharing_no_key_is_refused_on_another_replica_unless_the_key_ref_changes(fleet: Fleet) -> None:
    """T24: on B, a list disjoint from the stored one is refused under the same `key_ref`, accepted under a new one."""
    b, served, other = fleet.b, fleet.served, fleet.other
    server, ref = _pinned(fleet, "t24-disjoint", [served.pin])

    refused = b.update(OP, server, tr.key_list(ref, [other.pin]))
    assert refused.status_code in (409, 422), refused.text
    assert tr.recorded_pins(fleet.database.row(server)) == [served.pin]

    lineage = tr.name("ref")
    assert b.update(OP, server, tr.key_list(lineage, [other.pin])).status_code == 200
    assert tr.recorded_pins(fleet.database.row(server)) == [other.pin]
    assert fleet.database.recorded_key_ref(server) == lineage


# --- forget racing a re-create (#1975 review) ------------------------------------


def test_a_forget_racing_a_re_create_never_leaves_a_live_key_pinned_row_unrecorded(fleet: Fleet) -> None:
    """A forget on A and a key-pinned re-create on B, at once: a recorded key-pinned row keeps its entry."""
    a, b, served = fleet.a, fleet.b, fleet.served
    for _ in range(15):
        server, ref = _pinned(fleet, "forget-race", [served.pin])
        assert a.delete(OP, server).status_code == 200
        tr.eventually(_gone_from(b, server), "B drops the deleted server")

        body = tr.peer_key_server(server, fleet.endpoints["served"], ref, [served.pin])
        forgot, created = tr.at_once(partial(a.forget, OP, server), partial(b.create, OP, body))
        statuses = {"forget": forgot.status_code, "create": created.status_code}

        if tr.recorded_pins(fleet.database.row(server)) is not None:
            assert fleet.database.recorded_key_ref(server) == ref, f"a live key-pinned row lost its entry: {statuses}"


# --- group changes reach running replicas (#2172) ---------------------------------


def _group(replica: tr.Replica, group: str) -> dict[str, Any] | None:
    got = replica.api("GET", f"/groups/{group}", ADMIN)
    return dict(got.json()) if got.status_code == 200 else None


def _member_ids(view: dict[str, Any] | None) -> set[str]:
    return {str(member["id"]) for member in (view or {}).get("members", [])}


def _denied_by_group_policy(replica: tr.Replica, server: str) -> Callable[[], bool | None]:
    def probe() -> bool | None:
        result = replica.call(DEV, server)
        return True if result.get("success") is False and result.get("error_type") == _DENIED else None

    return probe


def _served_again(replica: tr.Replica, server: str) -> Callable[[], bool | None]:
    return lambda: True if replica.call(DEV, server).get("success") is True else None


def test_group_changes_reach_a_running_replica_and_a_restart_reads_the_same_rows(fleet: Fleet) -> None:
    """A group, member and policy made on A hold on B unrestarted, and on a replica that starts later."""
    a, b, database = fleet.a, fleet.b, fleet.database
    server, group = tr.name("group-member"), tr.name("group")
    body = {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["plain"]}
    created = a.create(OP, body)
    assert created.status_code == 201, created.text
    tr.eventually(_held_by(b, server), "B holds the server")
    _assert_served(b.call(DEV, server), "B, before the server has a group")

    made = a.api("POST", "/groups/", ADMIN, {"group_id": group, "strategy": "priority", "description": "from REST"})
    assert made.status_code == 201, made.text
    policy = a.api("POST", f"/auth/policies/group/{group}", ADMIN, {"deny_list": ["echo"]})
    assert policy.status_code == 200, policy.text
    joined = a.api("POST", f"/groups/{group}/members", ADMIN, {"member_id": server, "weight": 3, "priority": 2})
    assert joined.status_code in (200, 201), joined.text
    assert database.query("SELECT strategy FROM mcp_server_groups WHERE group_id = %s", (group,)) == [("priority",)]
    assert database.query(
        "SELECT member_id, weight, priority FROM mcp_server_group_members WHERE group_id = %s", (group,)
    ) == [(server, 3, 2)]

    # B has not restarted: the group, the member and the group's policy reach it.
    view = tr.eventually(lambda: v if server in _member_ids(v := _group(b, group)) else None, "B holds the member")
    assert view["strategy"] == "priority" and view["description"] == "from REST"
    tr.eventually(_denied_by_group_policy(b, server), "B applies the group's policy to the member")

    # A replica that starts now reads all of it back from the rows.
    restarted = fleet.start("group-restart")
    view = _group(restarted, group)
    assert view is not None and view["strategy"] == "priority" and server in _member_ids(view)
    assert _denied_by_group_policy(restarted, server)(), "the restored group's policy does not apply"

    updated = a.api("PUT", f"/groups/{group}", ADMIN, {"strategy": "round_robin", "description": "moved"})
    assert updated.status_code == 200, updated.text
    for replica in (b, restarted):
        tr.eventually(
            lambda r=replica: True if (_group(r, group) or {}).get("strategy") == "round_robin" else None,
            f"{replica.label} takes the new strategy",
        )

    left = a.api("DELETE", f"/groups/{group}/members/{server}", ADMIN)
    assert left.status_code in (200, 204), left.text
    tr.eventually(lambda: True if not _member_ids(_group(b, group)) else None, "the member leaves B's group")
    tr.eventually(_served_again(b, server), "B serves the server again once it left the group")
    assert database.query("SELECT 1 FROM mcp_server_group_members WHERE group_id = %s", (group,)) == []

    deleted = a.api("DELETE", f"/groups/{group}", ADMIN)
    assert deleted.status_code in (200, 204), deleted.text
    for replica in (b, restarted):
        tr.eventually(lambda r=replica: True if _group(r, group) is None else None, f"{replica.label} drops the group")
    assert database.query("SELECT 1 FROM mcp_server_groups WHERE group_id = %s", (group,)) == []
    assert _group(fleet.start("group-gone"), group) is None, "a deleted group came back from the rows"


def test_a_policy_cleared_on_one_replica_lifts_on_a_running_peer_and_after_a_restart(fleet: Fleet) -> None:
    """A tool access policy cleared on A stops applying on A and on B with no restart (#2178)."""
    a, b = fleet.a, fleet.b
    server = tr.name("cleared")
    created = a.create(OP, {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["plain"]})
    assert created.status_code == 201, created.text
    tr.eventually(_held_by(b, server), "B holds the server")

    policy = a.api("POST", f"/auth/policies/provider/{server}", ADMIN, {"deny_list": ["echo"]})
    assert policy.status_code == 200, policy.text
    tr.eventually(_denied_by_group_policy(b, server), "B applies the policy")

    cleared = a.api("DELETE", f"/auth/policies/provider/{server}", ADMIN)
    assert cleared.status_code == 204, cleared.text
    _assert_served(a.call(DEV, server), "A, right after its own clear")
    tr.eventually(_served_again(b, server), "B lifts the cleared policy")
    _assert_served(fleet.start("cleared-restart").call(DEV, server), "a replica started after the clear")


# --- a server created again under an earlier server's id (#2237) ------------------------


def _created_again_after_a_policy(fleet: Fleet, prefix: str) -> str:
    """A server denied `echo` by a stored policy, deleted on A and created again there; B holds the new one."""
    a, b = fleet.a, fleet.b
    server = tr.name(prefix)
    body = {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["plain"]}
    assert a.create(OP, body).status_code == 201
    tr.eventually(_held_by(b, server), "B holds the server")
    policy = a.api("POST", f"/auth/policies/provider/{server}", ADMIN, {"deny_list": ["echo"]})
    assert policy.status_code == 200, policy.text
    tr.eventually(_denied_by_group_policy(b, server), "B applies the policy")

    assert a.delete(OP, server).status_code in (200, 204)
    tr.eventually(_gone_from(b, server), "B drops the deleted server")
    created = a.create(OP, body)
    assert created.status_code == 201, created.text
    _assert_served(a.call(DEV, server), "A, right after the create")
    tr.eventually(_held_by(b, server), "B holds the new server")
    _assert_served(b.call(DEV, server), "B, from its first call")
    return server


def test_a_server_created_again_has_no_policy_of_the_earlier_one_and_a_declaring_peer_keeps_it(
    fleet: Fleet, tmp_path: Path
) -> None:
    """On the running replicas and after a restart; a replica whose file declares the id still refuses the tool."""
    server = _created_again_after_a_policy(fleet, "created-again")

    _assert_served(fleet.start("created-again-restart").call(DEV, server), "a replica started afterwards")
    declares = fleet.config.replace(
        "mcp_servers: {}",
        f"mcp_servers:\n  {server}:\n    mode: remote\n    endpoint: {fleet.endpoints['plain']}",
    )
    assert declares != fleet.config
    with running_hangar(tmp_path, declares) as hangar:
        peer = tr.Replica(label="declares", base_url=hangar.base_url, keys=fleet.keys)
        assert _denied_by_group_policy(peer, server)(), "the replica whose file declares the server lost its policy"


# --- a server the file took over and then dropped (#2171) -------------------------------

_DENY_ECHO = {"tools": {"allow": ["ping"]}, "defaultAction": "Deny", "mode": "Enforce"}
_L7_DENIED = "EgressPolicyDeniedError"


def test_a_replica_whose_file_dropped_a_taken_over_server_does_not_restore_it_and_a_peer_keeps_its_policy(
    tmp_path: Path,
) -> None:
    """Two replicas on two files over one database: the lease holder claims the row, nothing deletes it.

    A server created over the API, with an L7 policy, is taken over by the file
    of both replicas, so the lease holder claims its row. A restarts on a file
    that no longer declares it and does not bring it back; B restarts on a file
    that still does and refuses the denied tool from its first call, since the
    row and its policy are still there. A database of its own, because the
    claim is decided by the holder's file and the module's replicas declare
    nothing.
    """
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstreams on; the API refuses loopback endpoints")
    server = tr.name("taken-over")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        keys = tr.seed_keys(database, list(_ROLES))
        endpoint = stack.enter_context(tr.upstream(None, address, tmp_path))
        empty = tr.replica_config(database, address, _ROLES)
        declares = empty.replace(
            "mcp_servers: {}", f"mcp_servers:\n  {server}:\n    mode: remote\n    endpoint: {endpoint}"
        )

        def replica(label: str, config: str, stack: ExitStack) -> tr.Replica:
            (tmp_path / label).mkdir()
            hangar = stack.enter_context(running_hangar(tmp_path / label, config))
            return tr.Replica(label=label, base_url=hangar.base_url, keys=keys)

        with ExitStack() as seeding:
            seed = replica("seed", empty, seeding)
            created = seed.create(OP, {"mcp_server_id": server, "mode": "remote", "endpoint": endpoint})
            assert created.status_code == 201, created.text
            pushed = seed.api("PUT", f"/mcp_servers/{server}/l7_policy", ADMIN, _DENY_ECHO)
            assert pushed.status_code == 200, pushed.text
        assert (database.row(server) or {}).get("claimed_by_file") is False, "the API's row started claimed"

        with ExitStack() as a_running:
            replica("a", declares, a_running)
            with ExitStack() as b_running:
                replica("b", declares, b_running)
                tr.eventually(
                    lambda: True if (database.row(server) or {}).get("claimed_by_file") is True else None,
                    "the lease holder claims the row its file took over",
                    timeout=60,
                )
            b_again = replica("b-again", declares, stack)
            result = b_again.call(DEV, server)
            assert result.get("success") is False and result.get("error_type") == _L7_DENIED, (
                f"B, restarted on a file that declares the server, served the denied tool: {result}"
            )
        a_again = replica("a-again", empty, stack)
        assert a_again.state(OP, server) is None, "A, restarted on a file without the server, restored it"
        assert database.row(server) is not None, "the row a peer reads its L7 policy from was deleted"
        system = a_again.api("GET", "/system/", OP).json()["system"]["instance"]
        assert system["dormant_file_claimed_rows"] == 1, system


def test_a_replica_whose_file_dropped_a_taken_over_group_does_not_restore_it_and_a_peer_keeps_its_deny_list(
    tmp_path: Path,
) -> None:
    """Two replicas on two files over one database: the holder claims the group's row, nothing deletes a row.

    A group created over the API, with a server added to it over the API, is
    taken over by the file of both replicas, which declares it with a deny list
    and does not name the member. The lease holder claims the group's row and
    leaves the member's, which the file does not name. B restarts on a file
    that still declares the group and refuses the denied tool to the stored
    member from its first call; A restarts on a file that dropped the group
    and does not restore it.
    """
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstreams on; the API refuses loopback endpoints")
    server, group = tr.name("rest-member"), tr.name("taken-group")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        keys = tr.seed_keys(database, list(_ROLES))
        endpoint = stack.enter_context(tr.upstream(None, address, tmp_path))
        empty = tr.replica_config(database, address, _ROLES)
        declares = empty.replace(
            "mcp_servers: {}",
            f"mcp_servers:\n  {group}:\n    mode: group\n    auto_start: false\n    members: []\n"
            "    tools:\n      deny_list: [echo]",
        )

        def replica(label: str, config: str, stack: ExitStack) -> tr.Replica:
            (tmp_path / label).mkdir()
            hangar = stack.enter_context(running_hangar(tmp_path / label, config))
            return tr.Replica(label=label, base_url=hangar.base_url, keys=keys)

        def claims() -> dict[str | None, int | None]:
            rows = database.query("SELECT NULL, claimed_by_file FROM mcp_server_groups WHERE group_id = %s", (group,))
            rows += database.query(
                "SELECT member_id, claimed_by_file FROM mcp_server_group_members WHERE group_id = %s", (group,)
            )
            return {member: claimed for member, claimed in rows}

        with ExitStack() as seeding:
            seed = replica("seed", empty, seeding)
            created = seed.create(OP, {"mcp_server_id": server, "mode": "remote", "endpoint": endpoint})
            assert created.status_code == 201, created.text
            made = seed.api("POST", "/groups/", ADMIN, {"group_id": group, "strategy": "round_robin"})
            assert made.status_code == 201, made.text
            joined = seed.api("POST", f"/groups/{group}/members", ADMIN, {"member_id": server})
            assert joined.status_code in (200, 201), joined.text
        assert claims() == {None: None, server: None}, "the API's rows started claimed"

        with ExitStack() as a_running:
            replica("a", declares, a_running)
            with ExitStack() as b_running:
                replica("b", declares, b_running)
                tr.eventually(
                    lambda: True if claims().get(None) == 1 else None,
                    "the lease holder claims the group row its file took over",
                    timeout=60,
                )
            b_again = replica("b-again", declares, stack)
            result = b_again.call(DEV, server)
            assert result.get("success") is False and result.get("error_type") == _DENIED, (
                f"B, restarted on a file that declares the group, served the denied tool to its member: {result}"
            )
        a_again = replica("a-again", empty, stack)
        assert _group(a_again, group) is None, "A, restarted on a file without the group, restored it"
        _assert_served(a_again.call(DEV, server), "A, where the server is outside any group")
        assert claims() == {None: 1, server: None}, "a row a peer restores from was deleted or claimed"
        system = a_again.api("GET", "/system/", OP).json()["system"]["instance"]
        assert system["dormant_file_claimed_rows"] == 1, system


def test_a_server_a_reload_declares_again_refuses_a_tool_outside_the_policy_its_row_holds(tmp_path: Path) -> None:
    """One replica over the shared database: drop a server from the file, reload, declare it again, reload (#2332).

    The L7 push writes the server's row, claimed by the file. The reload that
    drops the server leaves the row, and the reload that declares it again
    starts it with the row's policy, as a restart does: the denied tool is
    refused from the first call after it.
    """
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstreams on; the API refuses loopback endpoints")
    server = tr.name("declared-again")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        keys = tr.seed_keys(database, list(_ROLES))
        endpoint = stack.enter_context(tr.upstream(None, address, tmp_path))
        empty = tr.replica_config(database, address, _ROLES)
        declares = empty.replace(
            "mcp_servers: {}", f"mcp_servers:\n  {server}:\n    mode: remote\n    endpoint: {endpoint}"
        )
        (tmp_path / "a").mkdir()
        hangar = stack.enter_context(running_hangar(tmp_path / "a", declares))
        a = tr.Replica(label="a", base_url=hangar.base_url, keys=keys)

        def reload(config: str) -> None:
            (tmp_path / "a" / "config.yaml").write_text(config)
            reloaded = a.api("POST", "/config/reload", ADMIN, {})
            assert reloaded.status_code == 200, reloaded.text

        pushed = a.api("PUT", f"/mcp_servers/{server}/l7_policy", ADMIN, _DENY_ECHO)
        assert pushed.status_code == 200, pushed.text
        result = a.call(DEV, server)
        assert result.get("success") is False and result.get("error_type") == _L7_DENIED, result

        reload(empty)
        tr.eventually(_gone_from(a, server), "A drops the server its reloaded file no longer declares")
        assert (database.row(server) or {}).get("l7_policy"), "the dormant row lost its L7 policy"

        reload(declares)
        tr.eventually(_held_by(a, server), "A adds the server its reloaded file declares again")
        result = a.call(DEV, server)
        assert result.get("success") is False and result.get("error_type") == _L7_DENIED, (
            f"the server a reload declared again served the denied tool: {result}"
        )


def _manages_fleet(replica: tr.Replica) -> bool:
    got = replica.api("GET", "/system/", OP)
    assert got.status_code == 200, got.text
    return bool(got.json()["system"]["instance"]["manages_fleet"])


def test_a_reload_on_a_replica_without_the_lease_deletes_no_shared_state(tmp_path: Path) -> None:
    """The replica that does not hold the lease reloads a file that dropped a server; no shared row changes.

    A server created over the API, with an L7 policy and a stored tool access
    policy, is taken over by the file of both replicas, and the lease holder
    claims its row. The other replica then reloads a file that no longer
    declares the server. Its own copy goes, and nothing the fleet shares does:
    the configuration row, live and claimed, keeps its L7 policy, and the stored
    policy row stays. The holder still refuses the denied tool, and so does a
    replica started afterwards on a file that declares the server, from its
    first call (#2171, the third acceptance criterion).
    """
    address = tr.host_address()
    if address is None:
        pytest.skip("no non-loopback address to serve the upstreams on; the API refuses loopback endpoints")
    server = tr.name("reloaded-away")
    with ExitStack() as stack:
        database = stack.enter_context(tr.fresh_database(DSN))
        keys = tr.seed_keys(database, list(_ROLES))
        endpoint = stack.enter_context(tr.upstream(None, address, tmp_path))
        empty = tr.replica_config(database, address, _ROLES)
        declares = empty.replace(
            "mcp_servers: {}", f"mcp_servers:\n  {server}:\n    mode: remote\n    endpoint: {endpoint}"
        )

        def replica(label: str, config: str) -> tr.Replica:
            (tmp_path / label).mkdir()
            hangar = stack.enter_context(running_hangar(tmp_path / label, config))
            return tr.Replica(label=label, base_url=hangar.base_url, keys=keys)

        def stored_policies() -> list[tuple[Any, ...]]:
            return database.query(
                "SELECT scope, allow_list, deny_list, approval_list FROM tool_access_policies WHERE target_id = %s",
                (server,),
            )

        with ExitStack() as seeding:
            (tmp_path / "seed").mkdir()
            hangar = seeding.enter_context(running_hangar(tmp_path / "seed", empty))
            seed = tr.Replica(label="seed", base_url=hangar.base_url, keys=keys)
            created = seed.create(OP, {"mcp_server_id": server, "mode": "remote", "endpoint": endpoint})
            assert created.status_code == 201, created.text
            pushed = seed.api("PUT", f"/mcp_servers/{server}/l7_policy", ADMIN, _DENY_ECHO)
            assert pushed.status_code == 200, pushed.text
            policy = seed.api("POST", f"/auth/policies/provider/{server}", ADMIN, {"deny_list": ["ping"]})
            assert policy.status_code == 200, policy.text

        a, b = replica("a", declares), replica("b", declares)
        tr.eventually(
            lambda: True if (database.row(server) or {}).get("claimed_by_file") is True else None,
            "the lease holder claims the row its file took over",
            timeout=60,
        )
        holder, other = tr.eventually(
            lambda: next(
                (pair for pair in ((a, b), (b, a)) if _manages_fleet(pair[0]) and not _manages_fleet(pair[1])), None
            ),
            "exactly one replica holds the management lease",
        )
        row, policies = database.row(server), stored_policies()
        assert row is not None and row.get("l7_policy"), f"the claimed row holds no L7 policy: {row}"
        assert policies, "the stored tool access policy was never written"

        (tmp_path / other.label / "config.yaml").write_text(empty)
        reloaded = other.api("POST", "/config/reload", ADMIN, {})
        assert reloaded.status_code == 200, reloaded.text
        tr.eventually(_gone_from(other, server), f"{other.label} drops the server its reloaded file no longer declares")
        if _manages_fleet(other) or not _manages_fleet(holder):
            pytest.fail(f"the lease moved to {other.label} during the test, so its reload proves nothing")

        assert database.row(server) == row, "a reload without the lease changed or deleted the claimed row"
        assert stored_policies() == policies, "a reload without the lease changed or deleted the stored policy"
        result = holder.call(DEV, server)
        assert result.get("success") is False and result.get("error_type") == _L7_DENIED, (
            f"the holder, whose file still declares the server, served the denied tool: {result}"
        )
        fresh = replica("fresh", declares)
        result = fresh.call(DEV, server)
        assert result.get("success") is False and result.get("error_type") == _L7_DENIED, (
            f"a replica started after the reload served the denied tool: {result}"
        )
        replayed = fresh.api("GET", f"/auth/policies/provider/{server}", ADMIN)
        assert replayed.status_code == 200 and "ping" in replayed.text, replayed.text


# --- mixed versions ------------------------------------------------------------------


@dataclass
class Published:
    """A replica running the published release, and the key-pinned servers registered before it started."""

    replica: tr.Replica
    servers: dict[str, str]


def _published_binary(version: str, workdir: Path) -> str:
    """The `mcp-hangar` of a published release, installed in an environment of its own."""
    requirement = f"mcp-hangar[postgres]=={version}"
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH to install the published release")
    venv = workdir / "venv"
    try:
        subprocess.run([uv, "venv", "-q", "-p", "3.11", str(venv)], check=True, capture_output=True, timeout=120)
        subprocess.run(
            [uv, "pip", "install", "-q", "--python", str(venv / "bin" / "python"), requirement],
            check=True,
            capture_output=True,
            timeout=600,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"could not install {requirement}: {exc}")
    return str(venv / "bin" / "mcp-hangar")


@pytest.fixture(scope="module")
def published(fleet: Fleet, tmp_path_factory: pytest.TempPathFactory) -> Published:
    """2.31.0 over the same database, started after this checkout's replicas.

    The servers are registered first, so they exist before the published
    replica rewrites the stored built-in roles at its start (#1988).
    """
    binary = _published_binary(_PUBLISHED, tmp_path_factory.mktemp("published"))
    servers = {use: _pinned(fleet, f"mixed-{use}", [fleet.served.pin])[0] for use in ("serve", "create")}
    return Published(replica=fleet.start("published", binary=binary), servers=servers)


def test_mixed_version_the_published_replica_never_serves_a_key_pinned_server(
    fleet: Fleet, published: Published
) -> None:
    """2.31.0 next to this checkout: it holds no copy, so it neither serves nor changes the server."""
    old, server = published.replica, published.servers["serve"]
    _assert_served(fleet.b.call(DEV, server), "B")

    assert old.state(OP, server) is None, "the published replica holds a copy of a key-pinned server"
    assert old.call(DEV, server).get("success") is not True
    for response in (
        old.update(OP, server, {"description": "from the published replica"}),
        old.request("PUT", f"/{server}/l7_policy", OP, _POLICY),
        old.delete(OP, server),
    ):
        assert response.status_code == 404, f"{response.request.method} {response.request.url}: {response.text}"
    assert tr.recorded_pins(fleet.database.row(server)) == [fleet.served.pin]


def test_mixed_version_a_create_on_the_published_replica_cannot_downgrade_the_row(
    fleet: Fleet, published: Published
) -> None:
    """2.31.0 knows no peer-key name record: its create under a key-pinned name must not record a plain row."""
    old, server = published.replica, published.servers["create"]

    created = old.create(DEV, {"mcp_server_id": server, "mode": "remote", "endpoint": fleet.endpoints["served"]})
    assert tr.recorded_pins(fleet.database.row(server)) == [fleet.served.pin], (
        f"the published replica recorded a plain row ({created.status_code})"
    )
    assert old.state(OP, server) is None, "the published replica serves the name without its key"


def test_mixed_version_the_published_replica_leaves_the_built_in_roles_alone(
    fleet: Fleet, published: Published
) -> None:
    """After 2.31.0 starts, this checkout's replicas still let the operator's key declare a peer identity."""
    assert published.replica.state(OP, published.servers["serve"]) is None
    server = tr.name("mixed-roles")
    created = fleet.a.create(
        OP, tr.peer_key_server(server, fleet.endpoints["served"], tr.name("ref"), [fleet.served.pin])
    )
    assert created.status_code == 201, created.text


def test_mixed_version_a_policy_set_on_a_release_without_the_marker_holds_on_every_replica(
    fleet: Fleet, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """2.42.0 beside this checkout: its policy for the new server is not taken for the earlier one's (#2237)."""
    binary = _published_binary(_PUBLISHED_WITHOUT_THE_MARKER, tmp_path_factory.mktemp("published-unmarked"))
    server = _created_again_after_a_policy(fleet, "mixed-marker")
    old = fleet.start("published-unmarked", binary=binary)
    tr.eventually(_held_by(old, server), "2.42.0 holds the new server")

    policy = old.api("POST", f"/auth/policies/provider/{server}", ADMIN, {"deny_list": ["echo"]})

    assert policy.status_code == 200, policy.text
    for replica in (fleet.a, fleet.b):
        tr.eventually(_denied_by_group_policy(replica, server), f"{replica.label} applies the policy set on 2.42.0")
    restarted = fleet.start("mixed-marker-restart")
    assert _denied_by_group_policy(restarted, server)(), "a replica started afterwards skipped the policy"
