"""A boolean `auth` setting accepts only a YAML boolean (#2394).

`parse_auth_config` read `auth.allow_anonymous` with a plain `.get` and the
middleware tested it by truthiness, so `"false"`, `"no"`, `"0"` and an
interpolated `${X}` all turned anonymous access on, and `mcp-hangar config
check` said nothing. The other boolean `auth` settings were read the same way.
ADR-032 §3: in 2.x a value in a boolean field that is not a YAML boolean is
refused, an interpolated one included, since interpolation yields a string.
The refusal names the key, at boot, on reload and from `config check`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from typer.testing import CliRunner

from mcp_hangar.application.commands import ReloadConfigurationCommand
from mcp_hangar.application.commands.reload_handler import ReloadConfigurationHandler
from mcp_hangar.domain.events import ConfigurationReloadFailed
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.server.config import ServerConfigLoader, check_process_config, load_configuration
from mcp_hangar.server.state import GROUPS, get_runtime
from tests._auth_config import read_auth_section

NOT_BOOLEANS = ["false", "False", "no", "off", "0", "true", "", 0, 1, None, "${X}"]


def _at(path: str, value: Any) -> dict[str, Any]:
    """An `auth` section with *value* at *path* (dotted, below `auth`)."""
    if path.startswith("oidc.issuers.0."):
        return {"oidc": {"issuers": [{"issuer": "https://idp.example.test", path.rsplit(".", 1)[1]: value}]}}
    section: dict[str, Any] = {}
    node = section
    *parents, leaf = path.split(".")
    for parent in parents:
        node = node.setdefault(parent, {})
    node[leaf] = value
    return section


FIELDS = [
    "allow_anonymous",
    "enabled",
    "rate_limit.enabled",
    "api_key.enabled",
    "oidc.enabled",
    "oidc.require_tenant",
    "oidc.strict_tenant_audience",
    "oidc.issuers.0.require_tenant",
    "oidc.issuers.0.strict_tenant_audience",
    "opa.enabled",
    "opa.require_both",
]


class TestTheParser:
    @pytest.mark.parametrize("value", NOT_BOOLEANS, ids=repr)
    @pytest.mark.parametrize("field", FIELDS)
    def test_a_value_that_is_not_a_boolean_refuses_naming_the_key(self, field: str, value: Any) -> None:
        with pytest.raises(ConfigurationError, match=re.escape(f"auth.{field}: must be true or false")):
            read_auth_section(_at(field, value))

    @pytest.mark.parametrize("value", [True, False])
    def test_allow_anonymous_reads_a_boolean_as_written(self, value: bool) -> None:
        assert read_auth_section({"allow_anonymous": value}).allow_anonymous is value

    @pytest.mark.parametrize("value", [True, False])
    @pytest.mark.parametrize("field", FIELDS)
    def test_every_field_accepts_a_boolean(self, field: str, value: bool) -> None:
        read_auth_section(_at(field, value))

    def test_absent_keys_keep_their_defaults(self) -> None:
        config = read_auth_section({})

        assert config.enabled is False
        assert config.allow_anonymous is False
        assert config.rate_limit.enabled is True
        assert config.api_key.enabled is True

    def test_an_issuer_still_inherits_the_top_level_settings(self) -> None:
        config = read_auth_section(
            {"oidc": {"require_tenant": True, "strict_tenant_audience": True, "issuers": [{"issuer": "https://a"}]}}
        )

        [issuer] = config.oidc.issuers
        assert issuer.require_tenant is True
        assert issuer.strict_tenant_audience is True


def _file(tmp_path: Path, allow_anonymous: Any) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"mcp_servers": {}, "auth": {"enabled": True, "allow_anonymous": allow_anonymous}}))
    return path


class TestBootReloadAndConfigCheck:
    @pytest.mark.parametrize("value", ["false", "no", "0"])
    def test_a_string_refuses_the_boot(self, tmp_path: Path, value: str) -> None:
        with pytest.raises(ConfigurationError, match=r"auth\.allow_anonymous"):
            load_configuration(str(_file(tmp_path, value)))

    @pytest.mark.parametrize("env", ["false", "no", "true"])
    def test_an_interpolated_value_refuses_the_boot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: str
    ) -> None:
        monkeypatch.setenv("HANGAR_TEST_ALLOW_ANONYMOUS", env)

        with pytest.raises(ConfigurationError, match=r"auth\.allow_anonymous"):
            load_configuration(str(_file(tmp_path, "${HANGAR_TEST_ALLOW_ANONYMOUS}")))

    def test_the_process_check_refuses_it(self) -> None:
        # The reload handler runs this check before it stops or starts a server.
        with pytest.raises(ConfigurationError, match=r"auth\.allow_anonymous"):
            check_process_config({"mcp_servers": {}, "auth": {"allow_anonymous": "false"}})

    def test_a_reload_refuses_it_and_says_so(self, tmp_path: Path) -> None:
        path = _file(tmp_path, False)
        load_configuration(str(path))
        events = Mock()
        handler = ReloadConfigurationHandler(
            get_runtime().repository, events, str(path), config_loader=ServerConfigLoader(), groups=GROUPS
        )
        _file(tmp_path, "false")

        with pytest.raises(ConfigurationError, match=r"auth\.allow_anonymous"):
            handler.handle(ReloadConfigurationCommand(requested_by="test"))

        failed = [c.args[0] for c in events.publish.call_args_list if isinstance(c.args[0], ConfigurationReloadFailed)]
        assert len(failed) == 1
        assert "auth.allow_anonymous" in failed[0].reason

    @pytest.mark.parametrize("value", ["false", "no", "0", "${X}"])
    def test_config_check_reports_it(self, tmp_path: Path, value: str) -> None:
        from mcp_hangar.server.cli.main import app

        result = CliRunner().invoke(app, ["config", "check", str(_file(tmp_path, value))])

        assert result.exit_code == 1, result.output
        assert "auth.allow_anonymous" in result.output

    @pytest.mark.parametrize("value", [True, False])
    def test_a_boolean_passes_config_check(self, tmp_path: Path, value: bool) -> None:
        from mcp_hangar.server.cli.main import app

        result = CliRunner().invoke(app, ["config", "check", str(_file(tmp_path, value))])

        assert result.exit_code == 0, result.output
