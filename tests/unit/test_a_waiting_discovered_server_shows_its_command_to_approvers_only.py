"""What the discovery listings show of a server that waits (#2477).

`GET /discovery/pending` and `GET /discovery/quarantined` need `discovery:read`.
No caller is shown an `env` value, and only one who may approve the server is
shown its whole command. Driven through the real router, its guard and the real
RBAC authorizer, for every built-in role and for custom ones.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from starlette.testclient import TestClient

from mcp_hangar.auth.infrastructure.middleware import AuthorizationMiddleware
from mcp_hangar.auth.infrastructure.rbac_authorizer import InMemoryRoleStore, RBACAuthorizer
from mcp_hangar.auth.roles import BUILTIN_ROLES
from mcp_hangar.domain.discovery.discovered_mcp_server import DiscoveredMcpServer
from mcp_hangar.domain.security.argument_redaction import command_summary
from mcp_hangar.domain.value_objects import Permission, Role
from mcp_hangar.domain.value_objects.security import Principal, PrincipalId, PrincipalType
from mcp_hangar.server.api.router import create_api_router

ARGUMENT = "--region=north-1"
ENV_VALUE = "plain-value"
COMMAND = ["/usr/bin/tool", ARGUMENT, "--verbose"]

READ = Permission("discovery", "read")
APPROVE = Permission("discovery", "approve")
CUSTOM_ROLES = {
    "custom-reader": Role(name="custom-reader", description="", permissions=frozenset([READ])),
    "custom-reviewer": Role(name="custom-reviewer", description="", permissions=frozenset([READ, APPROVE])),
}
ROLES = {**BUILTIN_ROLES, **CUSTOM_ROLES}
READERS = sorted(n for n, r in ROLES.items() if r.has_permission("discovery", "read"))
APPROVERS = {n for n, r in ROLES.items() if r.has_permission("discovery", "approve")}


def _definition(name: str, **connection: Any) -> DiscoveredMcpServer:
    return DiscoveredMcpServer.create(
        name=name,
        source_type="kubernetes",
        mode="subprocess",
        connection_info={"command": COMMAND, "env": {"REGION": ENV_VALUE}, **connection},
        metadata={"annotations": {"mcp-hangar.io/command": " ".join(COMMAND), "mcp-hangar.io/port": "8080"}},
    )


def _client(monkeypatch: pytest.MonkeyPatch, role: str | None, scope: str = "global", tenant: str | None = None):
    pending, held = _definition("waiting"), _definition("held")
    orchestrator = MagicMock()
    orchestrator.get_pending_mcp_servers.return_value = [pending]
    orchestrator.get_quarantined.return_value = {
        "held": {"mcp_server": held.to_dict(), "definition_digest": held.definition_digest, "reason": "r"}
    }
    components = None
    recorded: list[object] = []
    if role is not None:
        principal = Principal(id=PrincipalId("svc:caller"), type=PrincipalType.SERVICE_ACCOUNT, tenant_id=tenant)
        store = InMemoryRoleStore()
        for custom in CUSTOM_ROLES.values():
            store.add_role(custom)
        store.assign_role(principal_id="svc:caller", role_name=role, scope=scope)
        if scope != "global":
            store.assign_role(principal_id="svc:caller", role_name="custom-reader", scope="global")
        components = SimpleNamespace(
            enabled=True,
            authn_middleware=SimpleNamespace(authenticate=lambda _r: SimpleNamespace(principal=principal)),
            authz_middleware=AuthorizationMiddleware(RBACAuthorizer(store), event_publisher=recorded.append),
            oidc_issuers=[],
            oidc_resource_uri="",
        )
    context = SimpleNamespace(discovery_orchestrator=orchestrator, auth_components=components)
    monkeypatch.setattr("mcp_hangar.server.api.discovery.get_context", lambda: context)
    client = TestClient(create_api_router(auth_components=components), raise_server_exceptions=False)
    return client, recorded


def _listed(client: TestClient) -> list[tuple[str, dict[str, Any]]]:
    pending, held = client.get("/discovery/pending"), client.get("/discovery/quarantined")
    assert (pending.status_code, held.status_code) == (200, 200), pending.text
    return [
        (pending.text, pending.json()["pending"][0]),
        (held.text, held.json()["quarantined"]["held"]["mcp_server"]),
    ]


def test_the_roles_are_the_ones_this_file_means() -> None:
    assert {"viewer", "auditor", "developer", "custom-reader"} <= set(READERS) - APPROVERS
    assert {"admin", "provider-admin", "custom-reviewer"} <= APPROVERS


@pytest.mark.parametrize("role", READERS)
def test_a_listing_shows_the_whole_command_only_to_a_role_that_may_approve(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    client, recorded = _client(monkeypatch, role)

    for text, shown in _listed(client):
        assert ENV_VALUE not in text
        assert shown["connection_info"]["env"] == {"REGION": "[REDACTED]"}
        assert shown["metadata"]["annotations"]["mcp-hangar.io/port"] == "8080"
        if role in APPROVERS:
            assert shown["connection_info"]["command"] == COMMAND
        else:
            assert ARGUMENT not in text
            assert shown["connection_info"]["command"] == ["/usr/bin/tool"]
            assert shown["connection_info"]["argument_count"] == 2
            assert shown["metadata"]["annotations"]["mcp-hangar.io/command"] == "/usr/bin/tool"
    # Listing is not an attempt to approve, so it leaves no refusal behind.
    assert "AuthorizationDenied" not in {type(event).__name__ for event in recorded}


@pytest.mark.parametrize("role", sorted(set(ROLES) - set(READERS)))
def test_a_role_without_discovery_read_is_refused(monkeypatch: pytest.MonkeyPatch, role: str) -> None:
    client, _ = _client(monkeypatch, role)
    for route in ("pending", "quarantined"):
        response = client.get(f"/discovery/{route}")
        assert response.status_code == 403
        assert ARGUMENT not in response.text


def test_an_approve_grant_held_within_a_tenant_does_not_show_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _client(monkeypatch, "custom-reviewer", scope="tenant:a", tenant="a")
    for text, _shown in _listed(client):
        assert ARGUMENT not in text


def test_with_auth_off_the_command_is_shown_and_the_env_values_are_not(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _client(monkeypatch, None)
    for text, shown in _listed(client):
        assert shown["connection_info"]["command"] == COMMAND
        assert ENV_VALUE not in text


def test_the_digest_an_approval_binds_to_is_that_of_the_whole_definition(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _client(monkeypatch, "viewer")
    shown = json.loads(client.get("/discovery/pending").text)["pending"][0]
    assert shown["definition_digest"] == _definition("waiting").definition_digest


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (["tool", "a", "b"], {"command": ["tool"], "argument_count": 2}),
        (["tool"], {"command": ["tool"], "argument_count": 0}),
        ("tool a b", {"command": ["tool"], "argument_count": 2}),
        (["tool a", "b"], {"command": ["tool"], "argument_count": 2}),
        ([], {"command": [], "argument_count": 0}),
        (None, {"command": [], "argument_count": 0}),
    ],
)
def test_a_summary_names_the_program_and_counts_the_rest(command: Any, expected: dict[str, Any]) -> None:
    assert command_summary(command) == expected
