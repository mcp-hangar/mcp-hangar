"""`discovery.security` and the lists of a source are read from the typed model (ADR-032 section 5, #2437).

T numbers are ADR-032's acceptance tests. The rest of `discovery` is typed in #2440 and passes through as written.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mcp_hangar.application.discovery import SecurityConfig
from mcp_hangar.domain.config_model import DiscoverySecurityBlock
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.infrastructure.discovery import registry
from mcp_hangar.server.bootstrap import discovery as bootstrap_discovery
from mcp_hangar.server.config import prepare_config
from tests._applied_config import undo_applied_configuration
from tests.unit.test_the_configuration_is_one_typed_model import _check, _config_dict, _file, _reload, _said

CANARY = "hunter2-canary"
EVERYTHING: dict[str, Any] = {
    "security": {
        "require_health_check": False,
        "require_mcp_schema": True,
        "max_mcp_servers_per_source": 5,
        "max_registration_rate": 6,
        "health_check_timeout_s": 7,
        "quarantine_on_failure": False,
        "allowed_namespaces": ["old-allowed"],
        "denied_namespaces": ["old-denied"],
    },
    "sources": [
        {"type": "kubernetes", "allowed_namespaces": ["team-a"], "denied_namespaces": ["kube-system"]},
        {"type": "docker", "allowed_mount_paths": ["/srv/mcp"]},
    ],
}
BOOLEANS = ["require_health_check", "require_mcp_schema", "quarantine_on_failure"]
NUMBERS = ["max_mcp_servers_per_source", "max_registration_rate", "health_check_timeout_s"]
LISTS = [
    "security.allowed_namespaces",
    "security.denied_namespaces",
    "sources.0.allowed_namespaces",
    "sources.0.denied_namespaces",
    "sources.1.allowed_mount_paths",
]


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    yield
    monkeypatch.undo()
    undo_applied_configuration()


def _with(path: str, value: Any) -> dict[str, Any]:
    section = copy.deepcopy(EVERYTHING)
    node: Any = section
    *parents, leaf = path.split(".")
    for parent in parents:
        node = node[int(parent)] if isinstance(node, list) else node[parent]
    node[leaf] = value
    return {"discovery": section}


def _refused_everywhere(tmp_path: Path, sections: dict[str, Any], path: str) -> None:
    for load in (_file, _config_dict, _reload):
        with pytest.raises(ConfigurationError) as refused:
            load(tmp_path, sections)
        assert path in str(refused.value)
        assert CANARY not in str(refused.value)
    checked = _check(tmp_path, sections)
    assert checked.exit_code == 1
    assert path in _said(checked)


class TestARefusalNeedsNoStrictMode:
    """T9, also while discovery is disabled, as here."""

    @pytest.mark.parametrize("value", [None, "team-a", {"team-a": True}, [5], [None], [""]])
    @pytest.mark.parametrize("path", LISTS)
    def test_a_list_that_cannot_be_read(self, tmp_path: Path, path: str, value: Any) -> None:
        _refused_everywhere(tmp_path, _with(path, value), f"discovery.{path}")

    def test_a_mount_path_that_was_dropped(self, tmp_path: Path) -> None:
        path = "sources.1.allowed_mount_paths"
        _refused_everywhere(tmp_path, _with(path, ["/srv/mcp", f"srv/{CANARY}"]), f"discovery.{path}.1")

    @pytest.mark.parametrize("value", [None, "5", 5.5, -1, True, CANARY])
    @pytest.mark.parametrize("name", NUMBERS)
    def test_a_number_that_is_not_one(self, tmp_path: Path, name: str, value: Any) -> None:
        if (name, value) == ("health_check_timeout_s", 5.5):
            assert _file(tmp_path, _with(f"security.{name}", value)).discovery.security.health_check_timeout_s == 5.5
            return
        _refused_everywhere(tmp_path, _with(f"security.{name}", value), f"discovery.security.{name}")

    @pytest.mark.parametrize("name", NUMBERS)
    def test_a_number_from_a_variable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
        """It stayed text, on which nothing was registered: reading it would start to register servers."""
        monkeypatch.setenv("X", "50")
        _refused_everywhere(tmp_path, _with(f"security.{name}", "${X}"), f"discovery.security.{name}")

    @pytest.mark.parametrize("value", [None, "true", "false", "no", 0, 1, "${X}"])
    @pytest.mark.parametrize("name", BOOLEANS)
    def test_a_boolean_that_is_not_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: Any
    ) -> None:
        """T7."""
        monkeypatch.setenv("X", "false")
        _refused_everywhere(tmp_path, _with(f"security.{name}", value), f"discovery.security.{name}")

    @pytest.mark.parametrize(
        ("section", "path"),
        [
            ({"security": {"require_healthcheck": True}}, "discovery.security.require_healthcheck"),
            ({"security": None}, "discovery.security"),
            ({"security": ["require_health_check"]}, "discovery.security"),
            (None, "discovery"),
        ],
    )
    def test_the_block_itself(self, tmp_path: Path, section: Any, path: str) -> None:
        _refused_everywhere(tmp_path, {"discovery": section}, path)


class TestWhatStillLoads:
    def test_a_misspelled_block_name_warns(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        sections = {"discovery": {"securty": {}}}
        _file(tmp_path, sections)
        assert "discovery.securty" in _said(_check(tmp_path, sections))

        monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")
        with pytest.raises(ConfigurationError, match="discovery.securty"):
            _file(tmp_path, sections)

    @pytest.mark.parametrize("strict", ["", "1"])
    def test_the_old_namespace_keys_are_known(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: str
    ) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)
        assert _check(tmp_path, {"discovery": EVERYTHING}).exit_code == 0

    @pytest.mark.parametrize("sources", [None, "docker", ["docker"], [{}], [{"type": 5}]])
    def test_sources_of_a_wrong_shape_are_left_to_their_reader(self, tmp_path: Path, sources: Any) -> None:
        """Nothing read them while discovery is disabled; #2440 types them."""
        _file(tmp_path, {"discovery": {"sources": sources}})

    def test_the_lists_of_another_source_type_are_its_own(self, tmp_path: Path) -> None:
        entry = {"type": "pretend-consul", "allowed_namespaces": "team-*", "allowed_mount_paths": None, "token": CANARY}
        section = _file(tmp_path, {"discovery": {"sources": [entry]}}).discovery

        assert section.sources[0].settings() == entry
        assert CANARY not in repr(section)


