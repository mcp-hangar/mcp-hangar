"""The gateway-wide trust sections are read from the typed model (ADR-032 section 5, #2437).

T numbers are ADR-032's acceptance tests. `auth` has a file of its own, whose helpers these share.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from mcp_hangar.domain.config_model import HangarConfigModel, RefusingModel
from mcp_hangar.domain.config_model import trust as trust_model
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.domain.security.hot_load_trust import HotLoadTrust, hot_load_trust
from mcp_hangar.domain.security.ssrf import trusted_networks
from mcp_hangar.domain.services import get_tool_access_resolver
from mcp_hangar.domain.services.ui_resource_guard import get_ui_resource_guard
from mcp_hangar.domain.value_objects.ui_resource import DEFAULT_UI_CSP, UiResourcePolicy
from mcp_hangar.fastmcp_server.flat_tool_projection import param_validation_required
from mcp_hangar.server.bootstrap import hot_loading
from mcp_hangar.server.cli.commands.config import _problems
from mcp_hangar.server.config import apply_process_config, load_config_from_file, prepare_config
from mcp_hangar.server.tools import batch
from tests._applied_config import undo_applied_configuration
from tests.unit.test_the_configuration_is_one_typed_model import _check, _config_dict, _file, _reload, _said, _write

CANARY = "hunter2-canary"
#: Every trust setting, each away from its default.
EVERYTHING: dict[str, Any] = {
    "tool_access": {"mode": "front_door", "required_catalogue": {"servers": ["m"], "retry_for_s": 60}},
    "ssrf": {"trusted_networks": ["10.96.0.0/12"]},
    "headers": {"param_validation": {"required": True}},
    "ui_resources": {"tenants": {"tenant:a": {"allowlist": ["ui://a/"], "csp": "default-src 'none'"}}},
    "interceptors": {"validators": [{"type": "payload_size", "max_bytes": 50, "priority_hint": 5}]},
    "hot_loading": {
        "trusted_namespaces": ["io.github.acme/"],
        "allow_force_unverified": True,
        "inherit_env": ["HTTPS_PROXY"],
        "secrets": {"allow": {"io.github.acme/weather": ["WEATHER_API_KEY"]}},
    },
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    yield
    monkeypatch.undo()
    undo_applied_configuration()


def _with(path: str, value: Any) -> dict[str, Any]:
    """EVERYTHING on an egress gateway without servers, but for *value* at *path*."""
    document = copy.deepcopy(EVERYTHING)
    document["tool_access"] = {}
    node: Any = document
    *parents, leaf = path.split(".")
    for parent in parents:
        node = node[int(parent)] if isinstance(node, list) else node.setdefault(parent, {})
    node[int(leaf) if isinstance(node, list) else leaf] = value
    return document


#: T9. The path the refusal names, and what sits there.
REFUSED: dict[str, tuple[str, Any]] = {
    # An unknown key in every block.
    "tool_access key": ("tool_access.mood", "front_door"),
    "required_catalogue key": ("tool_access.required_catalogue", {"servers": ["m"], "retry": 5}),
    "ssrf key": ("ssrf.trusted_network", []),
    "param_validation key": ("headers.param_validation.require", True),
    "ui tenant key": ("ui_resources.tenants.tenant:a.require_consent", False),
    "validator key": ("interceptors.validators.0.max_byte", 5),
    "hot-load secrets key": ("hot_loading.secrets.alow", {}),
    # An invalid value. These were read as nothing at all: the default, or the entry skipped.
    "tool_access is no mapping": ("tool_access", "front_door"),
    "tool_access set to nothing": ("tool_access", None),
    "mode set to nothing": ("tool_access.mode", None),
    "param_validation is no mapping": ("headers.param_validation", True),
    "required set to nothing": ("headers.param_validation.required", None),
    "tenants is no mapping": ("ui_resources.tenants", ["tenant:a"]),
    "tenant is no mapping": ("ui_resources.tenants.tenant:a", ["ui://a/"]),
    "allowlist is no list": ("ui_resources.tenants.tenant:a.allowlist", "ui://a/"),
    "allowlist entry is no text": ("ui_resources.tenants.tenant:a.allowlist.0", 5),
    "csp is no text": ("ui_resources.tenants.tenant:a.csp", 5),
    "csp is empty": ("ui_resources.tenants.tenant:a.csp", ""),
    "validators is no list": ("interceptors.validators", {"type": "payload_size"}),
    "max_bytes is a fraction": ("interceptors.validators.0.max_bytes", 50.5),
    "max_bytes is a boolean": ("interceptors.validators.0.max_bytes", True),
    "networks set to nothing": ("ssrf.trusted_networks", None),
    "namespaces set to nothing": ("hot_loading.trusted_namespaces", None),
}

#: T4. What the readers of 2.41.0 raised, one row a raise; the catalogue's have a test file of their own.
ALREADY_REFUSED: dict[str, tuple[str, Any]] = {
    "mode": ("tool_access.mode", "front-door"),
    "catalogue is no mapping": ("tool_access.required_catalogue", ["m"]),
    "catalogue without servers": ("tool_access.required_catalogue", {"retry_for_s": 5}),
    "catalogue with no servers": ("tool_access.required_catalogue", {"servers": []}),
    "catalogue window": ("tool_access.required_catalogue", {"servers": ["m"], "retry_for_s": 0}),
    "catalogue window is a flag": ("tool_access.required_catalogue", {"servers": ["m"], "retry_for_s": True}),
    "ssrf is no mapping": ("ssrf", ["10.0.0.0/8"]),
    "networks is no list": ("ssrf.trusted_networks", "10.0.0.0/8"),
    "network is no text": ("ssrf.trusted_networks.0", 10),
    "host bits": ("ssrf.trusted_networks.0", "10.0.0.1/8"),
    "every address": ("ssrf.trusted_networks.0", "0.0.0.0/0"),
    "validator without a type": ("interceptors.validators", [{"max_bytes": 5}]),
    "validator type": ("interceptors.validators.0.type", "payload"),
    "max_bytes": ("interceptors.validators.0.max_bytes", 0),
    "priority_hint": ("interceptors.validators.0.priority_hint", 2**31),
    "hot_loading is no mapping": ("hot_loading", ["io.github.acme/"]),
    "hot_loading set to nothing": ("hot_loading", None),  # the boot failed on it
    "namespaces is no list": ("hot_loading.trusted_namespaces", "io.github.acme/"),
    "namespace is no text": ("hot_loading.trusted_namespaces.0", 5),
    "namespace is empty": ("hot_loading.trusted_namespaces.0", ""),
    "namespace is a pattern": ("hot_loading.trusted_namespaces.0", "io.github.*"),
    "inherit_env is no list": ("hot_loading.inherit_env", "PATH"),
    "inherit_env name": ("hot_loading.inherit_env.0", "NOT A NAME"),
    "secrets is no mapping": ("hot_loading.secrets", ["K"]),
    "allow is no mapping": ("hot_loading.secrets.allow", ["K"]),
    "allow entry is no list": ("hot_loading.secrets.allow.srv", "K"),
    "allow entry name": ("hot_loading.secrets.allow.srv", ["NOT A NAME"]),
    "allow server is blank": ("hot_loading.secrets.allow", {" ": ["K"]}),
    "allow servers differ in case": ("hot_loading.secrets.allow", {"Srv": ["K"], "srv": ["K"]}),
}

#: T7. Every boolean of these sections.
BOOLEANS = ["headers.param_validation.required", "hot_loading.allow_force_unverified"]


def _refused_everywhere(tmp_path: Path, path: str, value: Any) -> None:
    sections = _with(path, value)
    for load in (_file, _config_dict, _reload):
        with pytest.raises((ConfigurationError, ValueError)) as refused:
            load(tmp_path, sections)
        assert path in str(refused.value)
    checked = _check(tmp_path, sections)
    assert checked.exit_code == 1
    assert path in _said(checked)


class TestARefusalNeedsNoStrictMode:
    @pytest.mark.parametrize(("path", "value"), REFUSED.values(), ids=list(REFUSED))
    def test_an_unknown_key_or_an_invalid_value(self, tmp_path: Path, path: str, value: Any) -> None:
        _refused_everywhere(tmp_path, path, value)

    @pytest.mark.parametrize("strict", ["", "1"])
    @pytest.mark.parametrize(("path", "value"), ALREADY_REFUSED.values(), ids=list(ALREADY_REFUSED))
    def test_what_the_readers_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, value: Any, strict: str
    ) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)
        _refused_everywhere(tmp_path, path, value)

    @pytest.mark.parametrize("value", ["true", "false", "False", "no", "off", "0", 0, 1, "${X}"])
    @pytest.mark.parametrize("path", BOOLEANS)
    def test_a_boolean_that_is_not_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, value: Any
    ) -> None:
        monkeypatch.setenv("X", "false")
        _refused_everywhere(tmp_path, path, value)

    @pytest.mark.parametrize("path", ["interceptors.validators.0.max_bytes", "interceptors.validators.0.priority_hint"])
    def test_a_number_from_a_variable_its_reader_never_took(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
    ) -> None:
        monkeypatch.setenv("X", "50")
        _refused_everywhere(tmp_path, path, "${X}")

    def test_the_window_of_the_catalogue_is_one_too(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("X", "50")
        _refused_everywhere(tmp_path, "tool_access.required_catalogue", {"servers": ["m"], "retry_for_s": "${X}"})


def _models(annotation: Any) -> set[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return {annotation}.union(*(_models(field.annotation) for field in annotation.model_fields.values()))
    return set().union(*(_models(argument) for argument in getattr(annotation, "__args__", ())))


def test_every_block_that_grants_or_restricts_refuses_everything() -> None:
    """Only a section that holds such a block, and is not one, may let a problem through."""
    here = {model for model in _models(HangarConfigModel) if model.__module__ == trust_model.__name__}

    assert {model.__name__ for model in here if not issubclass(model, RefusingModel)} == {
        "HeadersConfig",
        "UiResourcesConfig",
        "InterceptorsConfig",
        "HotLoadingConfig",
    }


class TestWhatStillWarns:
    """A misspelled name of a block is an ordinary unknown key, and `headers: 5` was read as no section."""

    @pytest.mark.parametrize(
        ("sections", "path"),
        [
            ({"headers": {"param_validations": {}}}, "headers.param_validations"),
            ({"ui_resources": {"tenant": {}}}, "ui_resources.tenant"),
            ({"interceptors": {"validator": []}}, "interceptors.validator"),
            ({"hot_loading": {"trusted_namespace": []}}, "hot_loading.trusted_namespace"),
            ({"headers": 5}, "headers"),
            ({"ui_resources": []}, "ui_resources"),
            ({"interceptors": []}, "interceptors"),
        ],
    )
    def test_it_loads_and_strict_mode_refuses_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sections: dict[str, Any], path: str
    ) -> None:
        _file(tmp_path, sections)
        assert path in _said(_check(tmp_path, sections))

        monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")
        with pytest.raises(ConfigurationError, match=path):
            _file(tmp_path, sections)

    @pytest.mark.parametrize("name", ["ssrf", "headers", "ui_resources", "interceptors"])
    def test_a_section_set_to_nothing_is_not_set(self, tmp_path: Path, name: str) -> None:
        assert _file(tmp_path, {name: None}) == HangarConfigModel.model_validate({name: None})
        assert _check(tmp_path, {name: None}).exit_code == 0


class TestWhatIsWrittenIsInForce:
    SERVERS = {"mcp_servers": {"m": {"command": ["python"], "tool_projection": {"flat": []}}}}

    def _in_force(self) -> dict[str, Any]:
        pipeline = batch.configured_executor()._validator_pipeline
        guard = get_ui_resource_guard()
        return {
            "mode": get_tool_access_resolver().topology_mode,
            "networks": [str(network) for network in trusted_networks()],
            "required": param_validation_required(),
            "ui": guard.policy_for("tenant:a"),
            "validators": [(v._max_bytes, v.priority_hint) for _, v in pipeline._validators],
            "trust": hot_load_trust(),
        }

    def test_every_setting_is_and_a_removed_section_is_put_back(self) -> None:
        apply_process_config(prepare_config({**self.SERVERS, **EVERYTHING}, source="test"))
        assert self._in_force() == {
            "mode": "front_door",
            "networks": ["10.96.0.0/12"],
            "required": True,
            "ui": UiResourcePolicy(allowlist=frozenset({"ui://a/"}), csp="default-src 'none'"),
            "validators": [(50, 5)],
            "trust": HotLoadTrust(
                trusted_namespaces=("io.github.acme/",),
                allow_force_unverified=True,
                inherit_env=frozenset({"HTTPS_PROXY"}),
                secrets_allow={"io.github.acme/weather": frozenset({"WEATHER_API_KEY"})},
            ),
        }

        apply_process_config(prepare_config({"mcp_servers": {}}, source="test"))
        assert self._in_force() == {
            "mode": "egress",
            "networks": [],
            "required": False,
            "ui": UiResourcePolicy(),
            "validators": [],
            "trust": HotLoadTrust(),
        }

    def test_a_tenant_without_a_csp_gets_the_restrictive_one(self) -> None:
        document = {"mcp_servers": {}, "ui_resources": {"tenants": {"tenant:a": {"allowlist": ["ui://a/"]}}}}
        apply_process_config(prepare_config(document, source="test"))

        assert get_ui_resource_guard().policy_for("tenant:a").csp == DEFAULT_UI_CSP

    def test_the_settings_of_hot_loading_nobody_typed_yet_reach_their_reader(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        document = {"mcp_servers": {}, "hot_loading": {"enabled": False}}
        assert hot_loading.init_hot_loading(None, prepare_config(document, source="test")) == (None, None)

        section = prepare_config(
            {"mcp_servers": {}, "hot_loading": {"registry": {"timeout_s": 3}, "cache": {"ttl_s": 4}}}, source="test"
        ).model.hot_loading  # type: ignore[attr-defined]
        assert (section.registry, section.cache) == ({"timeout_s": 3}, {"ttl_s": 4})


def test_a_refused_reload_leaves_the_trust_in_force(tmp_path: Path) -> None:
    """T8."""
    _file(tmp_path, {"ssrf": {"trusted_networks": ["10.96.0.0/12"]}})

    with pytest.raises(ConfigurationError, match="ssrf.trusted_networks.1"):
        _reload(tmp_path, {"ssrf": {"trusted_networks": ["10.0.0.0/8", "0.0.0.0/0"]}})

    assert [str(network) for network in trusted_networks()] == ["10.96.0.0/12"]


@pytest.mark.parametrize("path", [path for path, _ in ALREADY_REFUSED.values()])
def test_a_refusal_does_not_quote_the_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """A credential put in the wrong place by a variable stays out of the message."""
    monkeypatch.setenv("X", f"{CANARY} *")
    try:
        load_config_from_file(_write(tmp_path / "c.yaml", _with(path, "${X}")))
    except ConfigurationError as refused:
        assert CANARY not in str(refused)
    else:
        pytest.fail(f"{path} took it")


@pytest.mark.parametrize(
    ("section", "value", "named"),
    [
        ("tool_access", "front_door", "tool_access: must be a mapping"),
        ("tool_access", {"mode": "front_door", "typo": 1}, "tool_access.typo"),
        ("ssrf", {"typo": 1}, "ssrf.typo"),
    ],
)
def test_config_check_guesses_nothing_from_a_refused_section(section: str, value: Any, named: str) -> None:
    """It went on with the defaults, so it called this front door an egress gateway and advised removing `flat`."""
    server = {"mode": "subprocess", "command": ["x"], "max_consecutive_failures": 500}
    server["tool_projection"] = {"flat": ["a"]}
    document = {"mcp_servers": {"m": server}, "tool_access": {"mode": "front_door"}, section: value}
    _, refused, _ = _problems(document)
    assert len(refused) == 2, refused
    assert named in refused[0]
    assert "max_consecutive_failures" in refused[1], "what needs no typed section is still reported"
