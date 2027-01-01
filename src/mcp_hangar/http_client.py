"""HTTP client for MCP-over-HTTP mcp_servers.

Thread-safe HTTP client with:
- SSE (Server-Sent Events) streaming support
- Configurable authentication (none, API key, bearer token, basic auth)
- Connection pooling and retry logic
- TLS/HTTPS support with custom CA certificates
- Request/response correlation
- Prometheus metrics instrumentation

Follows the same interface as StdioClient for consistency.
"""

import copy
import hashlib
import json
import re
import ssl
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from queue import Queue
from typing import Any, cast

import httpx
from cryptography import x509
from mcp.shared.inbound import (
    MCP_PARAM_HEADER_PREFIX,
    NAME_BEARING_METHODS,
    encode_header_value,
    find_invalid_x_mcp_header,
    mcp_param_headers,
    x_mcp_header_map,
)

from . import metrics as prometheus_metrics
from .domain.exceptions import ClientError, ParamHeaderRefusedError, ResponseTooLarge, UpstreamPeerKeyMismatchError
from .domain.policies.header_exposure import mirror_refusal
from .domain.security.ssrf import SsrfBlocked, resolve_validated_addresses
from .domain.value_objects.provenance import Provenance
from .logging_config import get_logger
from .observability.conventions import Retry, Upstream
from .observability.tracing import (
    inject_trace_context,
    record_retry_attempt,
    record_upstream_outcome,
    upstream_call_span,
)
from .protocol import (
    _META_PROTOCOL_VERSION_KEY,
    SESSION_TERMINATED_CODE,
    SESSION_TERMINATED_REASON,
    UNSUPPORTED_PROTOCOL_VERSION_CODE,
    inject_protocol_meta,
)
from .response_limit import default_max_response_bytes

logger = get_logger(__name__)

#: SEP-2243 standard request headers (Streamable HTTP, "Standard Request
#: Headers"): ``Mcp-Method`` mirrors the body's ``method`` on every POST,
#: ``Mcp-Name`` its ``params.name`` or ``params.uri`` on the methods
#: ``NAME_BEARING_METHODS`` lists. Set per request, after the client's default
#: headers, so an operator's ``extra_headers`` cannot make them disagree with
#: the body an upstream validates them against.
MCP_METHOD_HEADER = "Mcp-Method"
MCP_NAME_HEADER = "Mcp-Name"
#: SEP-2575: every POST on a 2026-07-28 connection names its protocol version,
#: the same one its ``_meta`` carries (#2009).
MCP_PROTOCOL_VERSION_HEADER = "MCP-Protocol-Version"
#: A JSON-RPC method Hangar sends is its own literal; one outside visible ASCII
#: would be a bug, refused rather than written into a header (the spec defines
#: no encoding for ``Mcp-Method``).
_HEADER_SAFE_METHOD = re.compile(r"[\x21-\x7E]+")
#: Headers an ``Mcp-Param-*`` name must never be, whatever an upstream annotates
#: (#2011): the credentials, the framing, the routing headers and the hop-by-hop
#: set. The prefix already keeps an RFC 9110 token clear of every one of them;
#: this is checked on the name as sent, beside the client's own default headers.
_NEVER_MIRRORED = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "host",
        "content-length",
        "content-type",
        "accept",
        "mcp-session-id",
        "mcp-method",
        "mcp-name",
        "mcp-protocol-version",
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
#: The wait before re-opening an upstream's SSE stream when it sent no
#: ``retry`` field, the reference SDK client's default (#2014).
DEFAULT_SSE_RECONNECT_S = 1.0
#: Resume attempts in a row that may fail before a call gives up on its stream.
#: A resume that opens resets the count; the call's timeout bounds the rest.
MAX_SSE_RESUME_FAILURES = 2


@dataclass
class _SseCursor:
    """Where an upstream's SSE stream resumes from (#2014): the last event id and its ``retry``, in seconds."""

    last_event_id: str = ""
    retry_s: float | None = None

    def read(self, event_data: str) -> None:
        """Take the ``id`` and ``retry`` fields of one event as the SSE rules read them.

        An event with no data still moves the id: the priming event an upstream
        sends before it closes a stream is exactly that.
        """
        for line in event_data.split("\n"):
            name, _, value = line.rstrip("\r").partition(":")
            value = value.removeprefix(" ")
            if name == "id" and "\0" not in value:
                self.last_event_id = value
            elif name == "retry" and value.isascii() and value.isdigit():
                self.retry_s = int(value) / 1000

    @property
    def reconnect_s(self) -> float:
        return DEFAULT_SSE_RECONNECT_S if self.retry_s is None else self.retry_s


class AuthType(Enum):
    """Authentication type for HTTP mcp_servers."""

    NONE = "none"
    API_KEY = "api_key"
    BEARER = "bearer"
    BASIC = "basic"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class AuthConfig:
    """Authentication configuration for HTTP mcp_servers.

    Immutable value object containing auth credentials.
    Secrets should be passed via environment variable interpolation.

    Attributes:
        auth_type: Type of authentication to use.
        api_key: API key for api_key auth (header value).
        api_key_header: Header name for API key (default: X-API-Key).
        bearer_token: Bearer token for bearer auth.
        basic_username: Username for basic auth.
        basic_password: Password for basic auth.
    """

    auth_type: AuthType = AuthType.NONE
    api_key: str | None = None
    api_key_header: str = "X-API-Key"
    bearer_token: str | None = None
    basic_username: str | None = None
    basic_password: str | None = None

    def __post_init__(self) -> None:
        """Validate auth configuration."""
        if self.auth_type == AuthType.API_KEY and not self.api_key:
            raise ValueError("api_key is required for api_key auth type")
        if self.auth_type == AuthType.BEARER and not self.bearer_token:
            raise ValueError("bearer_token is required for bearer auth type")
        if self.auth_type == AuthType.BASIC:
            if not self.basic_username or not self.basic_password:
                raise ValueError("basic_username and basic_password are required for basic auth type")

    def get_headers(self) -> dict[str, str]:
        """Get authentication headers for HTTP requests.

        Returns:
            Dictionary of headers to add to requests.
        """
        if self.auth_type == AuthType.NONE:
            return {}

        if self.auth_type == AuthType.API_KEY:
            assert self.api_key is not None
            return {self.api_key_header: self.api_key}

        if self.auth_type == AuthType.BEARER:
            return {"Authorization": f"Bearer {self.bearer_token}"}

        if self.auth_type == AuthType.BASIC:
            import base64

            credentials = f"{self.basic_username}:{self.basic_password}"
            encoded = base64.b64encode(credentials.encode()).decode()
            return {"Authorization": f"Basic {encoded}"}

        return {}


@dataclass
class HttpClientConfig:
    """Configuration for HTTP client.

    Attributes:
        connect_timeout: Connection timeout in seconds.
        read_timeout: Read timeout in seconds.
        total_timeout: Total request timeout in seconds.
        max_retries: Maximum number of retry attempts.
        retry_backoff_factor: Exponential backoff factor for retries.
        retry_status_codes: HTTP status codes that trigger retries.
        verify_ssl: Whether to verify SSL certificates.
        ca_cert_path: Path to custom CA certificate file.
        keep_alive: Whether to use HTTP keep-alive.
        pool_connections: Number of connection pool connections.
        pool_maxsize: Maximum pool size.
        extra_headers: Additional headers to include in all requests.
        stateless_upstream: Declare the upstream as stateless (SEP-2567). When
            True, the deprecated transport ``Mcp-Session-Id`` handling is fully
            disabled: Hangar neither captures nor echoes the header. Leave False
            (the default) only for backward-compat with legacy, session-based
            upstreams (pre-2026-07-28); in that mode the header is still echoed,
            but ONLY after such an upstream established a session by returning
            one -- stateless upstreams remain session-free either way.
    """

    connect_timeout: float = 10.0
    read_timeout: float = 30.0
    total_timeout: float = 60.0
    max_retries: int = 3
    retry_backoff_factor: float = 0.5
    retry_status_codes: tuple[int, ...] = (502, 503, 504)
    verify_ssl: bool = True
    ca_cert_path: str | None = None
    keep_alive: bool = True
    pool_connections: int = 10
    pool_maxsize: int = 10
    extra_headers: dict[str, str] = field(default_factory=dict)
    # SEP-2567: sessions are removed from the transport. This guard lets an
    # upstream be declared stateless so the deprecated Mcp-Session-Id handling
    # below is never exercised. Default False preserves legacy connectivity.
    stateless_upstream: bool = False
    # Connect-time SSRF policy for this upstream, applied on every connection by
    # `_SsrfGuardedTransport` -- but only when `enforce_ssrf` is set. It closes
    # DNS rebinding: `validate_no_ssrf` runs once at registration, yet httpx
    # re-resolves the hostname itself at connect time with no re-check, so a name
    # that passed once can be re-pointed at an internal address and every later
    # call follows it. `enforce_ssrf` is turned on for exactly the population the
    # registration check guarded (endpoints created through the command handler,
    # i.e. the REST API and discovery), and left off for endpoints that were
    # never registration-checked -- a config-file `remote` server pointed at an
    # internal address on purpose, or a directly-constructed client -- so the
    # connect guard cannot newly refuse a private endpoint the operator intended.
    # When on, `provenance` + `runtime_addresses` carry the same inputs the
    # registration check used; their defaults mirror `validate_no_ssrf`'s
    # fail-safe (HUMAN, no runtime-scoped addresses).
    enforce_ssrf: bool = False
    provenance: Provenance = Provenance.HUMAN
    runtime_addresses: frozenset[str] | None = None
    # The upstream's key list (ADR-030): canonical key pins, `sha256:` + hex over
    # the DER SubjectPublicKeyInfo. When set, every connection must end at one of
    # these keys, checked inside the TLS handshake; `verify_ssl` and
    # `ca_cert_path` are then not used, because no CA is a trust input.
    peer_key_pins: frozenset[str] | None = None
    # How long, in seconds, one connection pool serves before it is replaced
    # (ADR-030 §8): every connection then handshakes again against the current
    # key list. httpcore has no maximum connection age, only an idle expiry.
    max_connection_age: float | None = None


