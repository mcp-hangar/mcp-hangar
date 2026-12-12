"""Tier 2 live verification: a JWT carrying a `cnf` claim is refused (#2402).

BLACK-BOX against a REAL ``mcp-hangar serve --http`` with OIDC against a JWKS
endpoint served on loopback. A token without `cnf` authenticates on `/mcp` and
on the REST API; one bound to a key by `cnf.jkt` or `cnf["x5t#S256"]` gets 401
naming the claim on both, over real streamable HTTP. Skip-safe like the rest of
the tier. Run with::

    MCP_HANGAR_LIVE_VERIFY=1 uv run pytest -m "live and t2" -o addopts="" \\
        tests/live/test_t2_a_key_bound_token_is_refused.py
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import httpx
import pytest

from tests.live.conftest import running_hangar
from tests.live.test_t2_session_suspension import _AUDIENCE, _Issuer

pytestmark = [pytest.mark.live, pytest.mark.t2]

_CONFIG = """\
logging:
  level: WARNING
tool_access:
  mode: front_door
auth:
  enabled: true
  allow_anonymous: false
  api_key:
    enabled: false
  oidc:
    enabled: true
    issuer: "{issuer}"
    audience: "{audience}"
    jwks_uri: "{jwks_uri}"
mcp_servers: {{}}
"""

BINDINGS = {
    "dpop-jkt": {"jkt": "0ZcOCORZNYy-DWpqq30jZyJGHTN0d2HglBV3uiguA4I"},
    "mtls-x5t": {"x5t#S256": "bwcK0esc3ACC3DB2Y5_lESsXE8o9ltc05O89jdN-dg2"},
}

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "live", "version": "0"}},
}


@dataclass
class _Gateway:
    url: str
    issuer: _Issuer


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Gateway]:
    issuer = _Issuer()
    workdir = tmp_path_factory.mktemp("key_bound_token")
    config = _CONFIG.format(issuer=issuer.issuer, audience=_AUDIENCE, jwks_uri=issuer.jwks_uri)
    try:
        with running_hangar(workdir, config) as hangar:
            yield _Gateway(hangar.base_url, issuer)
    finally:
        issuer.close()


def _mcp(gateway: _Gateway, token: str) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}
    return httpx.post(f"{gateway.url}/mcp", json=_INITIALIZE, headers=headers, timeout=10.0)


def _rest(gateway: _Gateway, token: str) -> httpx.Response:
    return httpx.get(f"{gateway.url}/api/config/", headers={"Authorization": f"Bearer {token}"}, timeout=10.0)


def test_a_token_without_cnf_authenticates_on_mcp_and_rest(gateway: _Gateway) -> None:
    token = gateway.issuer.token()

    served = _mcp(gateway, token)
    rest = _rest(gateway, token)

    assert served.status_code == 200, served.text
    # Authenticated: what REST answers next is authorization's, not a 401.
    assert rest.status_code != 401, rest.text


@pytest.mark.parametrize("binding", BINDINGS)
def test_a_token_with_cnf_is_refused_on_mcp_and_rest(gateway: _Gateway, binding: str) -> None:
    token = gateway.issuer.token(cnf=BINDINGS[binding])

    for response in (_mcp(gateway, token), _rest(gateway, token)):
        assert response.status_code == 401, response.text
        assert "cnf" in response.text, response.text
