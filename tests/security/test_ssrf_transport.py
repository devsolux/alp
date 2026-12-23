"""Connect-time SSRF guard: pinned addresses, no proxies, capped bodies.

Security regressions for three gaps the URL check alone left open:

* DNS rebinding: the check and the connect each resolved the name, so a DNS
  server could answer with a public address first and loopback second.
* Proxy variables: ``HTTP(S)_PROXY``/``ALL_PROXY`` sent a request through a
  proxy that resolves and connects where the guard cannot see.
* Unbounded bodies: responses were read whole before any size check.
"""

from __future__ import annotations

import gzip
from collections.abc import Iterator
from contextlib import contextmanager

import httpx
import pytest

from alp.security.ssrf import (
    ResponseTooLargeError,
    SSRFBlockedError,
    SSRFGuardTransport,
    _check_ssrf_python,
    connect_addresses,
    guarded_client,
    read_capped,
)
from tests.security.ssrf_fakes import FakeNetwork, RebindingResolver, http_response

PUBLIC = "93.184.216.34"


class TestDnsRebinding:
    def test_the_connection_uses_the_checked_address(self, monkeypatch):
        """One lookup per connection; the socket gets that exact address."""
        resolver = RebindingResolver(PUBLIC, "127.0.0.1").install(monkeypatch)
        network = FakeNetwork(monkeypatch)

        with guarded_client(timeout=5) as client:
            response = client.get("http://rebind.example/data")

        assert response.text == "ok"
        assert resolver.lookups == ["rebind.example"]
        assert network.connects == [(PUBLIC, 80)]

    def test_a_rebound_answer_after_the_check_is_refused(self, monkeypatch):
        """The URL check sees a public answer, the connect sees loopback."""
        resolver = RebindingResolver(PUBLIC, "127.0.0.1").install(monkeypatch)
        network = FakeNetwork(monkeypatch)

        assert _check_ssrf_python("http://rebind.example/") is None
        with guarded_client(timeout=5) as client:
            with pytest.raises(SSRFBlockedError, match="private IP: 127.0.0.1"):
                client.get("http://rebind.example/")

        assert resolver.lookups == ["rebind.example", "rebind.example"]
        assert network.connects == []

    def test_tls_keeps_the_host_name(self, monkeypatch):
        RebindingResolver(PUBLIC).install(monkeypatch)
        network = FakeNetwork(monkeypatch)

        with guarded_client(timeout=5) as client:
            client.get("https://api.example.com/v1")

        assert network.connects == [(PUBLIC, 443)]
        assert network.server_names == ["api.example.com"]
        assert b"\r\nHost: api.example.com\r\n" in network.sent

    @pytest.mark.parametrize(
        "answers",
        [
            ("127.0.0.1",),
            ("169.254.169.254",),
            ("100.100.100.200",),
            ("::ffff:10.0.0.1",),
            ("fe80::1%en0",),
        ],
    )
    def test_private_answers_are_refused(self, monkeypatch, answers):
        RebindingResolver(*answers).install(monkeypatch)
        network = FakeNetwork(monkeypatch)

        with guarded_client(timeout=5) as client:
            with pytest.raises(SSRFBlockedError, match="private IP"):
                client.get("http://internal.example/")
        assert network.connects == []

    def test_one_private_answer_among_public_ones_is_refused(self, monkeypatch):
        """Like check_ssrf: a mixed answer is refused, not filtered."""

        def resolve(host, port, *args, **kwargs):
            return [
                (2, 1, 6, "", (PUBLIC, port)),
                (2, 1, 6, "", ("10.0.0.5", port)),
            ]

        monkeypatch.setattr("socket.getaddrinfo", resolve)
        with pytest.raises(SSRFBlockedError, match="10.0.0.5"):
            connect_addresses("mixed.example", 80)

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1:8000/v1/approvals/pending",
            "http://[::1]/",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://2130706433/",
            "http://metadata.google.internal/computeMetadata/v1/",
        ],
    )
    def test_literal_and_metadata_hosts_are_refused_at_connect(self, monkeypatch, url):
        """The transport does not rely on the URL check having run."""
        network = FakeNetwork(monkeypatch)
        with guarded_client(timeout=5) as client:
            with pytest.raises(SSRFBlockedError):
                client.get(url)
        assert network.connects == []

    def test_an_unresolvable_host_is_a_connect_error(self, monkeypatch):
        def fail(*args, **kwargs):
            raise OSError("no such host")

        monkeypatch.setattr("socket.getaddrinfo", fail)
        monkeypatch.setenv("ALP_SSRF_FAIL_OPEN", "1")
        with pytest.raises(httpx.ConnectError, match="Could not resolve"):
            connect_addresses("nowhere.example", 443)

    def test_the_next_checked_address_is_tried(self, monkeypatch):
        def resolve(host, port, *args, **kwargs):
            return [
                (2, 1, 6, "", ("93.184.216.1", port)),
                (2, 1, 6, "", ("93.184.216.2", port)),
            ]

        monkeypatch.setattr("socket.getaddrinfo", resolve)
        network = FakeNetwork(monkeypatch)
        import httpcore

        patched = httpcore.SyncBackend.connect_tcp

        def first_refuses(backend, host, port, **kwargs):
            if host == "93.184.216.1":
                raise httpcore.ConnectError("refused")
            return patched(backend, host, port, **kwargs)

        monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", first_refuses)
        with guarded_client(timeout=5) as client:
            assert client.get("http://two.example/").text == "ok"
        assert network.connects == [("93.184.216.2", 80)]

    def test_unix_sockets_are_refused(self):
        transport = SSRFGuardTransport()
        backend = transport._pool._network_backend
        with pytest.raises(SSRFBlockedError):
            backend.connect_unix_socket("/var/run/docker.sock")

    def test_the_transport_fails_closed_without_the_pool_backend(self, monkeypatch):
        """If httpx stops exposing the backend, refuse to build the client."""

        def no_pool(self, *args, **kwargs):
            pass

        monkeypatch.setattr(httpx.HTTPTransport, "__init__", no_pool)
        with pytest.raises(RuntimeError, match="cannot pin connections"):
            SSRFGuardTransport()