def _der_element(data: bytes, offset: int) -> tuple[int, int]:
    """Where the content of the DER element at ``offset`` starts, and where the element ends."""
    if offset + 2 > len(data):
        raise ValueError("truncated DER element")
    length, content = data[offset + 1], offset + 2
    if length & 0x80:
        size = length & 0x7F
        if not 0 < size <= 4:
            raise ValueError("unsupported DER length")
        length, content = int.from_bytes(data[content : content + size], "big"), content + size
    if content + length > len(data):
        raise ValueError("truncated DER element")
    return content, content + length


def _certificate_spki(der_certificate: bytes) -> bytes:
    """The SubjectPublicKeyInfo exactly as the certificate encodes it (#1982).

    Not ``public_key().public_bytes(...)``: that re-encodes the key, and an EC
    key with explicit curve parameters comes back on its named curve, so its
    digest differs from the one taken over the certificate's own bytes.
    """
    tbs = x509.load_der_x509_certificate(der_certificate).tbs_certificate_bytes
    position, _ = _der_element(tbs, 0)
    if tbs[position] == 0xA0:  # [0] EXPLICIT version
        position = _der_element(tbs, position)[1]
    # serialNumber, signature, issuer, validity, subject; then the key.
    for _ in range(5):
        position = _der_element(tbs, position)[1]
    if position >= len(tbs) or tbs[position] != 0x30:
        raise ValueError("no SubjectPublicKeyInfo where TBSCertificate places it")
    return tbs[position : _der_element(tbs, position)[1]]


def peer_key_pin(der_certificate: bytes) -> str:
    """The canonical key pin of a DER certificate: SHA-256 over its DER SubjectPublicKeyInfo, as encoded."""
    return "sha256:" + hashlib.sha256(_certificate_spki(der_certificate)).hexdigest()


class _PeerKeyCheckedSocket(ssl.SSLSocket):
    """A TLS socket that refuses a peer whose key is not in the key list (ADR-030 §5).

    The check runs inside `do_handshake`, which `SSLContext.wrap_socket` calls
    before httpcore hands the connection to the pool, so a refused peer receives
    no request byte -- not even on the standing GET stream, which no per-request
    hook would see. Verification of the chain and the name is off: the key is
    the identity, and a CA would only add an issuance policy Hangar cannot see.
    """

    #: The key list this socket accepts; set per context by `_peer_key_context`.
    _key_pins: frozenset[str] = frozenset()
    #: The server label its handshakes are counted under.
    _metric_server: str = ""
    #: The key pin the peer presented, kept for the audit record.
    observed_peer_spki: str | None = None

    def do_handshake(self, block: bool = False) -> None:
        super().do_handshake(block)
        certificate = self.getpeercert(binary_form=True)
        self.observed_peer_spki = peer_key_pin(certificate) if certificate else None
        verified = self.observed_peer_spki in self._key_pins
        prometheus_metrics.UPSTREAM_PEER_KEY_CONNECTIONS_TOTAL.inc(
            mcp_server=self._metric_server, outcome="verified" if verified else "refused"
        )
        if verified:
            return
        # `SSLSocket._create` closes the socket only for OSError and ValueError,
        # and this refusal is deliberately neither: close it here.
        self.close()
        raise UpstreamPeerKeyMismatchError(self.observed_peer_spki)


