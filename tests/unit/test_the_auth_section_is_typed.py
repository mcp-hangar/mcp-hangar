"""`auth` is read from the typed model, and refuses what it cannot read already in 2.x (ADR-032 section 5, #2436).

T numbers are ADR-032's acceptance tests.
"""

from __future__ import annotations

import copy
import dataclasses
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from structlog.testing import capture_logs

from mcp_hangar.auth.config import AuthConfig, OIDCIssuerConfig, parse_auth_config
from mcp_hangar.domain.config_model import AuthBlock, RefusingModel
from mcp_hangar.domain.config_model import auth as auth_model
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.server.bootstrap import declared_stdio_principal
from mcp_hangar.server.bootstrap.persistence import ConflictingStorageConfigurationError, select_backend
from mcp_hangar.server.config import load_config_from_file, prepare_config, typed_config
from tests._applied_config import undo_applied_configuration
from tests._auth_config import read_auth_section
from tests.unit.test_the_configuration_is_one_typed_model import _check, _config_dict, _file, _reload, _said, _write

ISSUER = "https://idp.example.test"
CANARY = "hunter2-canary"
#: Everything `auth` can say, each value away from its default.
EVERYTHING: dict[str, Any] = {
    "enabled": True,
    "allow_anonymous": True,
    "storage": {
        "driver": "sqlite",
        "path": "x.db",
        "host": "db",
        "port": 6432,
        "database": "d",
        "user": "u",
        "password": CANARY,
        "min_connections": 1,
        "max_connections": 3,
    },
    "rate_limit": {"enabled": False, "max_attempts": 4, "window_seconds": 5, "lockout_seconds": 6},
    "api_key": {"enabled": False, "header_name": "X-Other"},
    "oidc": {
        "enabled": True,
        "issuer": ISSUER,
        "audience": "aud",
        "jwks_uri": f"{ISSUER}/jwks",
        "client_id": "client",
        "resource_uri": "https://gateway.example.test",
        "subject_claim": "a",
        "groups_claim": "b",
        "tenant_claim": "c",
        "email_claim": "d",
        "session_id_claim": "e",
        "max_token_lifetime_seconds": 900,
        "clock_skew_leeway_seconds": 7,
        "require_tenant": True,
        "strict_tenant_audience": True,
        "tenant_audiences": {"tenant:a": "https://a.example.test"},
    },
    "opa": {"enabled": True, "url": "http://opa:1", "policy_path": "p", "timeout": 1.5, "require_both": True},
    "role_assignments": [{"principal": "user:a", "role": "admin", "scope": "tenant:a"}],
    "stdio": {"principal": {"id": "u", "tenant_id": "t", "roles": ["admin"]}},
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    monkeypatch.delenv("MCP_JWT_MAX_TOKEN_LIFETIME", raising=False)
    yield
    monkeypatch.undo()
    undo_applied_configuration()


def _with(path: str, value: Any) -> dict[str, Any]:
    """A valid `auth` section but for *value* at *path*."""
    section: Any = {
        "oidc": {"issuers": [{"issuer": ISSUER}]},
        "role_assignments": [{"principal": "p", "role": "viewer"}],
        "stdio": {"principal": {"id": "u", "tenant_id": "t"}},
    }
    node = section
    *parents, leaf = path.split(".")
    for parent in parents:
        node = node[int(parent)] if isinstance(node, list) else node.setdefault(parent, {})
    node[int(leaf) if isinstance(node, list) else leaf] = value
    return section


class TestWhatIsWrittenIsWhatIsRead:
    def test_an_empty_section_gives_the_defaults_of_every_reader(self) -> None:
        """The model and `AuthConfig` each hold the defaults; they may not drift apart."""
        assert read_auth_section({}) == AuthConfig() == read_auth_section(None)
        assert read_auth_section({"oidc": {"issuers": [{}]}}).oidc.issuers == [OIDCIssuerConfig()]

    def test_every_setting_reaches_the_reader(self) -> None:
        read = dataclasses.asdict(read_auth_section(EVERYTHING))
        default = dataclasses.asdict(AuthConfig())
        principal = read.pop("stdio")
        issuers = read["oidc"].pop("issuers")

        assert principal == EVERYTHING["stdio"]["principal"]
        assert issuers == []
        assert read == {key: value for key, value in EVERYTHING.items() if key != "stdio"}
        for name, value in read.items():
            assert value != default[name], f"EVERYTHING leaves {name} at its default"

    def test_an_issuer_inherits_what_it_does_not_set(self) -> None:
        top = EVERYTHING["oidc"]
        shared = {f.name for f in dataclasses.fields(OIDCIssuerConfig)} - {"allowed_tenants"}

        [inherited, own] = read_auth_section(
            {
                "oidc": {
                    **top,
                    "issuers": [{}, {**{name: _other(top[name]) for name in shared}, "allowed_tenants": ["t"]}],
                }
            }
        ).oidc.issuers

        assert dataclasses.asdict(inherited) == {**{name: top[name] for name in shared}, "allowed_tenants": None}
        assert dataclasses.asdict(own) == {**{name: _other(top[name]) for name in shared}, "allowed_tenants": ("t",)}

    @pytest.mark.parametrize("key", ["jwks_uri", "client_id"])
    def test_a_null_an_issuer_sets_is_not_the_inherited_value(self, key: str) -> None:
        """Read as absent, one issuer's tokens would be checked against another's keys."""
        [issuer] = read_auth_section(
            {"oidc": {key: "https://top", "issuers": [{"issuer": ISSUER, key: None}]}}
        ).oidc.issuers

        assert getattr(issuer, key) is None

    @pytest.mark.parametrize("section", [None, {"stdio": None}])
    def test_a_block_set_to_nothing_that_always_loaded_still_does(self, tmp_path: Path, section: Any) -> None:
        assert parse_auth_config(_file(tmp_path, {"auth": section}).auth) == AuthConfig()


def _other(value: Any) -> Any:
    """A value of the same type that is not *value*."""
    if isinstance(value, bool):
        return not value
    return {"tenant:b": "x"} if isinstance(value, dict) else value + 1 if isinstance(value, int) else f"{value}-own"


#: One for each block of the section, a wrong key and a wrong value.
WRONG = [
    ("enabledd", True),
    ("enabled", "false"),
    ("oidc.audiance", "x"),
    ("oidc.issuer", 5),
    ("oidc.issuers.0.require_tennant", True),
    ("oidc.issuers.0.jwks_uri", 5),
    ("opa.requireboth", True),
    ("opa.timeout", 0),
    ("api_key.header", "X-Key"),
    ("api_key.header_name", None),
    ("storage.pasword", CANARY),
    ("storage.driver", "mongodb"),
    ("rate_limit.max_attempt", 3),
    ("rate_limit.window_seconds", 0),
    ("role_assignments.0.roles", ["admin"]),
    ("role_assignments.0.scope", "tenat:a"),
    ("stdio.principle", {}),
    ("stdio.principal.roles", "admin"),
]


class TestItRefusesOnEveryPath:
    """T9."""

    @pytest.mark.parametrize(("path", "value"), WRONG)
    def test_without_strict_mode_and_names_the_path(self, tmp_path: Path, path: str, value: Any) -> None:
        sections = {"auth": _with(path, value)}

        for load in (_file, _config_dict, _reload):
            with pytest.raises(ConfigurationError, match=rf"(?m)^  auth\.{re.escape(path)}: "):
                load(tmp_path, copy.deepcopy(sections))
        result = _check(tmp_path, sections)
        assert result.exit_code == 1
        assert f"auth.{path}: " in _said(result)

    def test_every_block_of_the_section_is_a_refusing_one(self) -> None:
        blocks = [c for c in vars(auth_model).values() if isinstance(c, type) and issubclass(c, BaseModel)]

        assert len(blocks) > 10
        assert all(issubclass(block, RefusingModel) for block in blocks)

    def test_a_valid_section_passes_every_path(self, tmp_path: Path) -> None:
        for load in (_file, _config_dict, _reload):
            assert parse_auth_config(load(tmp_path, {"auth": EVERYTHING}).auth) == read_auth_section(EVERYTHING)
        assert _check(tmp_path, {"auth": EVERYTHING}).exit_code == 0


NOT_A_MAPPING = [[1], "x", 5, True, ""]
#: T4: what `parse_auth_config` refused in 2.41.0, on purpose or by failing on the value.
REFUSED_BEFORE = [
    *[
        (field, value)
        for field in (
            "enabled",
            "allow_anonymous",
            "api_key.enabled",
            "rate_limit.enabled",
            "oidc.enabled",
            "oidc.require_tenant",
            "oidc.strict_tenant_audience",
            "oidc.issuers.0.require_tenant",
            "oidc.issuers.0.strict_tenant_audience",
            "opa.enabled",
            "opa.require_both",
        )
        for value in ("false", "False", "no", "off", "0", "true", "", 0, 1, None)
    ],
    *[
        (f"{where}.clock_skew_leeway_seconds", value)
        for where in ("oidc", "oidc.issuers.0")
        for value in (-1, 301, "5", 2.5, True, None)
    ],
    *[("oidc.issuers.0.allowed_tenants", value) for value in (None, [], "t", {"t": True}, ["t", ""], ["t", 7])],
    ("oidc.allowed_tenants", ["t"]),
    ("oidc.allowed_tenants", None),
    *[("oidc.max_token_lifetime_seconds", value) for value in (None, "x", "", 5.5, True, [])],
    *[(block, v) for block in ("storage", "rate_limit", "api_key", "oidc", "opa") for v in (None, *NOT_A_MAPPING)],
    *[(items, value) for items in ("oidc.issuers", "role_assignments") for value in (None, 5, True)],
    # `_create_storage_backends`
    *[("storage.driver", value) for value in ("mongodb", "", None, 5)],
]


@pytest.mark.parametrize("strict", ["", "1"], ids=["default", "strict"])
@pytest.mark.parametrize(("path", "value"), REFUSED_BEFORE)
def test_what_the_parser_refused_still_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, value: Any, strict: str
) -> None:
    monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)

    with pytest.raises(ConfigurationError, match=rf"(?m)^  auth\.{re.escape(path)}(\.\d)?: "):
        _config_dict(tmp_path, {"auth": _with(path, value)})


