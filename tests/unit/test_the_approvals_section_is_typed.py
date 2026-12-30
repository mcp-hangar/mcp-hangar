"""`approvals` and the blocks of its channel plugins are read from the typed model (ADR-032 sections 1 and 5, #2437).

T numbers are ADR-032's acceptance tests. A channel is a plugin: one that is missing or
broken degrades (ADR-016), and one that registers no sub-model still works in 2.x.
"""

from __future__ import annotations

import copy
import importlib.metadata
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from pydantic import AnyUrl, BaseModel, ConfigDict, Field, Json, SecretStr, field_validator
from structlog.testing import capture_logs

from mcp_hangar.approvals.bootstrap import DELIVERY_ENTRY_POINT_GROUP, ApprovalDeliveryRouter, bootstrap_approvals
from mcp_hangar.approvals.delivery.noop import NoOpApprovalDelivery
from mcp_hangar.domain.exceptions import ConfigurationError
from mcp_hangar.server.bootstrap.components import approvals_enabled
from mcp_hangar.server.config import prepare_config, typed_config
from tests._applied_config import undo_applied_configuration
from tests.unit.test_the_configuration_is_one_typed_model import _check, _config_dict, _file, _reload, _said

CANARY = "hunter2-canary"


class Perch(BaseModel):
    height: int = 1


class PigeonSettings(BaseModel):
    """Declares nothing about extra keys, and lets them in one level down: core forbids both."""

    loft: str
    token: SecretStr | None = None
    perch: Perch = Perch()

    @field_validator("loft")
    @classmethod
    def _known(cls, loft: str) -> str:
        if loft.startswith("bad"):
            raise ValueError(f"no loft {loft}")
        return loft


class Flown(BaseModel):
    kind: Literal["flown"]


class Walked(BaseModel):
    kind: Literal["walked"]


class ManyTypes(BaseModel):
    """Fields whose pydantic errors carry a text of their own."""

    id: UUID | None = None
    at: datetime | None = None
    url: AnyUrl | None = None
    size: Decimal | None = None
    code: Annotated[str, Field(pattern="^[0-9]+$")] | None = None
    colour: Literal["grey", "white"] | None = None
    raw: Json[Any] | None = None
    route: Annotated[Flown | Walked, Field(discriminator="kind")] | None = None


class Lenient(PigeonSettings):
    model_config = ConfigDict(extra="allow")


class Pigeon:
    """A channel plugin with a sub-model."""

    config_model = PigeonSettings

    def __init__(self, settings: Any) -> None:
        self.settings = settings


class Owl:
    """A channel plugin without one."""

    def __init__(self, settings: Any) -> None:
        self.settings = settings


class LenientPigeon(Pigeon):
    config_model = Lenient


class Crashing(BaseModel):
    @field_validator("*", mode="before")
    @classmethod
    def _crash(cls, value: Any) -> Any:
        raise RuntimeError(f"cannot read {value}")

    loft: str = ""


class CrashingPigeon(Pigeon):
    config_model = Crashing


class NotAModelClass(Pigeon):
    config_model: Any = {"loft": CANARY}


class ManyTypesPigeon(Pigeon):
    config_model = ManyTypes


def _broken() -> Any:
    raise ImportError("a module the plugin needs is missing")


