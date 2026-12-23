"""SSRF protection — block requests to private IPs and cloud metadata endpoints.

Two layers work together:

* :func:`check_ssrf` judges a URL before the request is sent (Rust backend,
  pure-Python fallback). It gives the caller a clear reason to show.
* :func:`guarded_client` judges every address the HTTP client connects to.
  Its transport resolves the host once per connection, refuses private and
  metadata answers, and connects to exactly the address it checked, so a DNS
  server that answers differently a moment later (DNS rebinding) cannot move
  the connection. It never uses a proxy, which would resolve and connect on
  ALP's behalf where neither check can see.

:func:`read_capped` reads a streamed response body up to a byte limit.
"""

from __future__ import annotations

import ipaddress
import os
import socket
from typing import Any

import httpx

# Cloud metadata endpoints to block
_BLOCKED_HOSTS = frozenset(
    {
        "169.254.169.254",  # AWS/GCP/Azure metadata
        "metadata.google.internal",
        "metadata.google.com",
        "100.100.100.200",  # Alibaba Cloud metadata
    }
)

_BLOCKED_CIDR = [
    ipaddress.ip_network("0.0.0.0/8"),  # current network — routes to localhost on Linux
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),  # link-local
    # Shared address space (CGNAT). Alibaba's metadata service lives here
    # (100.100.100.200), so a hostname resolving into this range must be
    # blocked, not only the literal address in _BLOCKED_HOSTS.
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("192.0.0.0/24"),  # IETF protocol assignments
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("224.0.0.0/4"),  # multicast
    ipaddress.ip_network("240.0.0.0/4"),  # reserved (incl. 255.255.255.255)
    ipaddress.ip_network("255.255.255.255/32"),  # broadcast
    ipaddress.ip_network("::/128"),  # IPv6 unspecified
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use translation, RFC 8215
    ipaddress.ip_network("fc00::/7"),  # unique local
    ipaddress.ip_network("fe80::/10"),  # link-local v6
    ipaddress.ip_network("ff00::/8"),  # IPv6 multicast
]

# IANA lists these two protocol anycast endpoints as globally reachable.
_PUBLIC_PROTOCOL_IPS = frozenset(
    ipaddress.ip_address(ip) for ip in ("192.0.0.9", "192.0.0.10")
)