class TestProxyVariables:
    @pytest.mark.parametrize("variable", ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"])
    def test_proxy_variables_are_ignored(self, monkeypatch, variable):
        monkeypatch.setenv(variable, "http://127.0.0.1:3128")
        monkeypatch.setenv(variable.lower(), "http://127.0.0.1:3128")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        RebindingResolver(PUBLIC).install(monkeypatch)
        network = FakeNetwork(monkeypatch)

        with guarded_client(timeout=5) as client:
            assert client.trust_env is False
            client.get("http://public.example/")
            client.get("https://public.example/")

        assert network.connects == [(PUBLIC, 80), (PUBLIC, 443)]

    @pytest.mark.parametrize(
        "option",
        [
            {"proxy": "http://127.0.0.1:3128"},
            {"mounts": {}},
            {"trust_env": True},
            {"transport": httpx.HTTPTransport()},
            {"follow_redirects": True},
        ],
    )
    def test_options_that_undo_the_guard_are_refused(self, option):
        with pytest.raises(TypeError, match="sets"):
            guarded_client(**option)


class TestReadCapped:
    @staticmethod
    @contextmanager
    def _stream(
        monkeypatch, body: bytes, headers: dict[str, str] | None = None
    ) -> Iterator[httpx.Response]:
        """A streamed response whose body has not been read yet."""
        RebindingResolver(PUBLIC).install(monkeypatch)
        FakeNetwork(monkeypatch, lambda *_: http_response(body=body, headers=headers))
        with guarded_client(timeout=5) as client:
            request = client.build_request("GET", "http://public.example/")
            response = client.send(request, stream=True)
            try:
                yield response
            finally:
                response.close()

    def test_body_within_the_limit_is_returned(self, monkeypatch):
        with self._stream(monkeypatch, b"x" * 100) as response:
            assert read_capped(response, 100) == b"x" * 100

    def test_declared_length_over_the_limit_fails_before_reading(self, monkeypatch):
        def never(*args, **kwargs):
            raise AssertionError("the body must not be read")

        with self._stream(monkeypatch, b"x" * 101) as response:
            monkeypatch.setattr(httpx.Response, "iter_bytes", never)
            with pytest.raises(ResponseTooLargeError, match="larger than 100 bytes"):
                read_capped(response, 100)

    def test_length_in_a_head_response_does_not_count(self):
        """It is the length of the body that GET would send."""
        response = httpx.Response(
            200,
            headers={"Content-Length": "5000000"},
            request=httpx.Request("HEAD", "http://public.example/f.zip"),
        )
        assert read_capped(response, 100) == b""

    def test_compressed_body_is_capped_after_decoding(self, monkeypatch):
        """Content-Length counts gzip bytes; the cap counts what is kept."""
        packed = gzip.compress(b"x" * 200_000)
        assert len(packed) < 1024
        with self._stream(
            monkeypatch, packed, {"Content-Encoding": "gzip"}
        ) as response:
            with pytest.raises(ResponseTooLargeError, match="larger than 64 KB"):
                read_capped(response, 64 * 1024)

    def test_a_stream_without_length_stops_at_the_limit(self):
        produced: list[int] = []

        def endless():
            while True:
                produced.append(1)
                yield b"x" * 65_536

        response = httpx.Response(200, content=endless())
        with pytest.raises(ResponseTooLargeError, match="larger than 1 MB"):
            read_capped(response, 1_048_576)
        assert len(produced) == 17  # 16 chunks fit, the 17th crosses the cap