@pytest.fixture(autouse=True)
def _plugins(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("HANGAR_CONFIG_STRICT", raising=False)
    loaders: dict[str, Callable[[], Any]] = {
        "pigeon": lambda: Pigeon,
        "lenient": lambda: LenientPigeon,
        "crashing": lambda: CrashingPigeon,
        "many": lambda: ManyTypesPigeon,
        "owl": lambda: Owl,
        "broken": _broken,
        "not-a-model": lambda: NotAModelClass,
    }
    installed = [SimpleNamespace(name=name, value=f"acme:{name}", load=load) for name, load in loaders.items()]
    real = importlib.metadata.entry_points

    def entry_points(**params: Any) -> Any:
        return installed if params.get("group") == DELIVERY_ENTRY_POINT_GROUP else real(**params)

    monkeypatch.setattr(importlib.metadata, "entry_points", entry_points)
    yield
    monkeypatch.undo()
    undo_applied_configuration()


def _refused_everywhere(tmp_path: Path, approvals: Any, *paths: str) -> None:
    sections = {"approvals": approvals}
    for load in (_file, _config_dict, _reload):
        with pytest.raises(ConfigurationError) as refused:
            load(tmp_path, copy.deepcopy(sections))
        for path in paths:
            assert path in str(refused.value)
        assert CANARY not in str(refused.value)
    checked = _check(tmp_path, sections)
    assert checked.exit_code == 1
    assert CANARY not in checked.output
    for path in paths:
        assert path in _said(checked)


class TestAnInvalidValueRefusesOnEveryPath:
    """T4, T7 and T9."""

    @pytest.mark.parametrize("value", ["false", "yes", 0, 1, None, [], CANARY])
    @pytest.mark.parametrize("path", ["enabled", "delivery.required"])
    def test_a_boolean_that_is_not_one(self, tmp_path: Path, path: str, value: Any) -> None:
        section, _, leaf = path.rpartition(".")
        block = {leaf: value}
        _refused_everywhere(tmp_path, {section: block} if section else block, f"approvals.{path}")

    @pytest.mark.parametrize("value", [0, -1, True, "20", 1.5, None, CANARY])
    def test_a_stdio_limit_that_is_not_a_positive_whole_number(self, tmp_path: Path, value: Any) -> None:
        _refused_everywhere(tmp_path, {"stdio_wait_seconds": value}, "approvals.stdio_wait_seconds")

    def test_a_stdio_limit_from_a_variable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HOLD", "20")
        _refused_everywhere(tmp_path, {"stdio_wait_seconds": "${HOLD}"}, "approvals.stdio_wait_seconds")

    @pytest.mark.parametrize("value", [None, 5, ["pigeon"], {"pigeon": {}}])
    def test_a_channel_that_is_not_a_name(self, tmp_path: Path, value: Any) -> None:
        _refused_everywhere(tmp_path, {"channel": value}, "approvals.channel")

    @pytest.mark.parametrize("value", [None, [], CANARY, 5])
    def test_the_section_itself(self, tmp_path: Path, value: Any) -> None:
        _refused_everywhere(tmp_path, value, "approvals")

    @pytest.mark.parametrize(
        ("approvals", "path"),
        [
            ({"enabledd": False}, "approvals.enabledd"),
            ({"delivery": {"requird": True}}, "approvals.delivery.requird"),
            ({"heron": {"token": CANARY}}, "approvals.heron"),
            ({"channel": "pigeon", "pigeon": {"loft": "n"}, "heron": {}}, "approvals.heron"),
        ],
    )
    def test_an_unknown_key(self, tmp_path: Path, approvals: Any, path: str) -> None:
        _refused_everywhere(tmp_path, approvals, path)

    def test_every_problem_is_named_at_once(self, tmp_path: Path) -> None:
        approvals = {"heron": {}, "pigeon": {"loft": 5, "lofft": "n"}, "lenient": {}}
        _refused_everywhere(
            tmp_path,
            approvals,
            "approvals.heron",
            "approvals.pigeon.loft",
            "approvals.pigeon.lofft",
            "approvals.lenient.loft",
        )


class TestTheBlockOfAChannelWithASubModel:
    @pytest.mark.parametrize("selected", [True, False], ids=["the-default-channel", "named-by-a-policy"])
    def test_a_valid_block_reaches_the_channel_as_its_model(self, tmp_path: Path, selected: bool) -> None:
        approvals = {"pigeon": {"loft": "north", "token": CANARY}, **({"channel": "pigeon"} if selected else {})}
        with capture_logs() as logs:
            model = _file(tmp_path, {"approvals": approvals})
            delivery = ApprovalDeliveryRouter(model.approvals)._delivery_for("pigeon")

        assert isinstance(delivery, Pigeon)
        assert isinstance(delivery.settings, PigeonSettings)
        assert (delivery.settings.loft, delivery.settings.token.get_secret_value()) == ("north", CANARY)
        assert CANARY not in str(logs) + repr(model) + str(model)

    @pytest.mark.parametrize("channel", ["pigeon", "lenient"])
    @pytest.mark.parametrize("name", ["the-default-channel", "not-selected"])
    def test_an_extra_key_refuses_whatever_the_plugin_declares(self, tmp_path: Path, channel: str, name: str) -> None:
        block = {"loft": "north", CANARY[:7]: 1, "perch": {"height": 2, "colour": CANARY}}
        approvals = {channel: block, **({"channel": channel} if name == "the-default-channel" else {})}
        _refused_everywhere(tmp_path, approvals, f"approvals.{channel}.hunter2", f"approvals.{channel}.perch.colour")

    @pytest.mark.parametrize(
        ("channel", "block", "path"),
        [
            ("pigeon", {"loft": f"bad {CANARY}"}, "approvals.pigeon.loft"),
            ("pigeon", {"token": CANARY}, "approvals.pigeon.loft"),
            ("pigeon", CANARY, "approvals.pigeon"),
            ("pigeon", None, "approvals.pigeon"),
            ("crashing", {"loft": CANARY}, "approvals.crashing"),
        ],
        ids=["the-plugin-refuses-it", "a-required-key", "not-a-mapping", "empty", "the-check-itself-fails"],
    )
    def test_an_invalid_block_refuses_without_quoting_it(self, tmp_path: Path, channel, block, path) -> None:
        _refused_everywhere(tmp_path, {channel: block}, path)

    def test_no_type_of_error_quotes_the_value(self, tmp_path: Path) -> None:
        block = dict.fromkeys(ManyTypes.model_fields, CANARY) | {"route": {"kind": CANARY}}
        _refused_everywhere(tmp_path, {"many": block}, *(f"approvals.many.{name}" for name in block))

    @pytest.mark.parametrize("channel", ["pigeon", "noop"])
    def test_a_key_that_is_not_text_is_an_extra_key(self, tmp_path: Path, channel: str) -> None:
        block = {"loft": "north", 7: CANARY} if channel == "pigeon" else {7: CANARY}
        _refused_everywhere(tmp_path, {channel: block}, f"approvals.{channel}.7")

    @pytest.mark.parametrize("channel", ["event_stream", "noop", "dashboard"])
    def test_a_channel_core_provides_takes_no_settings(self, tmp_path: Path, channel: str) -> None:
        _refused_everywhere(tmp_path, {"channel": channel, channel: {"a": 1}}, f"approvals.{channel}.a")
        _file(tmp_path, {"approvals": {"channel": channel, channel: {}}})


class TestAChannelThatRegistersNoSubModel:
    @pytest.mark.parametrize("selected", [True, False], ids=["the-default-channel", "named-by-a-policy"])
    def test_it_works_with_the_block_as_written_and_a_warning(self, tmp_path: Path, selected: bool) -> None:
        block = {"any": ["thing"], "token": CANARY}
        approvals = {"owl": copy.deepcopy(block), **({"channel": "owl"} if selected else {})}
        with capture_logs() as logs:
            model = _file(tmp_path, {"approvals": approvals})
            delivery = ApprovalDeliveryRouter(model.approvals)._delivery_for("owl")

        assert isinstance(delivery, Owl)
        assert delivery.settings == block
        warned = [e for e in logs if e["log_level"] == "warning" and "approvals.owl" in str(e)]
        assert len(warned) == 1
        assert CANARY not in str(logs) + repr(model)

    def test_config_check_reports_it(self, tmp_path: Path) -> None:
        checked = _check(tmp_path, {"approvals": {"owl": {"token": CANARY}}})

        assert checked.exit_code == 1
        assert "approvals.owl" in _said(checked) and CANARY not in checked.output

    def test_strict_refuses_it(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", "1")
        with pytest.raises(ConfigurationError, match=r"approvals\.owl"):
            _file(tmp_path, {"approvals": {"owl": {}}})

    def test_without_a_block_there_is_nothing_to_warn_about(self, tmp_path: Path) -> None:
        with capture_logs() as logs:
            _file(tmp_path, {"approvals": {"channel": "owl"}})
        assert not [e for e in logs if "approvals.owl" in str(e)]


class TestAChannelThatCannotBeLoaded:
    """ADR-016: it notifies nobody, and the gateway starts."""

    @pytest.mark.parametrize("channel", ["broken", "not-a-model", "slack", "heron"])
    def test_the_gateway_starts_and_the_channel_degrades(self, tmp_path: Path, channel: str) -> None:
        model = _file(tmp_path, {"approvals": {"channel": channel, channel: {"token": CANARY}}})

        router = ApprovalDeliveryRouter(model.approvals)
        assert isinstance(router._delivery_for(channel), NoOpApprovalDelivery)

    @pytest.mark.parametrize("channel", ["broken", "not-a-model", "heron"])
    def test_config_check_reports_it(self, tmp_path: Path, channel: str) -> None:
        checked = _check(tmp_path, {"approvals": {"channel": channel, channel: {"token": CANARY}}})

        assert checked.exit_code == 1
        assert f"approvals channel {channel}" in _said(checked)
        assert CANARY not in checked.output


POLICY = {"approval_list": ["pay"], "approval_timeout_seconds": 1, "approval_channel": "heron"}
SERVER = {"mode": "subprocess", "command": ["python"]}


class TestUninstallingThePluginOfAChannelAPolicyNames:
    @pytest.mark.parametrize("strict", ["", "1"])
    @pytest.mark.parametrize(
        "servers",
        [
            {"m": {**SERVER, "tools": POLICY}},
            {"m": {**SERVER, "access": {"prompt": POLICY}}},
            {"g": {"mode": "group", "tools": POLICY, "members": [{"id": "m", **SERVER}]}},
            {"g": {"mode": "group", "members": [{"id": "m", **SERVER, "tools": POLICY}]}},
        ],
        ids=["a-server", "its-prompts", "a-group", "a-member"],
    )
    def test_the_block_is_accepted_with_a_warning(self, monkeypatch, servers: dict[str, Any], strict: str) -> None:
        monkeypatch.setenv("HANGAR_CONFIG_STRICT", strict)
        with capture_logs() as logs:
            prepare_config({"mcp_servers": servers, "approvals": {"heron": {"token": CANARY}}}, source="t")

        warned = [e for e in logs if e["event"] == "approval_channel_not_installed"]
        assert [(e["log_level"], e["config_path"], e["channel"]) for e in warned] == [
            ("warning", "approvals.heron", "heron")
        ]
        assert CANARY not in str(logs)

    def test_a_block_nothing_names_still_refuses(self) -> None:
        document = {"mcp_servers": {"m": {**SERVER, "tools": POLICY}}, "approvals": {"stork": {}}}
        with pytest.raises(ConfigurationError, match=r"approvals\.stork"):
            prepare_config(document, source="t")


class TestTheReadersTakeTheSection:
    """T4: a valid value has the effect it had."""

    @pytest.mark.parametrize(
        ("section", "enabled"), [({}, True), ({"enabled": False}, False), ({"enabled": True}, True)]
    )
    def test_enabled(self, section: dict[str, Any], enabled: bool) -> None:
        assert approvals_enabled({"approvals": section}) is enabled

    @pytest.mark.parametrize(("section", "limit"), [({}, 50), ({"stdio_wait_seconds": 20}, 20)])
    def test_the_stdio_limit(self, section: dict[str, Any], limit: int) -> None:
        approvals = typed_config(prepare_config({"mcp_servers": {}, "approvals": section}, source="t")).approvals
        service = bootstrap_approvals(None, MagicMock(), approvals, repository=MagicMock(), stdio=True)
        assert service._wait_limit_seconds == limit
