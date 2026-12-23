"""A `tool_projection` withdrawal list that is not a list of names refuses the configuration (#2434).

`withdrawn: add`, or a list holding something that is not a name, used to be
skipped without a log line, so the gateway served what its file said was
withdrawn. A scope's `tool_projection` is a trust-boundary block (ADR-032
section 5): an invalid value in it refuses at boot, on reload and in
`mcp-hangar config check`, whatever `HANGAR_CONFIG_STRICT` says.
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
from mcp_hangar.application.read_models.tool_projection import get_tool_projection_registry
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.server.cli.main import app
from mcp_hangar.server.config import ServerConfigLoader, apply_configuration, load_configuration
from mcp_hangar.server.state import GROUPS, get_runtime
from tests._applied_config import undo_applied_configuration

pytestmark = pytest.mark.security

TENANT = "tenant:a"
KINDS = {"withdrawn": "tool", "withdrawn_prompts": "prompt", "withdrawn_resources": "resource"}

#: Each site: the scope its block is keyed under, and the path of the block.
SITES = {
    "server": ("calc", "mcp_servers.calc.tool_projection"),
    "group": ("pool", "mcp_servers.pool.tool_projection"),
    "server tenant": ("calc", f"mcp_servers.calc.tool_projection.tenant_overrides.{TENANT}"),
    "group tenant": ("pool", f"mcp_servers.pool.tool_projection.tenant_overrides.{TENANT}"),
}

#: A value of the wrong type, and where in it the refusal points.
BAD = {
    "str": ("add", ""),
    "empty-str": ("", ""),
    "mapping": ({"add": True}, ""),
    "empty-mapping": ({}, ""),
    "false": (False, ""),
    "int-element": (["add", 1], "[1]"),
    "bool-element": ([True], "[0]"),
    "null-element": ([None], "[0]"),
    "mapping-element": ([{"name": "add"}], "[0]"),
    "empty-name": ([""], "[0]"),
}

every_key = pytest.mark.parametrize("key", list(KINDS))
every_site = pytest.mark.parametrize("site", list(SITES))
every_bad_value = pytest.mark.parametrize(("value", "at"), list(BAD.values()), ids=list(BAD))


def _config(site: str, key: str, value: Any) -> dict[str, Any]:
    """A configuration that puts `key: value` at *site*."""
    projection: dict[str, Any] = {key: value}
    if site.endswith("tenant"):
        projection = {"tenant_overrides": {TENANT: projection}}
    servers: dict[str, Any] = {
        "calc": {"mode": "subprocess", "command": ["python", "-c", "pass"]},
        "pool": {"mode": "group", "auto_start": False, "members": [{"id": "calc"}]},
    }
    servers[SITES[site][0]]["tool_projection"] = projection
    return {"mcp_servers": servers}


def _refusal(site: str, key: str, at: str = "") -> str:
    return re.escape(f"Invalid {SITES[site][1]}.{key}{at}: expected a ")


def _is_withdrawn(site: str, key: str, name: str, tenant_id: str | None = TENANT) -> bool:
    return get_tool_projection_registry().is_withdrawn(SITES[site][0], name, tenant_id=tenant_id, kind=KINDS[key])


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    undo_applied_configuration()
    yield
    undo_applied_configuration()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "config.yaml"


def _write(path: Path, config: dict[str, Any]) -> str:
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return str(path)


def _reload(path: Path) -> None:
    ReloadConfigurationHandler(
        get_runtime().repository, Mock(), str(path), config_loader=ServerConfigLoader(), groups=GROUPS
    ).handle(ReloadConfigurationCommand(requested_by="test"))


@every_key
@every_site
class TestAValueOfTheWrongTypeIsRefused:
    @every_bad_value
    def test_at_boot(self, path: Path, site: str, key: str, value: Any, at: str) -> None:
        with pytest.raises(ConfigurationError, match=_refusal(site, key, at)):
            load_configuration(_write(path, _config(site, key, value)))

        assert not get_runtime().repository.exists("calc")

    def test_as_a_config_dict(self, site: str, key: str) -> None:
        with pytest.raises(ConfigurationError, match=_refusal(site, key)):
            apply_configuration(_config(site, key, "add"), source="config_dict")

    @every_bad_value
    def test_by_config_check(self, path: Path, site: str, key: str, value: Any, at: str) -> None:
        result = CliRunner().invoke(app, ["config", "check", _write(path, _config(site, key, value))])

        assert result.exit_code == 1, result.output
        # Rich wraps the message at the terminal's width, inside a long path too.
        refusal = f"Invalid {SITES[site][1]}.{key}{at}: expected a ".replace(" ", "")
        assert refusal in "".join(result.output.split()), result.output

    @pytest.mark.parametrize(("value", "at"), [BAD["str"], BAD["int-element"]], ids=["str", "int-element"])
    def test_on_reload_and_the_running_configuration_stays(
        self, path: Path, site: str, key: str, value: Any, at: str
    ) -> None:
        load_configuration(_write(path, _config(site, key, ["add"])))
        running = get_runtime().repository.get("calc")

        _write(path, _config(site, key, value))
        with pytest.raises(ConfigurationError, match=_refusal(site, key, at)):
            _reload(path)

        assert _is_withdrawn(site, key, "add")
        assert get_runtime().repository.get("calc") is running


@every_key
@every_site
class TestAValidValueBehavesAsBefore:
    def test_a_list_of_names_withdraws_them(self, path: Path, site: str, key: str) -> None:
        load_configuration(_write(path, _config(site, key, ["add", "sub"])))

        assert _is_withdrawn(site, key, "add")
        assert _is_withdrawn(site, key, "sub")
        assert not _is_withdrawn(site, key, "mul")
        assert _is_withdrawn(site, key, "add", tenant_id="tenant:b") is not site.endswith("tenant")

    @pytest.mark.parametrize("value", [[], None], ids=["empty-list", "empty-key"])
    def test_an_empty_list_or_key_withdraws_nothing(self, path: Path, site: str, key: str, value: Any) -> None:
        load_configuration(_write(path, _config(site, key, value)))

        assert get_runtime().repository.exists("calc")
        assert not _is_withdrawn(site, key, "add")