class TestWhatIsWrittenIsInForce:
    @pytest.fixture
    def built(self, monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, Any]]:
        """What each source's factory is given, by type."""
        given: dict[str, dict[str, Any]] = {}

        def create(source_type: str, config: dict[str, Any]) -> Any:
            given[source_type] = config
            raise ImportError("not needed here")

        runtime = SimpleNamespace(repository=SimpleNamespace(get_all_ids=lambda: []), event_bus=None)
        monkeypatch.setattr(bootstrap_discovery, "get_runtime", lambda: runtime)
        monkeypatch.setattr(bootstrap_discovery, "create_source", create)
        monkeypatch.setattr(bootstrap_discovery, "set_discovery_orchestrator", lambda _: None)
        monkeypatch.setattr(bootstrap_discovery, "govern_restored_discovered_servers", lambda *_, **__: None)
        return given

    def _orchestrator(self, section: dict[str, Any]) -> Any:
        return bootstrap_discovery.create_discovery_orchestrator(
            prepare_config({"mcp_servers": {}, "discovery": {"enabled": True, **section}}, source="test")
        )

    def test_every_setting(self, built: dict[str, dict[str, Any]]) -> None:
        orchestrator = self._orchestrator(
            {**EVERYTHING, "auto_register": False, "refresh_interval_s": 9, "lifecycle": {"default_ttl_s": 8}}
        )

        assert orchestrator.config.security == SecurityConfig(False, True, 5, 6, 7, False)
        assert (orchestrator.config.auto_register, orchestrator.config.refresh_interval_s) == (False, 9)
        assert (orchestrator.config.default_ttl_s, orchestrator.config.check_interval_s) == (8, 10)
        assert built == {source["type"]: source for source in EVERYTHING["sources"]}

    def test_the_old_place_of_the_namespace_lists(self, built: dict[str, dict[str, Any]]) -> None:
        self._orchestrator({**EVERYTHING, "sources": [{"type": "kubernetes"}, {"type": "docker"}]})

        assert built == {
            "kubernetes": {
                "type": "kubernetes",
                "allowed_namespaces": ["old-allowed"],
                "denied_namespaces": ["old-denied"],
            },
            "docker": {"type": "docker"},
        }

    def test_a_source_without_lists_keeps_the_defaults_of_its_factory(self, built: dict[str, dict[str, Any]]) -> None:
        """An empty `denied_namespaces` is not the default: it denies nothing, `kube-system` included."""
        self._orchestrator({"sources": [{"type": "kubernetes"}]})
        assert built == {"kubernetes": {"type": "kubernetes"}}

        self._orchestrator({"sources": [{"type": "kubernetes", "denied_namespaces": []}]})
        assert built["kubernetes"]["denied_namespaces"] == []


def test_the_model_and_the_validator_have_the_same_defaults() -> None:
    block = DiscoverySecurityBlock()

    assert SecurityConfig(**{name: getattr(block, name) for name in vars(SecurityConfig())}) == SecurityConfig()


def test_every_list_belongs_to_a_type_that_exists() -> None:
    assert {"kubernetes", "docker"} <= set(registry.available_source_types())
