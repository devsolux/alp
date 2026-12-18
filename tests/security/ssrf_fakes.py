"""Fakes for the outbound-request guard tests. Nothing leaves the machine.

* :class:`RebindingResolver` stands in for :func:`socket.getaddrinfo` and
  answers each lookup of a name with the next address it was given, like a
  DNS server that rebinds a name between the guard's check and the connect.
* :class:`FakeNetwork` replaces httpcore's socket connect. It records every
  address ALP connects to, the TLS server name and the bytes it sends, and
  answers with a canned HTTP/1.1 response.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any

import httpcore
import pytest


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    return True


class RebindingResolver:
    """``getaddrinfo`` that answers lookup *n* of a name with ``answers[n]``.

    The last answer repeats. IP literals resolve to themselves and are not
    counted, so the stub can stay installed while sockets are opened.
    """

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.lookups: list[str] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> RebindingResolver:
        monkeypatch.setattr(socket, "getaddrinfo", self)
        return self

    def __call__(
        self,
        host: Any,
        port: Any,
        family: int = 0,
        type: int = 0,
        proto: int = 0,
        flags: int = 0,
    ) -> list[tuple[Any, ...]]:
        name = host.decode("ascii") if isinstance(host, bytes) else str(host)
        if _is_ip(name):
            address = name
        else:
            address = self.answers[min(len(self.lookups), len(self.answers) - 1)]
            self.lookups.append(name)
        port_number = int(port or 0)
        if ":" in address:
            return [
                (
                    socket.AF_INET6,
                    socket.SOCK_STREAM,
                    socket.IPPROTO_TCP,
                    "",
                    (address, port_number, 0, 0),
                )
            ]
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port_number),
            )
        ]


def http_response(
    status: int = 200,
    body: bytes = b"ok",
    headers: dict[str, str] | None = None,
) -> bytes:
    """A complete HTTP/1.1 response that closes its connection."""
    lines = [f"HTTP/1.1 {status} Status"]
    merged = {"Content-Length": str(len(body)), "Connection": "close"}
    merged.update(headers or {})
    lines.extend(f"{name}: {value}" for name, value in merged.items())
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body


class FakeNetwork:
    """Replaces httpcore's TCP connect; records what ALP connects to.

    *respond* maps the connected (address, port) to the raw response bytes;
    by default every connection answers ``200 ok``.
    """

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        respond: Callable[[str, int], bytes] | None = None,
    ) -> None:
        self.connects: list[tuple[str, int]] = []
        self.server_names: list[str | None] = []
        self.sent = b""
        self._respond = respond or (lambda address, port: http_response())
        network = self

        class _Stream(httpcore.MockStream):
            def write(self, buffer: bytes, timeout: float | None = None) -> None:
                network.sent += buffer

            def start_tls(
                self,
                ssl_context: Any,
                server_hostname: str | None = None,
                timeout: float | None = None,
            ) -> httpcore.NetworkStream:
                network.server_names.append(server_hostname)
                return self

        def connect_tcp(
            _backend: Any,
            host: str,
            port: int,
            timeout: float | None = None,
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> httpcore.NetworkStream:
            network.connects.append((host, port))
            return _Stream([network._respond(host, port)])

        monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", connect_tcp)