@pytest.mark.parametrize("value", NOT_A_MAPPING)
def test_so_does_a_section_that_is_not_a_mapping(tmp_path: Path, value: Any) -> None:
    with pytest.raises(ConfigurationError, match=r"(?m)^  auth: must be a mapping"):
        _config_dict(tmp_path, {"auth": value})


class TestAnInterpolatedValue:
    @pytest.mark.parametrize(
        "field", ["enabled", "allow_anonymous", "oidc.issuers.0.require_tenant", "opa.require_both"]
    )
    def test_a_boolean_refuses(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str) -> None:
        """T7."""
        monkeypatch.setenv("X", "false")

        with pytest.raises(ConfigurationError, match=re.escape(f"auth.{field}: must be true or false")):
            _file(tmp_path, {"auth": _with(field, "${X}")})

    @pytest.mark.parametrize(
        "path",
        [
            "storage.port",
            "storage.min_connections",
            "storage.max_connections",
            "rate_limit.max_attempts",
            "rate_limit.window_seconds",
            "rate_limit.lockout_seconds",
            "oidc.max_token_lifetime_seconds",
            "oidc.issuers.0.max_token_lifetime_seconds",
        ],
    )
    def test_a_number_is_read_and_a_quoted_one_refuses(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
    ) -> None:
        monkeypatch.setenv("N", "77")

        for load in (_file, _config_dict, _reload):
            read = parse_auth_config(load(tmp_path, {"auth": _with(path, "${N}")}).auth)
            assert read == read_auth_section(_with(path, 77))
        assert _check(tmp_path, {"auth": _with(path, "${N}")}).exit_code == 0
        with pytest.raises(ConfigurationError, match=re.escape(f"auth.{path}: ")):
            _file(tmp_path, {"auth": _with(path, "77")})

    @pytest.mark.parametrize("path", ["oidc.clock_skew_leeway_seconds", "opa.timeout"])
    def test_one_that_never_worked_refuses(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
        """The leeway's reader refused text; on a text timeout OPA denied everything, and must not start to allow."""
        monkeypatch.setenv("N", "5")

        for load in (_file, _config_dict, _reload):
            with pytest.raises(ConfigurationError, match=re.escape(f"auth.{path}: ")):
                load(tmp_path, {"auth": _with(path, "${N}")})
        assert _check(tmp_path, {"auth": _with(path, "${N}")}).exit_code == 1


class TestTheLifetimeFromTheEnvironment:
    def test_it_wins_over_the_file_and_an_issuer_inherits_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MCP_JWT_MAX_TOKEN_LIFETIME", "900")

        oidc = read_auth_section(
            {"oidc": {"max_token_lifetime_seconds": 5, "issuers": [{}, {"max_token_lifetime_seconds": 60}]}}
        ).oidc

        assert oidc.max_token_lifetime_seconds == 900
        assert [issuer.max_token_lifetime_seconds for issuer in oidc.issuers] == [900, 60]

    @pytest.mark.parametrize("value", [CANARY, "", "5.5"])
    def test_one_that_is_not_a_number_refuses_every_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
    ) -> None:
        monkeypatch.setenv("MCP_JWT_MAX_TOKEN_LIFETIME", value)

        for load in (_file, _config_dict, _reload):
            with pytest.raises(ConfigurationError, match="MCP_JWT_MAX_TOKEN_LIFETIME must be") as refused:
                load(tmp_path, {"auth": {}})
            assert CANARY not in str(refused.value)
        assert "MCP_JWT_MAX_TOKEN_LIFETIME must be" in _said(_check(tmp_path, {"auth": {}}))