def _embedded_ipv4(addr: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """Return the embedded IPv4 for IPv4-mapped (`::ffff:a.b.c.d`),
    IPv4-compatible (`::a.b.c.d`, deprecated), NAT64 (`64:ff9b::/96`) and
    6to4 (`2002::/16`) IPv6 addresses, else None.
    Excludes `::` and `::1` so they remain classified as IPv6.
    """
    mapped = addr.ipv4_mapped
    if mapped is not None:
        return mapped
    packed = addr.packed
    # NAT64 well-known prefix (RFC 6052): IPv4 in the last 32 bits.
    if packed[:12] == bytes.fromhex("0064ff9b0000000000000000"):
        return ipaddress.IPv4Address(packed[12:])
    # 6to4 (RFC 3056): IPv4 in bits 16-47.
    if packed[:2] == b"\x20\x02":
        return ipaddress.IPv4Address(packed[2:6])
    # IPv4-compatible (RFC 4291 §2.5.5.1) — first 80 bits zero, next 16 bits
    # zero, embedded in last 32. Skip `::` (unspecified) and `::1` (loopback).
    if (
        packed[:12] == b"\x00" * 12
        and addr != ipaddress.IPv6Address("::")
        and addr != ipaddress.IPv6Address("::1")
    ):
        return ipaddress.IPv4Address(packed[12:])
    return None


def is_private_ip(ip_str: str) -> bool:
    """Check if an IP address is private/reserved."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    # Normalize IPv4-mapped / IPv4-compatible IPv6 to the embedded IPv4 so
    # the IPv4 private-range CIDRs apply. Without this, e.g. ::ffff:127.0.0.1
    # bypasses the loopback / RFC1918 checks.
    if isinstance(addr, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(addr)
        if embedded is not None:
            addr = embedded
    return addr not in _PUBLIC_PROTOCOL_IPS and any(
        addr in net for net in _BLOCKED_CIDR
    )


def check_ssrf(url: str) -> str | None:
    """Check a URL for SSRF vulnerabilities.

    Prefers the Rust backend, but falls back to the pure-Python
    implementation when the compiled extension is unavailable. The SSRF
    guard is security-critical, so it must never be silently skipped — or
    crash with ``ImportError`` — merely because Rust was not built.

    Both backends refuse URL text that HTTP clients parse differently
    (userinfo, a backslash or whitespace in the authority, control
    characters), and block a host that does not resolve unless
    ``ALP_SSRF_FAIL_OPEN`` is set. A caller that fetches with httpx checks
    :func:`httpx_url` of the URL and then fetches exactly that string.
    """
    from alp._rust_bridge import RUST_AVAILABLE, get_rust_module

    if RUST_AVAILABLE:
        return get_rust_module().check_ssrf(url)
    return _check_ssrf_python(url)


def httpx_url(url: str | httpx.URL) -> str:
    """Return *url* exactly as httpx will request it.

    The SSRF guard must judge the same host the client connects to. Parse
    once with httpx, check the returned string, then send that string, never
    the original text. Raises :class:`ValueError` for a URL httpx rejects.
    """
    try:
        return str(httpx.URL(url))
    except (httpx.InvalidURL, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid URL: {exc}") from None


def _raw_authority(url: str) -> str:
    """The authority as RFC 3986 delimits it (see the Rust ``raw_authority``)."""
    _, sep, rest = url.partition(":")
    if not sep:
        return ""
    rest = rest.removeprefix("//")
    for index, char in enumerate(rest):
        if char in "/?#":
            return rest[:index]
    return rest


def _ambiguous_url(url: str) -> str | None:
    """Reject URL text that WHATWG and RFC 3986 parsers read differently.

    ``http://8.8.8.8\\@127.0.0.1/`` is host 8.8.8.8 to a WHATWG parser and
    127.0.0.1 to httpx. Mirrors ``ambiguous_url`` in the Rust guard.
    """
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in url):
        return "URL contains control characters"
    authority = _raw_authority(url)
    if "\\" in authority:
        return "URL authority contains a backslash"
    if "@" in authority:
        return "URL must not contain credentials (user@host)"
    if any(char.isspace() for char in authority):
        return "URL authority contains whitespace"
    return None


def _fail_open() -> bool:
    return os.environ.get("ALP_SSRF_FAIL_OPEN", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _check_ssrf_python(url: str) -> str | None:
    """Pure-Python SSRF check — fallback used when the Rust extension is
    unavailable (e.g. an install without the compiled backend)."""
    from urllib.parse import urlparse

    ambiguous = _ambiguous_url(url)
    if ambiguous:
        return ambiguous
    try:
        parsed = urlparse(url)
    except ValueError:
        return "Invalid URL"
    # A fully qualified name may end in a dot ("metadata.google.internal.");
    # it resolves like the name without one, so compare it without.
    hostname = (parsed.hostname or "").rstrip(".")
    if not hostname:
        return "No hostname in URL"

    # Check blocked hosts
    if hostname in _BLOCKED_HOSTS:
        return f"Blocked host: {hostname} (cloud metadata endpoint)"

    # If the hostname is itself an IP literal, classify it directly.
    # Required so IPv6 literals (including IPv4-mapped forms) get checked
    # without going through DNS, and so the metadata-host comparison
    # catches forms like ::ffff:169.254.169.254.
    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None
    if literal is not None:
        if isinstance(literal, ipaddress.IPv6Address):
            embedded = _embedded_ipv4(literal)
            if embedded is not None:
                mapped_str = str(embedded)
                if mapped_str in _BLOCKED_HOSTS:
                    return f"Blocked host: {mapped_str} (cloud metadata endpoint)"
        if is_private_ip(hostname):
            return f"URL resolves to private IP: {hostname}"
        return None

    # Catch IPv4 "in disguise": decimal (2130706433), hex (0x7f000001),
    # octal, and short-dotted (127.1) forms are rejected by
    # ``ipaddress.ip_address`` above but ARE accepted by the C resolver the
    # HTTP client ultimately uses, so they'd otherwise slip past the DNS
    # branch and reach loopback/metadata. ``inet_aton`` mirrors that resolver.
    disguised = _disguised_ipv4(hostname)
    if disguised is not None:
        disguised_str = str(disguised)
        if disguised_str in _BLOCKED_HOSTS:
            return f"Blocked host: {disguised_str} (cloud metadata endpoint)"
        if is_private_ip(disguised_str):
            return f"URL resolves to private IP: {disguised_str}"
        return None

    # DNS resolution check
    try:
        resolved = socket.getaddrinfo(
            hostname,
            None,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
        )
    except (socket.gaierror, UnicodeError):
        resolved = []
    if not resolved:
        # Fail CLOSED: an unresolvable name must not be waved through. On an
        # exposed server, a permissive fallback is an SSRF hole; a legitimate
        # transient DNS failure is better surfaced as a block than as a
        # silent bypass. Override with ALP_SSRF_FAIL_OPEN=1 only for
        # trusted, non-exposed local use.
        if _fail_open():
            return None
        return f"Could not resolve host (blocked, fail-closed): {hostname}"

    for family, stype, proto, canonname, sockaddr in resolved:
        ip = sockaddr[0]
        if is_private_ip(ip):
            return f"URL resolves to private IP: {ip}"

    return None  # Safe


def _disguised_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Return the canonical IPv4 for a non-standard textual form, else None.

    Uses ``socket.inet_aton``, which — like glibc's resolver — accepts decimal
    (``2130706433``), hex (``0x7f000001``), octal, and short-dotted (``127.1``)
    encodings of an IPv4 address. Plain dotted-quad and non-IP hostnames return
    None (dotted-quad is already handled by ``ipaddress.ip_address``).
    """
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    # inet_aton also accepts canonical dotted-quad; that path is already
    # covered by the ip_address() literal check, so only report when the
    # input text differs from the canonical form (i.e. it was "disguised").
    addr = ipaddress.IPv4Address(packed)
    if str(addr) == host:
        return None
    return addr


# ── Connect-time guard ───────────────────────────────────────────────


class SSRFBlockedError(httpx.ConnectError):
    """The guarded transport refused to connect to an address.

    A subclass of :class:`httpx.ConnectError`, so code that handles a failed
    connection also handles a refused one, and a request never falls through
    to an unguarded retry.
    """


def connect_addresses(host: str, port: int) -> list[str]:
    """Resolve *host* once and return the addresses a connection may use.

    Raises :class:`SSRFBlockedError` when *host* is a cloud-metadata name or
    when any answer is private, reserved or not an IP address, the same rule
    :func:`check_ssrf` applies to a URL. A host that does not resolve raises
    :class:`httpx.ConnectError`: there is nothing to connect to, so
    ``ALP_SSRF_FAIL_OPEN`` does not apply here. The caller connects to the
    returned addresses, never to the name, so the address checked is the
    address connected to.
    """
    name = host.strip("[]").rstrip(".").lower()
    if name in _BLOCKED_HOSTS:
        raise SSRFBlockedError(f"Blocked host: {name} (cloud metadata endpoint)")
    try:
        answers = socket.getaddrinfo(name, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        answers = []
    addresses: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in answers:
        address = str(sockaddr[0])
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise SSRFBlockedError(
                f"{name} resolved to an address the guard cannot classify: {address!r}"
            ) from None
        if is_private_ip(address):
            raise SSRFBlockedError(f"{name} resolves to private IP: {address}")
        if address not in addresses:
            addresses.append(address)
    if not addresses:
        raise httpx.ConnectError(f"Could not resolve host: {name}")
    return addresses


class _GuardedNetworkBackend:
    """An httpcore network backend that connects only to checked addresses.

    It wraps the pool's own backend and replaces the host name httpcore asks
    for with the addresses :func:`connect_addresses` approved, tried in the
    resolver's order as :func:`socket.create_connection` would. TLS is set up
    afterwards by httpcore with the host name as SNI and for the certificate
    check, so only the socket address changes.
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        addresses = connect_addresses(host, port)
        for address in addresses[:-1]:
            try:
                return self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception:  # the next address may answer
                continue
        return self._inner.connect_tcp(
            addresses[-1],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> Any:
        raise SSRFBlockedError("The guarded transport does not connect to sockets")

    def sleep(self, seconds: float) -> None:
        self._inner.sleep(seconds)


class SSRFGuardTransport(httpx.HTTPTransport):
    """An httpx transport that connects only to addresses the guard approved.

    Each new connection resolves its host once, is refused when any answer is
    private, reserved or a cloud-metadata address, and opens its socket to one
    of the checked addresses. The URL keeps its host name, so the ``Host``
    header, TLS SNI and the certificate check use the name as usual. A pooled
    connection is reused only for the same scheme, host and port.

    The transport has no proxy and no Unix socket: a proxy resolves and
    connects on ALP's behalf, so neither check would see the destination.
    """

    def __init__(self) -> None:
        super().__init__()
        pool = getattr(self, "_pool", None)
        inner = getattr(pool, "_network_backend", None)
        if inner is None or not callable(getattr(inner, "connect_tcp", None)):
            # Fail closed: without the backend the transport would connect to
            # whatever the name resolves to at connect time.
            raise RuntimeError(
                "This httpx release does not expose the connection pool's "
                "network backend, so the SSRF guard cannot pin connections"
            )
        pool._network_backend = _GuardedNetworkBackend(inner)


_GUARD_OWNED_OPTIONS = frozenset(
    {"transport", "mounts", "proxy", "trust_env", "follow_redirects"}
)


def guarded_client(**kwargs: Any) -> httpx.Client:
    """Return an httpx client for a URL chosen by a model, a page or a server.

    The client connects through :class:`SSRFGuardTransport`, ignores the
    ``HTTP_PROXY``/``HTTPS_PROXY``/``ALL_PROXY`` environment variables
    (``trust_env=False``) and does not follow redirects: the caller follows
    them and checks every hop with ``check_ssrf(httpx_url(...))``. Other
    keyword arguments go to :class:`httpx.Client`.
    """
    owned = _GUARD_OWNED_OPTIONS.intersection(kwargs)
    if owned:
        raise TypeError(f"guarded_client sets {', '.join(sorted(owned))} itself")
    return httpx.Client(
        transport=SSRFGuardTransport(),
        trust_env=False,
        follow_redirects=False,
        **kwargs,
    )


# ── Response size cap ────────────────────────────────────────────────


def _size_text(size: int) -> str:
    for unit, scale in (("MB", 1_048_576), ("KB", 1024)):
        if size >= scale and size % scale == 0:
            return f"{size // scale} {unit}"
    return f"{size} bytes"


class ResponseTooLargeError(ValueError):
    """A response body is larger than the caller's limit."""

    def __init__(self, limit: int) -> None:
        super().__init__(
            f"Response body is larger than {_size_text(limit)}; ALP stopped reading it."
        )
        self.limit = limit


def read_capped(response: httpx.Response, limit: int) -> bytes:
    """Return the decoded body of a streamed *response*, at most *limit* bytes.

    Raises :class:`ResponseTooLargeError` as soon as the body is known to be
    larger: from ``Content-Length`` when the body is not compressed, else
    once the decoded chunks pass the limit. The length in a HEAD response is
    that of the body GET would send, so it does not count. Open the response with
    ``client.send(request, stream=True)`` or ``client.stream(...)``: a
    response read whole has already spent the memory this protects.
    """
    coding = response.headers.get("content-encoding", "").strip().lower()
    declared = response.headers.get("content-length", "").strip()
    if coding in ("", "identity") and declared.isdigit() and int(declared) > limit:
        if response.request.method != "HEAD":
            raise ResponseTooLargeError(limit)
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > limit:
            raise ResponseTooLargeError(limit)
        chunks.append(chunk)
    return b"".join(chunks)


__all__ = [
    "ResponseTooLargeError",
    "SSRFBlockedError",
    "SSRFGuardTransport",
    "check_ssrf",
    "connect_addresses",
    "guarded_client",
    "httpx_url",
    "is_private_ip",
    "read_capped",
]