def _peer_key_context(key_pins: frozenset[str], metric_server: str = "") -> ssl.SSLContext:
    """A TLS 1.3 client context whose handshake accepts only a peer in *key_pins*.

    TLS 1.3 binds the certificate and its CertificateVerify to the handshake
    transcript and has no renegotiation, so the key checked is the key the
    channel was established with. SNI is still sent: `server_hostname` reaches
    `wrap_socket` from `sni_hostname` as before, only the name check is off.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    context.sslsocket_class = type(
        "_PinnedSocket", (_PeerKeyCheckedSocket,), {"_key_pins": key_pins, "_metric_server": metric_server}
    )
    return context


@dataclass
class PendingHttpRequest:
    """Tracks a pending HTTP request waiting for a response."""

    request_id: str
    result_queue: Queue
    started_at: float


class _SsrfGuardedTransport(httpx.HTTPTransport):
    """An httpx transport that re-checks SSRF policy at connect time and pins.

    `validate_no_ssrf` runs once, at registration, against the addresses the
    hostname resolved to then. httpx then re-resolves that hostname on its own
    at every connect, with no second check -- so an upstream registered under a
    name that resolved to a public address can be re-pointed at 169.254.169.254
    / 10.x / 127.0.0.1 (DNS rebinding), and every later tool call connects to
    the internal address. This transport closes that gap:

    - On EVERY request (never cached) it resolves the host again and runs the
      same domain policy the registration check used. A refused address raises
      `SsrfBlocked`, wrapped as `httpx.ConnectError` so `HttpClient.call`
      already handles it as a connection failure.
    - It then PINS: the request URL host is rewritten to a validated IP literal
      so httpcore connects there (and pools by that IP), while the `Host` header
      keeps the original authority and `sni_hostname` keeps the original name --
      so TLS SNI and certificate verification still validate against the NAME,
      not the IP. httpx auto-brackets an IPv6 literal in `copy_with(host=...)`.
    """

    def __init__(
        self,
        *args: Any,
        enforce_ssrf: bool,
        provenance: Provenance,
        runtime_addresses: frozenset[str] | None,
        max_response_bytes: Callable[[], int] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._enforce_ssrf = enforce_ssrf
        self._provenance = provenance
        self._runtime_addresses = runtime_addresses
        self._max_response_bytes = max_response_bytes

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        relay = request.extensions.pop(_POST_STREAM_RELAY, None)
        response = self._connect_checked(request)
        encoding = response.headers.get("Content-Encoding", "").strip().lower()
        # A POST is answered by one response, JSON or SSE framed, bounded as a
        # whole while httpx reads it (#1613): each SSE event of it is part of
        # it. The standing GET stream has no end, and is bounded per event by
        # its reader instead.
        if request.method == "POST" and self._max_response_bytes is not None:
            response.stream = _BoundedStream(response.stream, self._max_response_bytes(), encoding)
        # Its progress is handed on as it arrives, read after the bound (#2314).
        # A compressed body is not read here: `_call` hands it on once read.
        sse = "text/event-stream" in response.headers.get("Content-Type", "")
        if isinstance(relay, _PostStreamRelay) and sse and encoding in ("", "identity"):
            response.stream = _RelayedStream(response.stream, relay)
            relay.live = True
        return response

    def _connect_checked(self, request: httpx.Request) -> httpx.Response:
        # Only endpoints the registration check guarded are re-checked here;
        # a config-file or directly-built client keeps httpx's plain behaviour,
        # so an intentionally private endpoint is not newly refused at connect.
        if not self._enforce_ssrf:
            return super().handle_request(request)

        original_host = request.url.host
        port = request.url.port
        scheme = request.url.scheme
        authority = original_host if port is None else f"{original_host}:{port}"

        try:
            validated = resolve_validated_addresses(
                f"{scheme}://{authority}",
                provenance=self._provenance,
                runtime_addresses=self._runtime_addresses,
            )
        except SsrfBlocked as e:
            # Surface as a connection error: HttpClient.call already catches
            # httpx.ConnectError and reports connection_failed, and there is no
            # connection to make to a refused address.
            raise httpx.ConnectError(f"SSRF guard blocked connection: {e}", request=request) from e

        if not validated:
            # The guard's own lookup found nothing to judge. Connecting by name
            # would hand the name to httpcore, which resolves it again, and a
            # resolver that fails the first lookup and answers the second with a
            # private address would get a connection nobody checked (#2027). A
            # name that does not resolve could not be dialled anyway, so refusing
            # here changes nothing for an honest endpoint.
            raise httpx.ConnectError(
                f"SSRF guard refused connection: {original_host} did not resolve to an address it could check",
                request=request,
            )

        if validated:
            pinned_ip = validated[0]
            # Preserve vhost + TLS identity while connecting by IP. httpx keeps
            # the Host header it built from the original URL (it is not
            # re-derived from the rewritten URL), but re-assert it explicitly so
            # the vhost is correct even if a caller pre-mutated the request.
            original_host_header = request.headers.get("Host") or authority
            request.url = request.url.copy_with(host=pinned_ip)
            request.headers["Host"] = original_host_header
            # httpcore uses sni_hostname for BOTH the TLS SNI and the certificate
            # hostname check, so verification validates the NAME we resolved, not
            # the IP we connect to.
            request.extensions["sni_hostname"] = original_host

        return super().handle_request(request)


class _BoundedStream(httpx.SyncByteStream):
    """A response body that raises `ResponseTooLarge` once more than *limit* bytes of it are read (#1613).

    httpx reads a body into memory chunk by chunk; this stops it one chunk past
    the limit, before httpx decodes or keeps that chunk. It counts what would be
    held: a gzip or deflate body (the encodings httpx decodes without optional
    packages) by its inflated size, measured at most *limit* bytes at a time, so
    a small compressed body that inflates past the limit is refused unexpanded.
    Any other encoding is counted as sent. A body zlib cannot read is counted as
    sent from there, and httpx fails it itself.
    """

    def __init__(self, stream: Any, limit: int, encoding: str) -> None:
        self._stream = stream
        self._limit = limit
        self._inflate: Any = None
        #: Until deflate has decoded something, it may still be raw deflate, which httpx accepts too.
        self._maybe_raw = encoding == "deflate"
        if encoding == "gzip":
            self._inflate = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif encoding == "deflate":
            self._inflate = zlib.decompressobj()

    def __iter__(self) -> Any:
        size = 0
        for chunk in self._stream:
            size += self._decoded_size(chunk, self._limit - size)
            if size > self._limit:
                raise ResponseTooLarge(self._limit)
            yield chunk

    def _decoded_size(self, chunk: bytes, room: int) -> int:
        """How many bytes *chunk* decodes to, counted no further than one past *room*."""
        if self._inflate is None:
            return len(chunk)
        size, data = 0, chunk
        try:
            while data and size <= room:
                try:
                    size += len(self._inflate.decompress(data, max(room - size, 0) + 1))
                except zlib.error:
                    if not self._maybe_raw:
                        raise
                    self._maybe_raw, self._inflate = False, zlib.decompressobj(-zlib.MAX_WBITS)
                    continue
                self._maybe_raw = False
                data = self._inflate.unconsumed_tail
        except zlib.error:
            self._inflate = None
            return len(chunk)
        return size

    def close(self) -> None:
        self._stream.close()


#: The request extension a POST carries its `_PostStreamRelay` in, to the transport.
_POST_STREAM_RELAY = "mcp_hangar.post_stream_relay"


def _sse_data(event_data: str) -> str:
    """The data of one SSE event: its ``data:`` lines joined, as the GET stream reads them."""
    data_lines = [line.strip()[5:].strip() for line in event_data.split("\n") if line.strip().startswith("data:")]
    return "\n".join(line for line in data_lines if line)


class _SseEventSplitter:
    """Split an SSE byte stream into events on blank lines under CRLF, LF or CR (#2327).

    WHATWG HTML Living Standard ("Parsing an event stream") terminates a line
    with CRLF, a lone LF or a lone CR, and an event with an empty line.
    Normalising CRLF and lone CR to LF with a 1-byte held trailing CR handles
    every chunk split of ``\\r\\n\\r\\n`` and ``\\r\\r``, including while dropping an
    oversized event (#1613).
    """

    def __init__(self) -> None:
        self._buffer = b""
        self._cr = b""
        self._dropping = False

    def _normalize(self, chunk: bytes) -> bytes:
        data, self._cr = self._cr + chunk, b""
        if data.endswith(b"\r"):
            data, self._cr = data[:-1], b"\r"
        return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")

    def feed(
        self,
        chunk: bytes,
        *,
        limit: int | None = None,
        on_oversize: Callable[[int], None] | None = None,
    ) -> list[str]:
        """Append *chunk* and return every event it completes."""
        return self._drain(self._normalize(chunk), limit=limit, on_oversize=on_oversize)

    def finish(
        self,
        *,
        limit: int | None = None,
        on_oversize: Callable[[int], None] | None = None,
    ) -> list[str]:
        """Flush a trailing CR at EOF (e.g. a CR-only stream ending in ``\\r\\r``)."""
        if not self._cr:
            return []
        self._cr = b""
        return self._drain(b"\n", limit=limit, on_oversize=on_oversize)

    def _drain(
        self,
        normalized: bytes,
        *,
        limit: int | None,
        on_oversize: Callable[[int], None] | None,
    ) -> list[str]:
        self._buffer += normalized
        if self._dropping:
            end = self._buffer.find(b"\n\n")
            if end < 0:
                self._buffer = self._buffer[-1:]
                return []
            self._buffer, self._dropping = self._buffer[end + 2 :], False

        events: list[str] = []
        while b"\n\n" in self._buffer:
            event_data, self._buffer = self._buffer.split(b"\n\n", 1)
            if limit is not None and len(event_data) > limit:
                if on_oversize is not None:
                    on_oversize(limit)
                continue
            events.append(event_data.decode("utf-8", errors="replace"))
        if limit is not None and len(self._buffer) > limit:
            if on_oversize is not None:
                on_oversize(limit)
            self._buffer, self._dropping = self._buffer[-1:], True
        return events

    @staticmethod
    def split_text(body: str) -> list[str]:
        """Split a fully-read SSE text body into events under CRLF, LF or CR."""
        return body.replace("\r\n", "\n").replace("\r", "\n").split("\n\n")


class _PostStreamRelay:
    """Hands on the progress a POST's own SSE body carries for that POST's token (#2314).

    Streamable HTTP lets an upstream send the notifications of a request on the
    body of its POST response, and a stateless (2026-07-28) upstream has no
    standing GET stream to send them on at all. The body is this request's own
    stream, so only ``notifications/progress`` carrying the token this request
    sent is handed on; a token it did not send is dropped, never delivered to
    the caller it may belong to. Anything else on the body is left as it was.
    """

    def __init__(self, token: str | int, deliver: Callable[[dict[str, Any], int], None]) -> None:
        self.token = token
        self._deliver = deliver
        #: Whether the transport hands this body over as it is read; else `_call` does once it is.
        self.live = False
        self._splitter = _SseEventSplitter()

    def feed(self, chunk: bytes) -> None:
        """Take the next bytes of the body; each event they complete is handed to `event`."""
        for event_data in self._splitter.feed(chunk):
            self.event(event_data)

    def finish(self) -> None:
        """Flush a trailing CR at EOF."""
        for event_data in self._splitter.finish():
            self.event(event_data)

    def event(self, event_data: str) -> None:
        data = _sse_data(event_data)
        if not data:
            return
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            return
        if not isinstance(msg, dict) or "id" in msg or msg.get("method") != "notifications/progress":
            return
        params = msg.get("params")
        token = params.get("progressToken") if isinstance(params, dict) else None
        # `type(...) is`: the token 1 is not "1", nor True.
        if type(token) is not type(self.token) or token != self.token:
            logger.debug("http_client_post_stream_progress_foreign_token")
            return
        self._deliver(msg, len(data))


class _RelayedStream(httpx.SyncByteStream):
    """A POST's SSE body that feeds its `_PostStreamRelay` each chunk as httpx reads it."""

    def __init__(self, stream: Any, relay: _PostStreamRelay) -> None:
        self._stream = stream
        self._relay = relay

    def __iter__(self) -> Any:
        for chunk in self._stream:
            self._relay.feed(chunk)
            yield chunk
        self._relay.finish()

    def close(self) -> None:
        self._stream.close()


class _TransportSession:
    """One MCP session with the upstream, and its ``Mcp-Session-Id`` once the upstream names one.

    A session is replaced whole and never given another session's id, so a call
    that holds one cannot be carried by the next (#2528).
    """

    __slots__ = ("id",)

    def __init__(self) -> None:
        self.id: str | None = None


def _standard_headers(method: str, sent: Mapping[str, Any]) -> dict[str, str]:
    """The SEP-2243 standard headers of one POST, taken from the body it carries (#2011).

    ``Mcp-Method`` on every request and notification; ``Mcp-Name`` from
    ``params.name`` (``tools/call``, ``prompts/get``) or ``params.uri``
    (``resources/read``). The name can come from a caller (a resource URI, a
    tool name), so it goes through the SDK's ``encode_header_value``: anything
    outside printable ASCII, with edge whitespace, or shaped like the sentinel
    is sent as ``=?base64?...?=``, so a CR or LF never reaches the header raw.
    A name that is not a string has no header form and is left out; the
    upstream judges the body.
    """
    if not _HEADER_SAFE_METHOD.fullmatch(method):
        raise ClientError(f"method {method!r} cannot be sent as an {MCP_METHOD_HEADER} header")
    headers = {MCP_METHOD_HEADER: method}
    name_key = NAME_BEARING_METHODS.get(method)
    if name_key is not None and isinstance(name := sent.get(name_key), str):
        headers[MCP_NAME_HEADER] = encode_header_value(name)
    return headers


def _session_terminated() -> dict[str, Any]:
    """The answer to a call whose session is gone, which the domain renews the session on."""
    return {
        "error": {
            "code": SESSION_TERMINATED_CODE,
            "message": "Session terminated",
            "data": {"reason": SESSION_TERMINATED_REASON},
        }
    }


def _http_error(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC error a 4xx/5xx answer is returned as.

    An upstream's own -32022 is kept whole (#2009): its ``data.supported`` is
    what the start's version retry reads. A 400 whose body is any other
    JSON-RPC error, an integer code and a string message, is that error's
    code, message and data (#2315): 2026-07-28 answers its protocol errors on
    a 400 (-32020, -32021, -32602), and which of them a caller is shown is
    decided where the caller is known, not here. Every other answer keeps the
    ``HTTP error`` shape callers key on.
    """
    try:
        error = response.json().get("error")
    except (ValueError, AttributeError):
        error = None
    if isinstance(error, dict) and error.get("code") == UNSUPPORTED_PROTOCOL_VERSION_CODE:
        return error
    if (
        response.status_code == 400
        and isinstance(error, dict)
        and type(error.get("code")) is int
        and isinstance(error.get("message"), str)
    ):
        return {key: error[key] for key in ("code", "message", "data") if key in error}
    return {"code": -32000, "message": f"HTTP error: {response.status_code}", "data": response.text[:500]}


class HttpClient:
    """
    Thread-safe HTTP client for MCP-over-HTTP mcp_servers.

    Implements the same interface as StdioClient for consistency.
    Supports both standard request/response and SSE streaming patterns.
    """

    #: The start probes ``server/discover`` before ``initialize`` (#2009): an
    #: upstream that answers it with 2026-07-28 is spoken to statelessly.
    #: A class attribute, read with ``is True``, so a test double is not probed.
    probes_server_discover = True

    #: `call` takes the *session* it is for, and a call for a session this
    #: client no longer has is not sent (#2528). Read with ``is True``, as above.
    binds_calls_to_session = True

    def __init__(
        self,
        endpoint: str,
        auth_config: AuthConfig | None = None,
        http_config: HttpClientConfig | None = None,
        mcp_server_id: str | None = None,
    ):
        """
        Initialize HTTP client for a remote MCP mcp_server.

        Args:
            endpoint: Base URL of the MCP mcp_server (e.g., https://mcp.example.com)
            auth_config: Authentication configuration
            http_config: HTTP client configuration
            mcp_server_id: Optional mcp_server ID for metrics labeling
        """
        self._endpoint = endpoint.rstrip("/")
        self._auth_config = auth_config or AuthConfig()
        self._http_config = http_config or HttpClientConfig()
        self._mcp_server_id = mcp_server_id
        #: This server's own read limit, set by `McpServer`; None reads with the process default.
        self.max_response_bytes: int | None = None
        #: Whether this connection accepts the 2026-07-28 `_meta` envelope.
        #: Starts False: the era key on the `initialize` call itself is what
        #: makes a spec-current upstream apply its full era gate (missing
        #: `Mcp-Protocol-Version`/`Mcp-Method` headers, then "initialize" not
        #: existing in that era) before Hangar ever completes that envelope
        #: (#1211) -- so the handshake itself goes out legacy-shaped.
        #: `_perform_mcp_handshake` sets the real value once it knows it:
        #: True on a stateless (SEP-2575) upstream's method-not-found, True or
        #: False on a legacy upstream's negotiated `protocolVersion`, because
        #: from mcp 2.0.0 a connection that negotiated a legacy version rejects
        #: the modern envelope on every later request (-32600).
        self.modern_envelope = False

        # Parse endpoint URL
        self._scheme, self._host, self._port, self._base_path = self._parse_endpoint(endpoint)

        # Create httpx client with retry transport
        self._client = self._create_client()

        # Connection-pool replacement every `max_connection_age` (ADR-030 §8).
        # A pool is leased per request so a replaced one is closed only once
        # its in-flight requests are done; the GET stream is closed outright
        # and re-opens on the new pool.
        self._pool_lock = threading.Lock()
        self._in_flight: dict[int, int] = {}
        self._retired: list[httpx.Client] = []
        self._stream_response: httpx.Response | None = None
        self._stream_replaced = False
        self._rotation_timer: threading.Timer | None = None

        # Request tracking for SSE correlation
        self._pending: dict[str, PendingHttpRequest] = {}
        self._pending_lock = threading.Lock()

        # SSE reader thread (lazy-started)
        self._sse_thread: threading.Thread | None = None
        #: The handler `start_notification_stream` was given: also the one a
        #: POST body's own progress goes to (#2314), with or without a GET stream.
        self._on_message: Callable[[dict[str, Any]], None] | None = None
        self._sse_running = False
        # Set by close(): the stream's waits are the upstream's `retry`, of any
        # length, so they must end when the client does (#2014).
        self._sse_stop = threading.Event()

        # DEPRECATED (SEP-2567): MCP Streamable HTTP transport session tracking.
        # Sessions are removed from the transport for stateless upstreams
        # (2026-07-28+). This state is retained ONLY for backward-compat with
        # legacy session-based upstreams: such a server returns Mcp-Session-Id on
        # initialize, and older deployments require it echoed on subsequent
        # requests. It stays None (and is never sent) for stateless upstreams or
        # when ``stateless_upstream`` is set. NOTE: this transport session id is
        # unrelated to the audit/correlation ``CallerIdentity.session_id`` used
        # by compliance exporters, which is untouched by SEP-2567.
        self._session = _TransportSession()

        #: Each tool's ``inputSchema`` as the upstream's last ``tools/list``
        #: served it (#2011): the schema its ``Mcp-Param-*`` headers are built
        #: from, and judged on, when it is called. Rebound whole, never edited.
        self._input_schemas: dict[str, Any] = {}
        #: The headers this client sends on every request, in lower case: a
        #: mirrored header named like one would replace it (an API key).
        self._own_headers = frozenset(
            name.lower() for name in (*self._auth_config.get_headers(), *self._http_config.extra_headers)
        )

        # Client state
        self._closed = False
        self._schedule_pool_replacement()

        # The key pin of the connection that served this thread's last call
        # (ADR-030 §6). Per thread, because a client serves concurrent calls and
        # each reads its own straight after it returns.
        self._served = threading.local()

        logger.info(
            "http_client_initialized",
            endpoint=self._endpoint,
            auth_type=self._auth_config.auth_type.value,
        )

    @property
    def session(self) -> object:
        """The session this client has now, to hand to `call` as it is."""
        return self._session

    @property
    def _mcp_session_id(self) -> str | None:
        return self._session.id

    @_mcp_session_id.setter
    def _mcp_session_id(self, session_id: str | None) -> None:
        self._session.id = session_id

    def _parse_endpoint(self, endpoint: str) -> tuple[str, str, int, str]:
        """Parse endpoint URL into components."""
        from urllib.parse import urlparse

        parsed = urlparse(endpoint)
        scheme = parsed.scheme or "https"
        host = parsed.hostname or "localhost"

        if parsed.port:
            port = parsed.port
        else:
            port = 443 if scheme == "https" else 80

        base_path = parsed.path.rstrip("/") if parsed.path else ""

        return scheme, host, port, base_path

    def _create_client(self) -> httpx.Client:
        """Create httpx client with appropriate configuration."""
        config = self._http_config

        # SSL context for HTTPS
        verify: bool | str | ssl.SSLContext = config.verify_ssl
        if config.ca_cert_path:
            verify = config.ca_cert_path
        if config.peer_key_pins is not None:
            # A key list that verifies nothing must not become a client that
            # connects anyway: empty, or on a scheme with no handshake, refuse.
            if not config.peer_key_pins:
                raise ClientError("a key-pinned upstream needs a non-empty key list", self._mcp_server_id or "")
            if self._scheme != "https":
                raise ClientError("a key-pinned upstream must be reached over https", self._mcp_server_id or "")
            verify = _peer_key_context(config.peer_key_pins, self._mcp_server_id or self._host)

        # Timeout configuration
        timeout = httpx.Timeout(
            connect=config.connect_timeout,
            read=config.read_timeout,
            write=config.connect_timeout,
            pool=config.connect_timeout,
        )

        # Build base headers
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update(self._auth_config.get_headers())
        headers.update(config.extra_headers)

        # The TLS settings go on the TRANSPORT, and that is the whole point.
        #
        # `httpx.Client(verify=...)` only configures the transport httpx would
        # have built for itself. Passing `transport=` explicitly -- which this
        # client does, for retries -- replaces that transport with one
        # constructed here, and a transport built without `verify` uses the
        # default: verify against the system trust store. So the `verify`
        # argument below was dead, and every TLS setting an operator could
        # write was silently discarded.
        #
        # Measured against a self-signed upstream on 2.5.0-rc.3, all three
        # through the same httpx:
        #
        #     verify=False, no explicit transport            -> 200
        #     verify=False + transport without verify        -> ConnectError
        #     transport built with verify=False              -> 200
        #
        # It failed closed, which is why it went unnoticed: `verify_ssl: false`
        # simply did not work. `ca_cert_path` travels on the same argument and
        # was discarded the same way -- and that one has no safe reading, since
        # it is how a deployment trusts its own internal CA.
        # `_SsrfGuardedTransport`, not a plain `httpx.HTTPTransport`: it re-runs
        # the SSRF policy and pins to a validated IP on every connect, closing
        # the DNS-rebinding gap left by the registration-time-only check. The
        # `retries` and `verify` arguments must still reach the transport
        # unchanged -- see the long comment above on why TLS settings live here.
        transport = _SsrfGuardedTransport(
            # Zero, because `_post_with_retry` owns retrying now (#1163).
            # httpcore's loop retries connect failures only, on a hardcoded
            # backoff the operator cannot configure and a metric the application
            # cannot emit from; leaving it at `max_retries` as well would
            # multiply the two loops together.
            retries=0,
            verify=verify,
            enforce_ssrf=config.enforce_ssrf,
            provenance=config.provenance,
            runtime_addresses=config.runtime_addresses,
            max_response_bytes=self._read_limit,
        )

        return httpx.Client(
            timeout=timeout,
            headers=headers,
            transport=transport,
            follow_redirects=False,  # SSRF prevention: redirects must be validated explicitly
        )

    def _read_limit(self) -> int:
        """The most bytes of one response this client reads (#1613)."""
        return self.max_response_bytes or default_max_response_bytes()

    def _build_headers(self) -> dict[str, str]:
        """Build request headers including auth and custom headers."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

        # Add auth headers
        headers.update(self._auth_config.get_headers())

        # Add custom headers
        headers.update(self._http_config.extra_headers)

        return headers

    def _post_with_retry(
        self,
        url: str,
        request_body: dict[str, Any],
        headers: dict[str, str] | None,
        timeout: float | None,
        mcp_server_label: str,
        relay: _PostStreamRelay | None = None,
    ) -> httpx.Response:
        """POST, retrying the transient failures the config says to retry.

        `max_retries`, `retry_backoff_factor` and `retry_status_codes` were
        declared, validated, parsed from `http:`, passed through the launcher
        and documented -- and the only retry that ran was httpcore's, which
        retries `ConnectError`/`ConnectTimeout` alone, with its own hardcoded
        backoff. A 502/503/504 from an upstream mid-rollout came straight back
        to the caller on the first attempt, `retry_backoff_factor` and
        `retry_status_codes` had no reader at all, and
        `mcp_hangar_http_retries_total` -- registered, on a shipped Grafana
        panel, in the docs -- could not be incremented from inside a retry loop
        the application cannot see (#1163).

        The transport is now built with `retries=0` so connect retries happen
        here too, once, under the configured backoff rather than two loops deep.

        Args:
            url: The upstream endpoint.
            request_body: JSON-RPC request payload.
            headers: Per-request headers, or None.
            timeout: Per-request timeout.
            mcp_server_label: Metric label for this upstream.
            relay: Where the response's own progress goes as it is read (#2314), or None.

        Returns:
            The last response received -- a retried status is returned as-is
            once the attempts are spent, so the caller's existing error
            handling is unchanged.
        """
        attempts = max(1, self._http_config.max_retries)
        retry_statuses = set(self._http_config.retry_status_codes)
        backoff = self._http_config.retry_backoff_factor

        for attempt in range(attempts):
            reason: str
            try:
                with self._lease() as pool:
                    if relay is None:
                        response = pool.post(url, json=request_body, headers=headers, timeout=timeout)
                    else:
                        extensions = {_POST_STREAM_RELAY: relay}
                        response = pool.post(
                            url, json=request_body, headers=headers, timeout=timeout, extensions=extensions
                        )
                if response.status_code not in retry_statuses or attempt == attempts - 1:
                    return response
                reason = str(response.status_code)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                if attempt == attempts - 1:
                    raise
                reason = "connection_error"
                logger.debug("http_client_connect_failed", mcp_server=mcp_server_label, error=str(exc))

            prometheus_metrics.HTTP_RETRIES_TOTAL.inc(mcp_server=mcp_server_label, retry_reason=reason)
            # Exponential on the factor, the shape `retry_backoff_factor`
            # names; a factor of 0 disables waiting without disabling retries.
            delay = backoff * (2**attempt)
            # On the CLIENT span this POST is already inside, so a resend is
            # visible as what it is (#1287). Separate CLIENT spans per resend
            # would claim each was its own upstream call, which it is not.
            record_retry_attempt(Retry.LAYER_HTTP, attempt + 1, reason, delay)
            time.sleep(delay)

        # Unreachable: the loop returns or raises on its last attempt.
        raise ClientError("retry_loop_exhausted")

    def _outbound_carriers(
        self,
        method: str,
        params: dict[str, Any] | None,
        mirrored: dict[str, str] | None = None,
        session: _TransportSession | None = None,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Fresh params and headers for one send, both carrying the current trace context.

        Call it inside the CLIENT span so both traceparents name that span, as
        over stdio: built before it, ``_meta`` named the caller's span, or had
        no traceparent without one (#1271). A new copy per send: the caller's
        ``params`` are never mutated, and a re-send never carries the context
        injected for an earlier one.

        The headers also carry the SEP-2243 standard headers, read from the
        params actually sent (#2011): see `_standard_headers`, and the
        *mirrored* ``Mcp-Param-*`` headers of a ``tools/call``. The session is
        *session*, or the one this client has now.
        """
        sent = inject_protocol_meta(params or {}, modern_envelope=self.modern_envelope, method=method)
        headers = _standard_headers(method, sent)
        headers.update(mirrored or {})
        # SEP-414: trace context rides in params._meta as well as the headers,
        # so it survives across MCP hops regardless of transport. The shared
        # outbound chokepoint also removes any baggage, as over stdio.
        for carrier in (sent["_meta"], headers):
            inject_trace_context(carrier)
        if self.modern_envelope:
            # Read off the `_meta` sent, so a caller-set version and the header agree.
            version = sent["_meta"].get(_META_PROTOCOL_VERSION_KEY)
            if isinstance(version, str):
                headers[MCP_PROTOCOL_VERSION_HEADER] = version
        else:
            # A dual-era upstream treats any sessionless request carrying `_meta`
            # (even `{}`) as 2026-07-28 traffic and rejects it for missing the
            # modern headers (#2317). Drop `_meta` on legacy sends when neither
            # the caller nor trace context put anything in it.
            if not sent["_meta"]:
                del sent["_meta"]
            session_id = (session or self._session).id
            if not self._http_config.stateless_upstream and session_id:
                # DEPRECATED (SEP-2567): only echo the transport Mcp-Session-Id for a
                # legacy session-based upstream that established one. A modern
                # connection has no session; declaring the upstream stateless keeps
                # the session's id None, so this is skipped either way.
                headers["Mcp-Session-Id"] = session_id
        return sent, headers

    def _post_stream_relay(self, sent: Mapping[str, Any], mcp_server_label: str) -> _PostStreamRelay | None:
        """The relay of this POST's own progress (#2314): None when it sent no token or nothing listens."""
        on_message = self._on_message
        meta = sent.get("_meta")
        token = meta.get("progressToken") if isinstance(meta, Mapping) else None
        if on_message is None or isinstance(token, bool) or not isinstance(token, (str, int)):
            return None
        return _PostStreamRelay(token, lambda msg, size: self._hand_on(msg, on_message, mcp_server_label, size))

    def _name_session(self, session: _TransportSession, response: httpx.Response) -> None:
        """Keep the id the upstream gave the *session* its answer came on.

        DEPRECATED (SEP-2567): only for backward-compat with legacy session-based
        upstreams. Stateless upstreams do not return this header, and declaring
        the upstream stateless suppresses capture entirely so no session is ever
        tracked. A late answer on an earlier session names that one, not this.
        """
        if self._http_config.stateless_upstream or self.modern_envelope or session is not self._session:
            return
        session_id = response.headers.get("Mcp-Session-Id")
        if session_id:
            session.id = session_id

    def _drop_session(self, session: _TransportSession, request_id: str, method: str) -> None:
        """Stop using the *session* a request was answered 404 on.

        It no longer exists upstream -- typically because the upstream process
        restarted. Streamable HTTP answers a request carrying an unknown
        Mcp-Session-Id with 404, and the resolution is to establish a new
        session rather than keep presenting the dead one.

        Nothing did that. The id was captured once and never cleared, 404 is not
        in `retry_status_codes`, and the caller saw an opaque "HTTP error: 404".
        So every call after an upstream restart failed, forever, while
        /health/ready still reported the gateway healthy -- it recovered only
        when the gateway itself was restarted (#651).

        Dropping the session here is half the fix; the other half is the
        re-handshake, which lives in the domain layer because only it knows how
        to `initialize`. Only the session the request was sent on is dropped:
        another call may have renewed it while this one was on its way (#2528).
        """
        if session is self._session:
            self._session = _TransportSession()
        label = self._mcp_server_id or self._host
        logger.warning(
            "http_client_session_terminated",
            request_id=request_id,
            mcp_server=label,
            method=method,
            session_id=session.id,
        )
        prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=label, error_type="session_terminated")

    def _learn_tools(self, params: Mapping[str, Any] | None, answer: Mapping[str, Any]) -> None:
        """Keep each tool's ``inputSchema`` from a ``tools/list`` answer (#2011).

        A first page (no ``cursor``) starts the catalogue afresh; a later page
        adds to it. A copy, so what the caller does with the answer cannot
        change what is mirrored.
        """
        result = answer.get("result")
        tools = result.get("tools") if isinstance(result, Mapping) else None
        if not isinstance(tools, list):
            return
        learned = dict(self._input_schemas) if (params or {}).get("cursor") else {}
        for tool in tools:
            if isinstance(tool, Mapping) and isinstance(tool.get("name"), str):
                learned[tool["name"]] = copy.deepcopy(tool.get("inputSchema"))
        self._input_schemas = learned

    def _param_headers(self, sent: Mapping[str, Any]) -> dict[str, str]:
        """The SEP-2243 ``Mcp-Param-*`` headers of one ``tools/call`` (#2011).

        Built by the SDK's codec from the arguments actually sent and the
        schema this client last listed for the tool, after that same schema is
        judged by the rule the batch gates apply (#2253): an invalid
        annotation, or a ``header_exposure`` block that withholds it, refuses
        the call here too, so a path that skipped the gates still sends
        nothing. A tool never listed has no headers. A null or absent value is
        omitted; a value outside printable ASCII, or with edge whitespace, is
        sent base64-wrapped, so a CR or LF never reaches a header raw.
        """
        tool = sent.get("name")
        if not isinstance(tool, str) or (schema := self._input_schemas.get(tool)) is None:
            return {}
        server = self._mcp_server_id or ""
        if find_invalid_x_mcp_header(schema) is not None:
            raise ParamHeaderRefusedError(tool, "invalid_x_mcp_header", server)
        header_map = x_mcp_header_map(schema)
        if not header_map:
            return {}
        if (refusal := mirror_refusal(self._mcp_server_id, schema)) is not None:
            raise ParamHeaderRefusedError(tool, refusal, server)
        arguments = sent.get("arguments")
        headers = mcp_param_headers(header_map, arguments if isinstance(arguments, Mapping) else {})
        for name in headers:
            lowered = name.lower()
            if (
                not name.startswith(MCP_PARAM_HEADER_PREFIX)
                or lowered in _NEVER_MIRRORED
                or lowered in self._own_headers
            ):
                raise ParamHeaderRefusedError(tool, "header_collision", server)
        return headers

    def call(
        self,
        method: str,
        params: dict[str, Any],
        timeout: float | None = None,
        *,
        session: object | None = None,
    ) -> dict[str, Any]:
        """Synchronous RPC call over HTTP; see `_call`.

        *session* is the `session` the call is for. Once the client has another,
        the call is answered as the upstream answers a session it lost, and is
        not sent (#2528). Without one the call goes on whatever session there
        is. ``initialize`` always starts a new one.

        A ``tools/list`` answer is also where this client learns each tool's
        schema, for the ``Mcp-Param-*`` headers of its calls (#2011).
        """
        # Before the CLIENT span: a refused call sends nothing (#2011). The
        # arguments are the ones sent; only `_meta` is added to the params.
        mirrored = self._param_headers(params) if method == "tools/call" else None
        if method == "initialize":
            self._session = _TransportSession()
        held = session if isinstance(session, _TransportSession) else self._session
        answer = self._call(method, params, timeout, mirrored, held)
        if method == "tools/list" and held is self._session:
            self._learn_tools(params, answer)
        return answer

    def _call(
        self,
        method: str,
        params: dict[str, Any],
        timeout: float | None,
        mirrored: dict[str, str] | None,
        session: _TransportSession,
    ) -> dict[str, Any]:
        """
        Synchronous RPC call over HTTP.

        Args:
            method: JSON-RPC method name
            params: Method parameters
            timeout: Request timeout in seconds. If None, uses configured read_timeout.
            mirrored: The ``Mcp-Param-*`` headers of a ``tools/call``, or None.
            session: The session the request is sent on.

        Returns:
            Response dictionary with either 'result' or 'error' key

        Raises:
            ClientError: If the client is closed or request fails
            TimeoutError: If the request times out
        """
        # Use configured timeout if not explicitly specified
        if timeout is None:
            timeout = self._http_config.read_timeout
        if self._closed:
            raise ClientError("client_closed")

        request_id = str(uuid.uuid4())

        # Use endpoint directly - it should already include the full MCP path
        url = self._endpoint

        logger.debug(
            "http_client_sending_request",
            method=method,
            endpoint=self._endpoint,
            request_id=request_id,
        )

        start_time = time.time()

        # Get mcp_server label for metrics (use mcp_server_id or extract from host)
        mcp_server_label = self._mcp_server_id or self._host

        try:
            # CLIENT span at the upstream boundary (OTel GenAI/MCP semconv),
            # opened before either carrier is built so the traceparent written
            # into params._meta and the headers parents the upstream's span to
            # this one. It stays open until the answer is classified, so a
            # failure read from the response ends it in ERROR too (#1277).
            with upstream_call_span(method, params) as span:
                sent_params, extra_headers = self._outbound_carriers(method, params, mirrored, session)
                if session is not self._session:
                    # Asked after the carriers are built: a new session can also
                    # change the era, which decides whether they name a session.
                    answer = _session_terminated()
                    record_upstream_outcome(span, answer)
                    return answer
                request_body = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": sent_params}
                prometheus_metrics.record_message_sent(mcp_server_label, method, len(json.dumps(request_body).encode()))
                self._served.peer_spki = None
                relay = self._post_stream_relay(sent_params, mcp_server_label)
                response = self._post_with_retry(
                    url,
                    request_body,
                    extra_headers if extra_headers else None,
                    timeout,
                    mcp_server_label,
                    relay,
                )
                self._remember_served_key(response, span)

                duration_s = time.time() - start_time
                duration_ms = duration_s * 1000
                status_code = str(response.status_code)

                self._name_session(session, response)

                # Record HTTP request metrics
                prometheus_metrics.HTTP_REQUESTS_TOTAL.inc(
                    mcp_server=mcp_server_label, method=method, status_code=status_code
                )
                prometheus_metrics.HTTP_REQUEST_DURATION_SECONDS.observe(
                    duration_s, mcp_server=mcp_server_label, method=method
                )

                # Check for SSE response (streaming)
                content_type = response.headers.get("Content-Type", "")
                if "text/event-stream" in content_type:
                    # For SSE, response body is already read by httpx
                    # Parse it directly as SSE format
                    answer = self._parse_sse_body(response.text, request_id, start_time + timeout, span, relay)
                    record_upstream_outcome(span, answer)
                    return answer

                logger.debug(
                    "http_client_response_received",
                    request_id=request_id,
                    status=response.status_code,
                    duration_ms=duration_ms,
                )

                if response.status_code == 404 and session.id is not None:
                    self._drop_session(session, request_id, method)
                    record_upstream_outcome(span, http_status=response.status_code)
                    return _session_terminated()

                if response.status_code >= 400:
                    prometheus_metrics.HTTP_ERRORS_TOTAL.inc(
                        mcp_server=mcp_server_label, error_type=f"http_{status_code}"
                    )
                    record_upstream_outcome(span, http_status=response.status_code)
                    return {"error": _http_error(response)}

                try:
                    result = response.json()
                    if isinstance(result, dict):
                        prometheus_metrics.record_message_received(
                            mcp_server_label,
                            prometheus_metrics.classify_jsonrpc_message(result),
                            len(response.content),
                        )
                    record_upstream_outcome(span, result)
                    return cast(dict[str, Any], result)
                except json.JSONDecodeError as e:
                    prometheus_metrics.HTTP_ERRORS_TOTAL.inc(
                        mcp_server=mcp_server_label, error_type="json_decode_error"
                    )
                    record_upstream_outcome(span, error=e)
                    return {
                        "error": {
                            "code": -32700,
                            "message": f"Invalid JSON response: {e}",
                        }
                    }

        except httpx.TimeoutException as e:
            duration_s = time.time() - start_time
            duration_ms = duration_s * 1000
            logger.error(
                "http_client_timeout",
                request_id=request_id,
                error=str(e),
                duration_ms=duration_ms,
            )
            # Record timeout error
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="timeout")
            prometheus_metrics.HTTP_REQUEST_DURATION_SECONDS.observe(
                duration_s, mcp_server=mcp_server_label, method=method
            )
            raise TimeoutError(f"timeout: {method} after {timeout}s") from e

        except ResponseTooLarge as e:
            logger.warning(
                "http_client_response_too_large",
                request_id=request_id,
                mcp_server=mcp_server_label,
                limit_bytes=e.limit_bytes,
            )
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="response_too_large")
            raise

        except httpx.ConnectError as e:
            duration_s = time.time() - start_time
            duration_ms = duration_s * 1000
            logger.error(
                "http_client_connection_error",
                request_id=request_id,
                error=str(e),
                duration_ms=duration_ms,
            )
            # Record connection error
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="connection_refused")
            raise ClientError(f"connection_failed: {e}") from e

        except UpstreamPeerKeyMismatchError:
            # A refusal, not a failure to wrap: the type is what the start path
            # and the gates read the reason from (ADR-030 §5).
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="peer_key_mismatch")
            raise

        except Exception as e:  # noqa: BLE001 -- infra-boundary: unexpected HTTP errors wrapped as ClientError
            duration_s = time.time() - start_time
            duration_ms = duration_s * 1000
            logger.error(
                "http_client_request_failed",
                request_id=request_id,
                error=str(e),
                duration_ms=duration_ms,
            )
            # Record generic error
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="request_failed")
            raise ClientError(f"request_failed: {e}") from e

    def _schedule_pool_replacement(self) -> None:
        age = self._http_config.max_connection_age
        if age is None or self._closed:
            return
        if self._rotation_timer is not None:
            # One schedule at a time: a replacement made early restarts the clock.
            self._rotation_timer.cancel()
        timer = threading.Timer(age, self._replace_pool)
        timer.daemon = True
        timer.name = f"mcp-pool-age-{self._mcp_server_id or self._host}"
        self._rotation_timer = timer
        timer.start()

    def _replace_pool(self) -> None:
        """Swap in a new connection pool; the MCP session lives here, not in the pool, so it is kept."""
        with self._pool_lock:
            if self._closed:
                return
            self._retired.append(self._client)
            self._client = self._create_client()
            stream = self._stream_response
            self._stream_replaced = stream is not None
            self._close_idle_retired()
        if stream is not None:
            stream.close()
        logger.info("http_client_pool_replaced", mcp_server=self._mcp_server_id or self._host)
        self._schedule_pool_replacement()

    @contextmanager
    def _lease(self) -> Iterator[httpx.Client]:
        """The current pool, held for one request so a replacement does not close it underneath."""
        with self._pool_lock:
            pool = self._client
            self._in_flight[id(pool)] = self._in_flight.get(id(pool), 0) + 1
        try:
            yield pool
        finally:
            with self._pool_lock:
                self._in_flight[id(pool)] -= 1
                if not self._in_flight[id(pool)]:
                    del self._in_flight[id(pool)]
                self._close_idle_retired()

    def _close_idle_retired(self) -> None:
        """Close every replaced pool with no request in flight. Called under `_pool_lock`."""
        for pool in [p for p in self._retired if not self._in_flight.get(id(p))]:
            self._retired.remove(pool)
            pool.close()

    def served_peer_spki(self) -> str | None:
        """The key pin of the connection that served this thread's last call, for a key-pinned upstream."""
        return cast("str | None", getattr(self._served, "peer_spki", None))

    def _remember_served_key(self, response: httpx.Response, span: Any) -> None:
        stream = (getattr(response, "extensions", None) or {}).get("network_stream")
        sock = stream.get_extra_info("socket") if stream is not None else None
        self._served.peer_spki = getattr(sock, "observed_peer_spki", None)
        if self._served.peer_spki is not None:
            span.set_attribute(Upstream.PEER_SPKI, self._served.peer_spki)

    def _parse_sse_body(
        self,
        body: str,
        request_id: str,
        deadline: float | None = None,
        span: Any = None,
        relay: _PostStreamRelay | None = None,
    ) -> dict[str, Any]:
        """
        Parse SSE response body that was already fully read.

        A body that ends without the answer but named an event id is a stream
        the upstream closed early, to be resumed (#2014): see `_resume_stream`.

        Args:
            body: Full SSE response body text
            request_id: Our request ID to match
            deadline: When the call times out, as ``time.time()``; None never resumes.
            span: The call's CLIENT span, for the key of a resumed stream.
            relay: Where the body's own progress goes (#2314), when the
                transport did not hand it on as it was read, and a resumed
                stream's; or None.

        Returns:
            JSON-RPC response dictionary
        """
        logger.debug("http_client_parsing_sse_body", request_id=request_id, body_length=len(body))

        events = _SseEventSplitter.split_text(body)
        if relay is not None and not relay.live:
            # The transport did not hand its progress on as it came (a compressed body).
            relay.feed(body.encode("utf-8"))
            relay.finish()
        answer = self._find_sse_answer(events, request_id)
        if answer is None and deadline is not None and not self.modern_envelope:
            cursor = _SseCursor()
            for event_data in events:
                cursor.read(event_data)
            if cursor.last_event_id:
                answer = self._resume_stream(request_id, cursor, deadline, span, relay)
        if answer is not None:
            return answer
        return {
            "error": {
                "code": -32000,
                "message": "SSE response did not contain valid JSON-RPC response",
            }
        }

    def _find_sse_answer(self, events: list[str], request_id: str) -> dict[str, Any] | None:
        """The answer to *request_id* among *events*, else any JSON-RPC response there, else None."""

        for event_data in events:
            if not event_data.strip():
                continue

            result = self._parse_sse_event(event_data, request_id)
            if result is not None:
                logger.debug("http_client_sse_response_found", request_id=request_id)
                return result

        # No matching response found - this might happen if server doesn't echo our ID
        # Try to find any valid JSON-RPC response
        for event_data in events:
            if not event_data.strip():
                continue
            for line in event_data.split("\n"):
                line = line.strip()
                if line.startswith("data:"):
                    data_content = line[5:].strip()
                    if data_content:
                        try:
                            msg = json.loads(data_content)
                            if "result" in msg or "error" in msg:
                                logger.debug(
                                    "http_client_sse_found_response_without_id_match",
                                    msg_id=msg.get("id"),
                                    expected_id=request_id,
                                )
                                return cast(dict[str, Any], msg)
                        except json.JSONDecodeError:
                            pass
        return None

    def _resume_stream(
        self,
        request_id: str,
        cursor: _SseCursor,
        deadline: float,
        span: Any,
        relay: _PostStreamRelay | None = None,
    ) -> dict[str, Any] | None:
        """Resume a POST's SSE stream that the upstream closed before it answered (#2014).

        Streamable HTTP lets an upstream close the stream of a request it has
        not answered yet (SEP-1699), after an event with an id and, optionally,
        a ``retry`` interval. The client waits that interval and opens a GET
        that names the last id in ``Last-Event-ID``; the answer comes there.
        Hangar read the close as the end of the call and failed it with "SSE
        response did not contain valid JSON-RPC response".

        Every wait and read stays inside the call's *deadline*: a ``retry`` that
        does not fit fails the call as a timeout at once, and a stream that
        trickles bytes is cut at the deadline. A resume that opens and closes
        again re-opens from the newer id; ``MAX_SSE_RESUME_FAILURES`` failed
        opens in a row end it. Hangar as the client only: its own server
        streams carry no priming id or ``retry`` (#2232).

        Returns:
            The answer, or None when the upstream does not offer resumption
            (404/405 on the GET) or the attempts are spent.
        """
        label = self._mcp_server_id or self._host
        failures = 0
        while failures < MAX_SSE_RESUME_FAILURES and cursor.last_event_id:
            delay = cursor.reconnect_s
            if time.time() + delay >= deadline:
                raise httpx.ReadTimeout("the upstream's SSE retry interval runs past the call's timeout")
            time.sleep(delay)
            if self._closed:
                raise ClientError("client_closed")
            headers = {"Accept": "text/event-stream", "Last-Event-ID": cursor.last_event_id}
            if not self._http_config.stateless_upstream and self._mcp_session_id:
                headers["Mcp-Session-Id"] = self._mcp_session_id
            remaining = max(deadline - time.time(), 0.001)
            timeout = httpx.Timeout(min(self._http_config.connect_timeout, remaining), read=remaining)
            logger.info("http_client_sse_resuming", mcp_server=label, request_id=request_id, delay_s=delay)
            try:
                with (
                    self._lease() as pool,
                    pool.stream("GET", self._endpoint, headers=headers, timeout=timeout) as resp,
                ):
                    if resp.status_code in (404, 405):
                        logger.info("http_client_sse_resume_unsupported", mcp_server=label, status=resp.status_code)
                        return None
                    if resp.status_code >= 300 or "text/event-stream" not in resp.headers.get("Content-Type", ""):
                        raise ClientError(f"sse_resume_rejected: HTTP {resp.status_code}")
                    failures = 0
                    for event_data in self._iter_stream_events(
                        resp, label, stop=lambda: self._closed or time.time() >= deadline, refuse_oversize=True
                    ):
                        cursor.read(event_data)
                        answer = self._parse_sse_event(event_data, request_id)
                        if answer is not None:
                            if span is not None:
                                self._remember_served_key(resp, span)
                            return answer
                        if relay is not None:
                            # The same request's stream, resumed: its progress too (#2314).
                            relay.event(event_data)
            except (UpstreamPeerKeyMismatchError, ResponseTooLarge, httpx.TimeoutException):
                raise
            except (httpx.HTTPError, ClientError) as e:
                failures += 1
                logger.warning("http_client_sse_resume_failed", mcp_server=label, error=str(e), failures=failures)
            if self._closed:
                raise ClientError("client_closed")
            if time.time() >= deadline:
                raise httpx.ReadTimeout("the upstream's resumed SSE stream did not answer before the call's timeout")
        return None

    def _parse_sse_event(self, event_data: str, request_id: str) -> dict[str, Any] | None:
        """
        Parse a single SSE event.

        Args:
            event_data: Raw SSE event data
            request_id: Our request ID to match

        Returns:
            JSON-RPC response if this event matches our request, None otherwise
        """
        data_line = None

        for line in event_data.split("\n"):
            line = line.strip()
            if line.startswith("data:"):
                # Handle both "data: {...}" and "data:{...}"
                data_content = line[5:].strip()
                if data_content:
                    data_line = data_content

        if not data_line:
            return None

        try:
            msg = json.loads(data_line)

            # Check if this is our response - compare string representations
            msg_id = msg.get("id")
            if msg_id is not None and str(msg_id) == str(request_id):
                return cast(dict[str, Any], msg)

            # Log other messages (notifications, etc.)
            logger.debug("http_client_sse_notification", message_id=msg_id, expected_id=request_id)
            return None

        except json.JSONDecodeError:
            # The upstream's text only at DEBUG (#1276 R7, #2282).
            logger.warning("http_client_sse_invalid_json", length=len(data_line))
            logger.debug("http_client_sse_invalid_json_text", data=data_line[:100])
            return None

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification: no id, no response to correlate.

        The counterpart to :meth:`call`, and until #881 there was no such thing
        on either transport -- both mint a request id unconditionally and then
        block on the matching response, so a notification could not be expressed
        at all. That is why the MCP lifecycle was never finished (see
        ``McpServer._perform_mcp_handshake``).

        Streamable HTTP answers a notification with ``202 Accepted`` and an
        empty body. Any 2xx is accepted; anything else is logged and raised,
        because a notification that did not arrive is worth knowing about even
        though there is no result to return.

        Carries the same protocol ``_meta``, trace context and session header a
        request does, so the era gate applies here too: a legacy connection must
        not be sent the 2026-07-28 envelope, and ``modern_envelope`` says so.

        Args:
            method: JSON-RPC method name, e.g. ``notifications/initialized``.
            params: Method parameters. Empty when omitted.

        Raises:
            ClientError: If the client is closed, the request fails, or the
                upstream answers non-2xx.
        """
        if self._closed:
            raise ClientError("client_closed")

        mcp_server_label = self._mcp_server_id or self._host
        try:
            # Carriers built inside the CLIENT span, as in `call`, and the
            # status read inside it; the rejection is still raised below.
            with upstream_call_span(method, params) as span:
                sent_params, headers = self._outbound_carriers(method, params)
                body = {"jsonrpc": "2.0", "method": method, "params": sent_params}
                prometheus_metrics.record_message_sent(mcp_server_label, method, len(json.dumps(body).encode()))
                with self._lease() as pool:
                    response = pool.post(
                        self._endpoint,
                        json=body,
                        headers=headers or None,
                        timeout=self._http_config.read_timeout,
                    )
                if response.status_code >= 300:
                    record_upstream_outcome(span, http_status=response.status_code)
        except UpstreamPeerKeyMismatchError:
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="peer_key_mismatch")
            raise
        except Exception as e:  # noqa: BLE001 -- infra-boundary: transport failure wrapped as ClientError
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="notify_failed")
            logger.error("http_client_notify_failed", method=method, error=str(e))
            raise ClientError(f"notify_failed: {e}") from e

        if response.status_code >= 300:
            prometheus_metrics.HTTP_ERRORS_TOTAL.inc(
                mcp_server=mcp_server_label, error_type=f"notify_http_{response.status_code}"
            )
            raise ClientError(f"notify_rejected: HTTP {response.status_code}")

        logger.debug("http_client_notification_sent", method=method, status=response.status_code)

    def start_notification_stream(self, on_message: Callable[[dict[str, Any]], None]) -> None:
        """Open and hold the standing ``GET`` stream for server-initiated messages (#882).

        Streamable HTTP gives an upstream two ways to reach its client: the SSE
        body of a POST response, and a standing ``GET`` stream. Until this
        existed we opened neither for anything but request/response, so every
        unprompted server message -- ``notifications/progress``,
        ``notifications/tools/list_changed``, the upstream's own log lines --
        was silently unreachable.

        The stream is read on a daemon thread and reconnects with backoff while
        the client is open. An upstream that answers the ``GET`` with 404/405
        does not offer the channel; that is a normal answer, logged once, and
        the thread exits rather than hammering it.

        Args:
            on_message: Called with each decoded JSON-RPC message from the
                stream. Exceptions it raises are logged, not propagated -- a bad
                handler must not kill the channel.
        """
        if self._closed:
            return
        # Kept with or without a GET stream: a POST body's own progress goes
        # to the same handler (#2314), and a stateless upstream has no other.
        self._on_message = on_message
        if self._sse_thread is not None:
            return
        if self.modern_envelope:
            # 2026-07-28 has no standalone GET stream: it needs a session, and a
            # stateless connection has none (the SDK client skips it the same way).
            logger.info("http_client_get_stream_skipped_stateless", mcp_server=self._mcp_server_id or self._host)
            return
        self._sse_running = True
        self._sse_thread = threading.Thread(
            target=self._notification_stream_loop,
            args=(on_message,),
            name=f"mcp-get-stream-{self._mcp_server_id or self._host}",
            daemon=True,
        )
        self._sse_thread.start()

    def _notification_stream_loop(self, on_message: Callable[[dict[str, Any]], None]) -> None:
        mcp_server_label = self._mcp_server_id or self._host
        backoff = 1.0
        # Across reconnects: the stream resumes after the last event it carried,
        # and waits the upstream's `retry` before it re-opens (#2014).
        cursor = _SseCursor()
        while self._sse_running and not self._closed:
            try:
                headers = {"Accept": "text/event-stream"}
                if cursor.last_event_id:
                    headers["Last-Event-ID"] = cursor.last_event_id
                if not self._http_config.stateless_upstream and self._mcp_session_id:
                    headers["Mcp-Session-Id"] = self._mcp_session_id
                # read=None: this stream is MEANT to sit idle between events.
                timeout = httpx.Timeout(connect=self._http_config.connect_timeout, read=None, write=None, pool=None)
                with self._client.stream("GET", self._endpoint, headers=headers, timeout=timeout) as response:
                    self._stream_response = response
                    if response.status_code in (404, 405):
                        logger.info(
                            "http_client_get_stream_unsupported",
                            mcp_server=mcp_server_label,
                            status=response.status_code,
                        )
                        return
                    if response.status_code >= 300:
                        raise ClientError(f"get_stream_rejected: HTTP {response.status_code}")
                    logger.info("http_client_get_stream_open", mcp_server=mcp_server_label)
                    backoff = 1.0
                    self._read_stream_events(response, on_message, mcp_server_label, cursor)
                if self._stream_replaced:
                    self._stream_replaced = False
                elif self._sse_stop.wait(cursor.reconnect_s):
                    # The upstream closed the stream: a normal end, re-opened
                    # after its `retry`, where it re-opened at once before.
                    return
            except UpstreamPeerKeyMismatchError as e:
                # Terminal for this client: every reconnect would end at the same
                # unlisted key. The stream opens again with the next client.
                prometheus_metrics.HTTP_ERRORS_TOTAL.inc(mcp_server=mcp_server_label, error_type="peer_key_mismatch")
                logger.warning(
                    "http_client_get_stream_refused",
                    mcp_server=mcp_server_label,
                    failure_code=e.failure_code,
                    observed_peer_spki=e.observed_peer_spki,
                )
                return
            except Exception as e:  # noqa: BLE001 -- the channel outlives any single transport failure
                if not self._sse_running or self._closed:
                    return
                if self._stream_replaced:
                    # Closed by a pool replacement, not by a failure: re-open on
                    # the new pool at once, without the failure backoff.
                    self._stream_replaced = False
                    continue
                logger.warning(
                    "http_client_get_stream_error",
                    mcp_server=mcp_server_label,
                    error=str(e),
                    retry_in_s=max(backoff, cursor.retry_s or 0.0),
                )
                if self._sse_stop.wait(max(backoff, cursor.retry_s or 0.0)):
                    return
                backoff = min(backoff * 2, 30.0)

    def _read_stream_events(
        self,
        response: httpx.Response,
        on_message: Callable[[dict[str, Any]], None],
        mcp_server_label: str,
        cursor: _SseCursor | None = None,
    ) -> None:
        """Dispatch each event of the standing GET stream, none of them held past the read limit (#1613).

        The stream has no end, so the limit bounds each event, not the stream.
        An event past it is dropped as it is read, up to the blank line that
        ends it, where the framing is back in step; it answered no request.
        """
        for event_data in self._iter_stream_events(
            response, mcp_server_label, stop=lambda: not self._sse_running or self._closed, refuse_oversize=False
        ):
            if cursor is not None:
                cursor.read(event_data)
            self._dispatch_stream_event(event_data, on_message, mcp_server_label)

    def _iter_stream_events(
        self, response: httpx.Response, mcp_server_label: str, *, stop: Callable[[], bool], refuse_oversize: bool
    ) -> Iterator[str]:
        """Each event of an open SSE stream, none of them held past the read limit (#1613).

        *stop* is asked before each chunk. An event past the limit fails the
        read with `ResponseTooLarge` when *refuse_oversize*, as a POST's answer
        would; otherwise it is dropped as it is read, up to the blank line that
        ends it, where the framing is back in step.
        """
        splitter = _SseEventSplitter()

        def on_oversize(limit: int) -> None:
            self._oversized_event(mcp_server_label, limit, refuse_oversize)

        for chunk in response.iter_bytes():
            if stop():
                return
            yield from splitter.feed(chunk, limit=self._read_limit(), on_oversize=on_oversize)
        if not stop():
            yield from splitter.finish(limit=self._read_limit(), on_oversize=on_oversize)

    def _oversized_event(self, mcp_server_label: str, limit: int, refuse: bool) -> None:
        logger.warning("http_client_stream_event_too_large", mcp_server=mcp_server_label, limit_bytes=limit)
        if refuse:
            raise ResponseTooLarge(limit, self._mcp_server_id or "")

    def _dispatch_stream_event(
        self,
        event_data: str,
        on_message: Callable[[dict[str, Any]], None],
        mcp_server_label: str,
    ) -> None:
        data = _sse_data(event_data)
        if not data:
            return
        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            logger.warning("http_client_get_stream_invalid_json", mcp_server=mcp_server_label, data=data[:100])
            return
        if not isinstance(msg, dict):
            return
        self._hand_on(msg, on_message, mcp_server_label, len(data))

    def _hand_on(
        self, msg: dict[str, Any], on_message: Callable[[dict[str, Any]], None], mcp_server_label: str, size: int
    ) -> None:
        """Give one upstream-initiated message to *on_message*, behind the handler's fault barrier."""
        prometheus_metrics.record_message_received(
            mcp_server_label, prometheus_metrics.classify_jsonrpc_message(msg), size
        )
        try:
            on_message(msg)
        except Exception as e:  # noqa: BLE001 -- a bad handler must not kill the channel
            logger.error(
                "http_client_stream_handler_failed",
                mcp_server=mcp_server_label,
                method=msg.get("method"),
                error=str(e),
            )

    def is_alive(self) -> bool:
        """Check if the HTTP client connection is alive.

        For HTTP, we consider the client alive if:
        - Not explicitly closed
        """
        if self._closed:
            return False

        return True

    def close(self) -> None:
        """
        Close the HTTP client and release resources.
        Safe to call multiple times.
        """
        if self._closed:
            return

        self._closed = True

        # Stop SSE reader if running
        self._sse_running = False
        self._sse_stop.set()

        # SEP-2567 leftover duty (#882): a legacy session-based upstream gave us
        # a session; abandoning it leaves server-side resources held until its
        # own timer expires, and a restarting gateway accumulates them. A modern
        # stateless upstream has no session, so this is skipped entirely. A
        # teardown must not fail a shutdown -- log and move on.
        if self._mcp_session_id and not self._http_config.stateless_upstream:
            try:
                self._client.delete(
                    self._endpoint,
                    headers={"Mcp-Session-Id": self._mcp_session_id},
                    timeout=5.0,
                )
                logger.debug("http_client_session_deleted", session_id=self._mcp_session_id)
            except Exception as e:  # noqa: BLE001 -- fault-barrier: teardown must not fail a shutdown
                logger.warning("http_client_session_delete_failed", error=str(e))

        if self._rotation_timer is not None:
            self._rotation_timer.cancel()

        # Close httpx client, and any replaced pool still finishing a request
        with self._pool_lock:
            pools = [self._client, *self._retired]
            self._retired.clear()
        for pool in pools:
            try:
                pool.close()
            except Exception as e:  # noqa: BLE001 -- fault-barrier: close cleanup must not propagate
                logger.debug("http_client_close_error", error=str(e))

        # Clean up pending requests
        with self._pending_lock:
            for pending in self._pending.values():
                pending.result_queue.put({"error": {"code": -1, "message": "client_closed"}})
            self._pending.clear()

        logger.info("http_client_closed", endpoint=self._endpoint)

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()

    @property
    def endpoint(self) -> str:
        """Get the endpoint URL."""
        return self._endpoint