class TestNoSecretIsShown:
    def test_not_in_a_repr(self) -> None:
        loaded = prepare_config({"mcp_servers": {}, "auth": EVERYTHING}, source="test")
        model = typed_config(loaded)
        read = parse_auth_config(model.auth)

        assert read.storage.password == CANARY
        assert CANARY not in repr(read) + repr(model) + model.model_dump_json()

    @pytest.mark.parametrize("path", [path for path, _ in WRONG if path != "stdio.principal.roles"])
    @pytest.mark.parametrize("value", [[CANARY], {"a": CANARY}, [[CANARY]]], ids=["list", "map", "nested"])
    def test_not_in_a_refusal_or_a_log(self, tmp_path: Path, path: str, value: Any) -> None:
        """A credential written under the wrong key is refused by its path and its type."""
        with capture_logs() as logs, pytest.raises(ConfigurationError) as refused:
            _file(tmp_path, {"auth": _with(path, value)})

        assert CANARY not in str(refused.value) + repr(refused.value.__cause__) + repr(logs)


class TestTheOtherReaders:
    """Each takes the document `prepare_config` returned, and reads the model it carries."""

    def test_the_storage_check_reads_the_driver(self, tmp_path: Path) -> None:
        document = {"auth": {"storage": {"driver": "SQLite"}}, "persistence": {"backend": "postgresql"}}

        with pytest.raises(ConflictingStorageConfigurationError, match=r"auth\.storage\.driver"):
            select_backend(load_config_from_file(_write(tmp_path / "c.yaml", document)))

    def test_the_stdio_principal_is_read_beside_an_interpolated_number(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A copy without its model would be built again and refuse the string `${N}` left."""
        monkeypatch.setenv("N", "77")
        path = _write(tmp_path / "c.yaml", {"auth": _with("storage.port", "${N}")})

        principal = declared_stdio_principal(load_config_from_file(path))

        assert (principal.id.value, principal.tenant_id, principal.metadata["roles"]) == ("u", "t", ["viewer"])


def test_the_section_is_frozen() -> None:
    section = AuthBlock.model_validate(EVERYTHING)

    with pytest.raises(TypeError):
        section.oidc.tenant_audiences["tenant:b"] = "x"  # type: ignore[index]
    assert isinstance(section.role_assignments, tuple)
