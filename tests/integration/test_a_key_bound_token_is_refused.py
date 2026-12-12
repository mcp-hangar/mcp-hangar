"""A JWT carrying a `cnf` claim is refused while Hangar accepts only Bearer tokens (#2402).

`cnf` (RFC 7800) binds a token to a key: `cnf.jkt` to a DPoP key (RFC 9449),
`cnf["x5t#S256"]` to a client certificate (RFC 8705). Its issuer meant it to be
used only with proof of that key. Hangar checks no such proof -- it reads no
`DPoP` header and compares no certificate -- and accepted the token as a plain
Bearer token. It now refuses one with a 401 naming the claim, on `/mcp` and on
the REST API alike, and accepts a token without `cnf` as before.

The auth config goes through `parse_auth_config` and `bootstrap_auth`; only the
JWKS fetch is stubbed. Naming: neutral placeholders only.
"""

from __future__ import annotations

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from mcp_hangar.auth.bootstrap import AuthComponents, bootstrap_auth
from mcp_hangar.auth.config import parse_auth_config
from mcp_hangar.auth.infrastructure.jwt_authenticator import JWTAuthenticator

from ._front_door_harness import TENANT_A, front_door, jsonrpc

pytestmark = pytest.mark.security

_ISSUER = "https://issuer.example.test"
_AUDIENCE = "https://gateway.example.test"
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)

#: Each binding a `cnf` claim can carry, by the RFC that defines it.
BINDINGS = {
    "dpop-jkt": {"jkt": "0ZcOCORZNYy-DWpqq30jZyJGHTN0d2HglBV3uiguA4I"},
    "mtls-x5t": {"x5t#S256": "bwcK0esc3ACC3DB2Y5_lESsXE8o9ltc05O89jdN-dg2"},
}


class _SigningKey:
    def __init__(self, key: Any):
        self.key = key


class _StubJwksClient:
    """The JWKS fetch, and nothing else: answers with the issuer's public key."""

    def get_signing_key_from_jwt(self, token: str) -> _SigningKey:
        return _SigningKey(_KEY.public_key())


def _auth() -> AuthComponents:
    components = bootstrap_auth(
        parse_auth_config(
            {
                "enabled": True,
                "api_key": {"enabled": False},
                "rate_limit": {"enabled": False},
                "oidc": {"enabled": True, "issuer": _ISSUER, "audience": _AUDIENCE, "jwks_uri": f"{_ISSUER}/jwks"},
            }
        )
    )
    for authenticator in components.authn_middleware._authenticators:
        if isinstance(authenticator, JWTAuthenticator):
            validator = authenticator._validator
            for each in getattr(validator, "_validators", {None: validator}).values():
                each._jwks_client = _StubJwksClient()
    return components


def _bearer(**claims: Any) -> dict[str, str]:
    now = int(time.time())
    payload = {"iss": _ISSUER, "aud": _AUDIENCE, "iat": now, "exp": now + 300, "sub": "alice", **claims}
    return {"Authorization": f"Bearer {jwt.encode(payload, _KEY, algorithm='RS256')}"}


def _refused_for_cnf(status: int, body: str) -> None:
    assert status == 401, body
    assert "cnf" in body, body


class TestMcp:
    def test_a_token_without_cnf_is_served(self) -> None:
        with front_door(("read_item",), auth=_auth()) as door:
            response = door.post(TENANT_A, "tools/list", {}, extra_headers=_bearer(tenant_id=TENANT_A))

            assert response.status_code == 200, response.text
            assert [tool["name"] for tool in jsonrpc(response)["result"]["tools"]] == ["read_item"]

    @pytest.mark.parametrize("binding", BINDINGS)
    def test_a_token_with_cnf_is_refused(self, binding: str) -> None:
        with front_door(("read_item",), auth=_auth()) as door:
            headers = _bearer(tenant_id=TENANT_A, cnf=BINDINGS[binding])
            response = door.post(TENANT_A, "tools/list", {}, extra_headers=headers)

            _refused_for_cnf(response.status_code, response.text)


class TestRest:
    @pytest.fixture
    def client(self) -> TestClient:
        from mcp_hangar.server.api.router import create_api_router

        return TestClient(create_api_router(auth_components=_auth()), raise_server_exceptions=False)

    def test_a_token_without_cnf_is_authenticated(self, client: TestClient) -> None:
        response = client.get("/config/", headers=_bearer())

        # Authenticated: what follows is authorization's answer, not a 401.
        assert response.status_code != 401, response.text

    @pytest.mark.parametrize("binding", BINDINGS)
    def test_a_token_with_cnf_is_refused(self, client: TestClient, binding: str) -> None:
        response = client.get("/config/", headers=_bearer(cnf=BINDINGS[binding]))

        _refused_for_cnf(response.status_code, response.text)
