"""RFC 5424 syslog audit exporter for compliance events."""

import os
import socket
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from mcp_hangar.application.event_handlers.audit_handler import AuditRecord
from mcp_hangar.observability.health import ComplianceExportStatus

from .file_output import FileOutput
from .refusal import (
    CALLER_ROLES,
    ROUTE_BACKEND,
    TOOL_INVOCATION_DENIED,
    TOOL_INVOCATION_INPUT_REQUIRED,
    caller_cost_data,
    event_type_for_status,
    peer_key_data,
    peer_key_wire_fields,
    refusal_data,
    refusal_wire_fields,
)

FACILITY_LOCAL0 = 16
APP_NAME = "mcp-hangar"
SD_ID = "mcp@49152"

_MSG_ID_MAP: dict[str, str] = {
    "ToolInvocationRequested": "100",
    "ToolInvocationCompleted": "101",
    "ToolInvocationFailed": "102",
    TOOL_INVOCATION_DENIED: "103",
    TOOL_INVOCATION_INPUT_REQUIRED: "104",
    "ProviderStateChanged": "202",
}

_SEVERITY_MAP: dict[str, int] = {
    "ToolInvocationRequested": 6,
    "ToolInvocationCompleted": 6,
    "ToolInvocationFailed": 3,
    # Warning, the level `batch_call_refused` logs a refusal at: a decision, not a failure.
    TOOL_INVOCATION_DENIED: 4,
    TOOL_INVOCATION_INPUT_REQUIRED: 6,
    "ProviderStateChanged": 4,
}


def _escape_sd_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("]", "\\]")


def _format_structured_data(record: AuditRecord) -> str:
    data: dict[str, object] = dict(record.data or {})
    fields = {
        "provider": record.provider_id,
        # An SD-PARAM beside `provider`, camelCase as the others (#1594).
        "routeBackend": data.get(ROUTE_BACKEND) or None,
        "tool": data.get("tool_name"),
        "status": data.get("status"),
        "duration": data.get("duration_ms"),
        "user": record.caller_user_id,
        "roles": data.get(CALLER_ROLES) or None,  # what authorized the call (#1347)
        "session": record.caller_session_id,
        "tenant": record.tenant_id or None,  # an empty tenant is no tenant
        "error": data.get("error_type"),
        "fromState": data.get("from_state"),
        "toState": data.get("to_state"),
        **dict(refusal_wire_fields(data)),
        # SD-PARAMs beside the others, camelCase (#1705). A zero cost is a value.
        **{wire: value for _key, wire, value in caller_cost_data(data)},
        **{wire: value for _key, wire, value in peer_key_wire_fields(data)},
    }
    params = " ".join(f'{key}="{_escape_sd_value(str(value))}"' for key, value in fields.items() if value is not None)
    return f"[{SD_ID}{(' ' + params) if params else ''}]"


def _format_message(record: AuditRecord) -> str:
    data: dict[str, object] = dict(record.data or {})
    if record.event_type == "ProviderStateChanged":
        return f"Provider {record.provider_id} state changed from {data.get('from_state')} to {data.get('to_state')}"
    status = data.get("status")
    status_text = str(status).lower() if status is not None else record.event_type.lower()
    return f"Tool {data.get('tool_name')} on provider {record.provider_id} {status_text}"


def _format_record(record: AuditRecord) -> str:
    severity = _SEVERITY_MAP.get(record.event_type, 6)
    pri = FACILITY_LOCAL0 * 8 + severity
    timestamp = record.occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    hostname = socket.gethostname()
    procid = str(os.getpid())
    msgid = _MSG_ID_MAP.get(record.event_type, record.event_type)
    structured_data = _format_structured_data(record)
    message = _format_message(record)
    return f"<{pri}>1 {timestamp} {hostname} {APP_NAME} {procid} {msgid} {structured_data} {message}"


class SyslogExporter:
    def __init__(
        self,
        *,
        output_path: str | Path | None = None,
        output_fn: Callable[[str], None] | None = None,
    ) -> None:
        self._output_fn: Callable[[str], None] | None = output_fn
        self._output_path: Path | None = Path(output_path) if output_path else None
        self._file: FileOutput | None = FileOutput(self._output_path, "syslog") if self._output_path else None
        self._lines_exported: int = 0

    def _emit(self, syslog_line: str) -> None:
        if self._output_fn is not None:
            _ = self._output_fn(syslog_line)
        elif self._file is not None:
            if not self._file.append(syslog_line):
                return
        else:
            _ = sys.stderr.write(syslog_line + "\n")

        self._lines_exported += 1

    def export_tool_invocation(
        self,
        mcp_server_id: str,
        tool_name: str,
        status: str,
        duration_ms: float,
        user_id: str | None = None,
        session_id: str | None = None,
        error_type: str | None = None,
        caller_type: str | None = None,
        caller_id: str | None = None,
        caller_roles: str | None = None,
        cost_cents: int | None = None,
        cost_model: str | None = None,
        cost_input_tokens: int | None = None,
        cost_output_tokens: int | None = None,
        tenant_id: str | None = None,
        refusal: Mapping[str, str] | None = None,
        route_backend: str | None = None,
        peer_key: Mapping[str, str | None] | None = None,
    ) -> None:
        data: dict[str, str | float | int] = {
            "tool_name": tool_name,
            "status": status,
            "duration_ms": duration_ms,
        }
        if error_type:
            data["error_type"] = error_type
        if caller_type:
            data["caller_type"] = caller_type
        if caller_id:
            data["caller_id"] = caller_id
        if caller_roles:
            data[CALLER_ROLES] = caller_roles
        if cost_cents is not None:
            data["cost_cents"] = cost_cents
        if cost_model:
            data["cost_model"] = cost_model
        if cost_input_tokens is not None:
            data["cost_input_tokens"] = cost_input_tokens
        if cost_output_tokens is not None:
            data["cost_output_tokens"] = cost_output_tokens
        data.update(refusal_data(refusal))
        data.update(peer_key_data(peer_key))
        if route_backend:
            data[ROUTE_BACKEND] = route_backend

        record = AuditRecord(
            event_id="",
            event_type=event_type_for_status(status),
            occurred_at=datetime.now(UTC),
            mcp_server_id=mcp_server_id,
            data=data,
            caller_user_id=user_id,
            caller_session_id=session_id,
            tenant_id=tenant_id,
        )
        self._emit(_format_record(record))

    def export_provider_state_change(self, provider_id: str, from_state: str, to_state: str) -> None:
        """.. deprecated:: Use :meth:`export_mcp_server_state_change`. Removal: 2026-Q3."""
        import warnings

        warnings.warn(
            "export_provider_state_change is deprecated, use export_mcp_server_state_change instead. "
            "Planned removal: 2026-Q3.",
            DeprecationWarning,
            stacklevel=2,
        )
        self.export_mcp_server_state_change(provider_id, from_state, to_state)

    def export_mcp_server_state_change(self, mcp_server_id: str, from_state: str, to_state: str) -> None:
        record = AuditRecord(
            event_id="",
            event_type="ProviderStateChanged",
            occurred_at=datetime.now(UTC),
            mcp_server_id=mcp_server_id,
            data={
                "from_state": from_state,
                "to_state": to_state,
            },
        )
        self._emit(_format_record(record))

    @property
    def lines_exported(self) -> int:
        return self._lines_exported

    @property
    def export_status(self) -> ComplianceExportStatus | None:
        """The file feed's write health; None when the output is not a file."""
        return self._file.status if self._file is not None else None
