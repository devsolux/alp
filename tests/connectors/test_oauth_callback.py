"""The `alp connect` loopback callback: state, path and a real deadline."""

from __future__ import annotations

import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from alp.connectors import oauth

STATE = "s" * 43


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _Waiter:
    """Runs _wait_for_callback_code in a thread on a free port."""

    def __init__(self, timeout: float = 10.0) -> None:
        self.port = _free_port()
        self.result: dict[str, Any] = {}
        self.thread = threading.Thread(target=self._run, args=(timeout,), daemon=True)
        self.thread.start()
        self._wait_listening()

    def _run(self, timeout: float) -> None:
        try:
            self.result["code"] = oauth._wait_for_callback_code(
                state=STATE, port=self.port, timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001 - recorded for the test
            self.result["error"] = exc

    def _wait_listening(self) -> None:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", self.port)) == 0:
                    return
            time.sleep(0.02)
        raise AssertionError("callback server did not start")

    def get(self, path_and_query: str) -> int:
        url = f"http://127.0.0.1:{self.port}{path_and_query}"
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def join(self) -> dict[str, Any]:
        self.thread.join(timeout=10)
        assert not self.thread.is_alive()
        return self.result


def test_the_right_state_returns_the_code():
    waiter = _Waiter()
    assert waiter.get(f"/callback?code=real-code&state={STATE}") == 200
    assert waiter.join() == {"code": "real-code"}


@pytest.mark.parametrize(
    "request_path",
    [
        "/callback?code=planted",  # no state
        "/callback?code=planted&state=wrong",
        f"/callback?code=planted&state={STATE[:-1]}",
        f"/not-the-callback?code=planted&state={STATE}",
        f"/callback/extra?code=planted&state={STATE}",
        "/callback?error=access_denied&state=wrong",  # cannot abort the sign-in
        f"/callback?state={STATE}",  # neither code nor error
    ],
)
def test_a_request_that_does_not_match_is_ignored(request_path):
    waiter = _Waiter()
    assert waiter.get(request_path) == 400
    assert waiter.thread.is_alive()  # still waiting
    assert waiter.get(f"/callback?code=real-code&state={STATE}") == 200
    assert waiter.join() == {"code": "real-code"}


def test_the_page_is_in_the_language_of_the_browser():
    waiter = _Waiter()
    request = urllib.request.Request(
        f"http://127.0.0.1:{waiter.port}/callback?code=real-code&state={STATE}",
        headers={"Accept-Language": "it-IT, ar-EG;q=0.9"},
    )
    with urllib.request.urlopen(request, timeout=5) as resp:
        page = resp.read().decode()
    assert '<html lang="ar" dir="rtl">' in page
    assert waiter.join() == {"code": "real-code"}


def test_a_denial_with_the_right_state_ends_the_wait():
    waiter = _Waiter()
    assert waiter.get(f"/callback?error=access_denied&state={STATE}") == 400
    result = waiter.join()
    assert isinstance(result["error"], RuntimeError)
    assert "access_denied" in str(result["error"])


def test_it_times_out_within_the_deadline():
    started = time.monotonic()
    waiter = _Waiter(timeout=0.5)
    # Traffic that does not match must not extend the wait.
    waiter.get("/favicon.ico")
    result = waiter.join()
    elapsed = time.monotonic() - started
    assert isinstance(result["error"], RuntimeError)
    assert "Timed out" in str(result["error"])
    assert elapsed < 5


def test_a_busy_port_is_reported():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        with pytest.raises(RuntimeError, match="Cannot listen"):
            oauth._wait_for_callback_code(state=STATE, port=port, timeout=1)


def test_cli_sign_in_sends_a_fresh_state_and_waits_for_it(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "_CONNECTORS_DIR", tmp_path)
    opened: list[str] = []
    waited: list[dict[str, Any]] = []
    monkeypatch.setattr(oauth, "open_browser", opened.append)

    def fake_wait(**kwargs: Any) -> str:
        waited.append(kwargs)
        return "code"

    monkeypatch.setattr(oauth, "_wait_for_callback_code", fake_wait)
    response = MagicMock()
    response.json.return_value = {"access_token": "access", "refresh_token": "r"}

    with patch("httpx.post", return_value=response):
        oauth.run_connector_oauth("strava", "cid", "secret")
        oauth.run_connector_oauth("strava", "cid", "secret")

    states = [parse_qs(urlsplit(url).query)["state"][0] for url in opened]
    assert [w["state"] for w in waited] == states
    assert len(set(states)) == 2
    assert all(len(state) >= 43 for state in states)


def test_the_unused_google_flow_is_gone():
    assert not hasattr(oauth, "run_oauth_flow")
    assert not hasattr(oauth, "exchange_google_token")
