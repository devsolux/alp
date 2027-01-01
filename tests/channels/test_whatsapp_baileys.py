"""Tests for the WhatsAppBaileysChannel adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from alp.channels._stubs import ChannelMessage, ChannelStatus
from alp.channels.whatsapp_baileys import _BRIDGE_SRC, WhatsAppBaileysChannel
from alp.core.events import EventBus, EventType
from alp.core.registry import ChannelRegistry


@pytest.fixture(autouse=True)
def _register_whatsapp_baileys():
    """Re-register after any registry clear."""
    if not ChannelRegistry.contains("whatsapp_baileys"):
        ChannelRegistry.register_value("whatsapp_baileys", WhatsAppBaileysChannel)


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_registry_key(self):
        assert ChannelRegistry.contains("whatsapp_baileys")

    def test_channel_id(self):
        ch = WhatsAppBaileysChannel()
        assert ch.channel_id == "whatsapp_baileys"


# ---------------------------------------------------------------------------
# Init
# ---------------------------------------------------------------------------


class TestInit:
    def test_defaults(self):
        ch = WhatsAppBaileysChannel()
        assert ch._auth_dir == ""
        assert ch._assistant_name == "ALP"
        assert ch._assistant_has_own_number is False
        assert ch._status == ChannelStatus.DISCONNECTED
        assert ch._process is None
        assert ch._handlers == []

    def test_custom_params(self):
        ch = WhatsAppBaileysChannel(
            auth_dir="/tmp/auth",
            assistant_name="Bot",
            assistant_has_own_number=True,
        )
        assert ch._auth_dir == "/tmp/auth"
        assert ch._assistant_name == "Bot"
        assert ch._assistant_has_own_number is True


# ---------------------------------------------------------------------------
# _ensure_bridge
# ---------------------------------------------------------------------------


class TestEnsureBridge:
    def test_raises_when_node_not_found(self):
        ch = WhatsAppBaileysChannel()
        with patch("shutil.which", return_value=None):
            with pytest.raises(RuntimeError, match="Node.js is required"):
                ch._ensure_bridge()


# ---------------------------------------------------------------------------
# Connect / Disconnect lifecycle
# ---------------------------------------------------------------------------


class TestConnectDisconnect:
    def test_connect_spawns_subprocess(self, tmp_path):
        ch = WhatsAppBaileysChannel()
        ch._runtime_dir = tmp_path

        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        mock_proc.stdout = StringIO("")
        mock_proc.stderr = MagicMock()
        mock_proc.pid = 12345

        bridge_ts = tmp_path / "src" / "bridge.ts"
        bridge_ts.parent.mkdir(parents=True, exist_ok=True)
        bridge_ts.write_text("// bridge")

        with (
            patch("shutil.which", return_value="/usr/bin/node"),
            patch("subprocess.run"),  # npm install
            patch("subprocess.Popen", return_value=mock_proc) as mock_popen,
        ):
            ch.connect()

            mock_popen.assert_called_once()
            call_args = mock_popen.call_args
            assert "node" in call_args[0][0][0]
            assert str(bridge_ts) in call_args[0][0][1]
            # Regression: the QR code went into a pipe that nobody read.
            assert "stderr" not in call_args[1]

        # Cleanup.
        ch._stop_event.set()
        ch._process = None

    @pytest.mark.parametrize(
        "status", [ChannelStatus.CONNECTING, ChannelStatus.DISCONNECTED]
    )
    def test_a_running_bridge_is_not_started_twice(self, status):
        """Regression: while it waited for the QR code or for the next attempt,
        connect() started a second one on the same WhatsApp session."""
        ch = WhatsAppBaileysChannel()
        ch._process = MagicMock(**{"poll.return_value": None})
        ch._status = status
        with patch("subprocess.Popen") as popen, patch.object(ch, "_ensure_bridge"):
            ch.connect()
        popen.assert_not_called()
        assert ch.status() == status

    @pytest.mark.parametrize("exit_code", [None, 1])
    def test_a_failed_bridge_is_replaced(self, tmp_path, exit_code):
        ch = WhatsAppBaileysChannel()
        old = MagicMock(**{"poll.return_value": exit_code})
        ch._process = old
        ch._status = ChannelStatus.ERROR
        new = MagicMock(stdout=iter(()))
        with (
            patch("subprocess.Popen", return_value=new),
            patch.object(ch, "_ensure_bridge", return_value=tmp_path / "bridge.ts"),
        ):
            ch.connect()
        old.terminate.assert_called_once()
        assert ch._process is new

    def test_connect_sets_error_when_node_missing(self):
        ch = WhatsAppBaileysChannel()
        with patch("shutil.which", return_value=None):
            ch.connect()
            assert ch.status() == ChannelStatus.ERROR

    def test_disconnect_terminates_process(self):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch.disconnect()

        mock_proc.terminate.assert_called_once()
        assert ch.status() == ChannelStatus.DISCONNECTED
        assert ch._process is None

    def test_disconnect_when_not_connected(self):
        ch = WhatsAppBaileysChannel()
        ch.disconnect()
        assert ch.status() == ChannelStatus.DISCONNECTED


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------


class TestSend:
    def test_send_writes_json_to_stdin(self):
        ch = WhatsAppBaileysChannel()
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        result = ch.send("123456@s.whatsapp.net", "Hello!")
        assert result is True

        written = mock_proc.stdin.write.call_args[0][0]
        payload = json.loads(written.strip())
        assert payload["type"] == "send"
        assert payload["jid"] == "123456@s.whatsapp.net"
        assert payload["text"] == "Hello!"

    def test_send_fails_when_not_connected(self):
        ch = WhatsAppBaileysChannel()
        result = ch.send("123456@s.whatsapp.net", "Hello!")
        assert result is False

    def test_send_publishes_event(self):
        bus = EventBus(record_history=True)
        ch = WhatsAppBaileysChannel(bus=bus)
        mock_proc = MagicMock()
        mock_proc.stdin = MagicMock()
        ch._process = mock_proc
        ch._status = ChannelStatus.CONNECTED

        ch.send("123@s.whatsapp.net", "Hi!")
        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_SENT in event_types


# ---------------------------------------------------------------------------
# on_message
# ---------------------------------------------------------------------------


class TestOnMessage:
    def test_handler_registration(self):
        ch = WhatsAppBaileysChannel()
        handler = MagicMock()
        ch.on_message(handler)
        assert handler in ch._handlers


# ---------------------------------------------------------------------------
# list_channels / status
# ---------------------------------------------------------------------------


class TestListChannelsAndStatus:
    def test_list_channels(self):
        ch = WhatsAppBaileysChannel()
        assert ch.list_channels() == ["whatsapp_baileys"]

    def test_initial_status(self):
        ch = WhatsAppBaileysChannel()
        assert ch.status() == ChannelStatus.DISCONNECTED


# ---------------------------------------------------------------------------
# _reader_loop + _handle_bridge_event
# ---------------------------------------------------------------------------


class TestReaderLoop:
    def test_parses_message_event(self):
        ch = WhatsAppBaileysChannel()
        handler = MagicMock()
        ch.on_message(handler)

        event = {
            "type": "message",
            "jid": "123@s.whatsapp.net",
            "sender": "456@s.whatsapp.net",
            "text": "Hello from WhatsApp",
            "message_id": "msg-001",
        }
        ch._handle_bridge_event(event)

        handler.assert_called_once()
        msg: ChannelMessage = handler.call_args[0][0]
        assert msg.channel == "whatsapp_baileys"
        assert msg.sender == "456@s.whatsapp.net"
        assert msg.content == "Hello from WhatsApp"
        assert msg.message_id == "msg-001"
        assert msg.conversation_id == "123@s.whatsapp.net"

    def test_parses_status_connected(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "status", "status": "connected"})
        assert ch.status() == ChannelStatus.CONNECTED

    def test_parses_status_disconnected(self):
        ch = WhatsAppBaileysChannel()
        ch._status = ChannelStatus.CONNECTED
        ch._handle_bridge_event({"type": "status", "status": "disconnected"})
        assert ch.status() == ChannelStatus.DISCONNECTED

    def test_parses_qr_event(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "qr", "data": "qr-code-string"})
        assert ch._last_qr == "qr-code-string"

    def test_parses_error_event(self):
        ch = WhatsAppBaileysChannel()
        ch._handle_bridge_event({"type": "error", "message": "something broke"})
        assert ch.status() == ChannelStatus.ERROR

    def test_message_event_publishes_to_bus(self):
        bus = EventBus(record_history=True)
        ch = WhatsAppBaileysChannel(bus=bus)

        ch._handle_bridge_event(
            {
                "type": "message",
                "jid": "123@s.whatsapp.net",
                "sender": "456@s.whatsapp.net",
                "text": "Bus test",
                "message_id": "msg-002",
            }
        )

        event_types = [e.event_type for e in bus.history]
        assert EventType.CHANNEL_MESSAGE_RECEIVED in event_types

    def test_reader_loop_processes_lines(self):
        ch = WhatsAppBaileysChannel()
        ch._stop_event = threading.Event()

        lines = [
            json.dumps({"type": "status", "status": "connected"}) + "\n",
            json.dumps(
                {
                    "type": "message",
                    "jid": "j",
                    "sender": "s",
                    "text": "t",
                    "message_id": "m",
                }
            )
            + "\n",
        ]

        seen: list[ChannelStatus] = []
        ch.on_message(lambda _cm: seen.append(ch.status()))
        mock_proc = MagicMock()
        mock_proc.stdout = lines
        ch._process = mock_proc

        ch._reader_loop()

        assert seen == [ChannelStatus.CONNECTED]
        # Regression: the output ended, so the bridge is gone. The channel
        # still said "connected" and did not start it again.
        assert ch.status() == ChannelStatus.ERROR

    def test_reader_loop_skips_non_json(self):
        ch = WhatsAppBaileysChannel()
        ch._stop_event = threading.Event()

        def lines():
            yield "not json at all\n"
            yield json.dumps({"type": "status", "status": "connected"}) + "\n"
            ch._stop_event.set()

        mock_proc = MagicMock()
        mock_proc.stdout = lines()
        ch._process = mock_proc

        ch._reader_loop()

        assert ch.status() == ChannelStatus.CONNECTED

    def test_handler_exception_does_not_crash(self):
        ch = WhatsAppBaileysChannel()
        bad_handler = MagicMock(side_effect=ValueError("boom"))
        ch.on_message(bad_handler)

        # Should not raise.
        ch._handle_bridge_event(
            {
                "type": "message",
                "jid": "j",
                "sender": "s",
                "text": "t",
                "message_id": "m",
            }
        )
        bad_handler.assert_called_once()


# ---------------------------------------------------------------------------
# Installing the bridge
# ---------------------------------------------------------------------------


class TestInstall:
    @pytest.fixture
    def install(self, tmp_path, monkeypatch):
        """Set up the bridge from a bundle the test can change; count npm runs."""
        import alp.channels.whatsapp_baileys as module

        bundle = tmp_path / "bundle"
        (bundle / "src").mkdir(parents=True)
        (bundle / "package.json").write_text('{"dependencies": {"baileys": "1"}}')
        (bundle / "src" / "bridge.ts").write_text("// 1")
        monkeypatch.setattr(module, "_BRIDGE_SRC", bundle)
        monkeypatch.setattr("shutil.which", lambda _name: "/usr/bin/node")
        runtime = tmp_path / "runtime"
        installed: list[str] = []

        def run(_command, *, cwd, **_kwargs):
            (Path(cwd) / "node_modules").mkdir(exist_ok=True)
            installed.append((Path(cwd) / "package.json").read_text())

        monkeypatch.setattr("subprocess.run", run)

        def _install() -> list[str]:
            ch = WhatsAppBaileysChannel()
            ch._runtime_dir = runtime
            ch._ensure_bridge()
            return installed

        _install.bundle, _install.runtime = bundle, runtime
        return _install

    def test_dependencies_are_installed_once(self, install):
        install()
        assert len(install()) == 1

    def test_new_dependencies_reach_an_existing_install(self, install):
        """Regression: npm ran only without a node_modules directory."""
        install()
        new = '{"dependencies": {"baileys": "2"}}'
        (install.bundle / "package.json").write_text(new)
        assert install()[1:] == [new]
        assert len(install()) == 2

    def test_a_new_bridge_needs_no_npm(self, install):
        install()
        (install.bundle / "src" / "bridge.ts").write_text("// 2")
        assert len(install()) == 1
        assert (install.runtime / "src" / "bridge.ts").read_text() == "// 2"

    @pytest.mark.parametrize(
        "error",
        [
            subprocess.CalledProcessError(1, "npm", stderr="ENOTFOUND registry"),
            FileNotFoundError("npm"),
        ],
    )
    def test_a_failed_install_is_an_error_and_is_retried(
        self, install, monkeypatch, caplog, error
    ):
        """Regression: CalledProcessError escaped connect()."""
        install()
        (install.bundle / "package.json").write_text("{}")
        with monkeypatch.context() as patched:
            patched.setattr("subprocess.run", MagicMock(side_effect=error))
            ch = WhatsAppBaileysChannel()
            ch._runtime_dir = install.runtime
            ch.connect()
        assert ch.status() == ChannelStatus.ERROR
        assert "Bridge setup failed" in caplog.text
        assert str(getattr(error, "stderr", None) or "npm") in caplog.text
        assert len(install()) == 2


def test_a_failed_send_keeps_the_channel_connected():
    """Regression: one bad number set ERROR, and every later send was refused."""
    ch = WhatsAppBaileysChannel()
    ch._status = ChannelStatus.CONNECTED
    ch._handle_bridge_event(
        {"type": "send_error", "jid": "x@s.whatsapp.net", "message": "not found"}
    )
    assert ch.status() == ChannelStatus.CONNECTED


# ---------------------------------------------------------------------------
# bridge.ts itself, with Node and a stand-in for Baileys
# ---------------------------------------------------------------------------

# Each connection takes the next step of STEPS: a code closes it, "open" keeps
# it, and "open+428" opens it before that close. "minute" lets one pass.
_FAKE_BAILEYS = """
import { EventEmitter } from "node:events";
export const DisconnectReason = {
  connectionClosed: 428, connectionLost: 408, connectionReplaced: 440, timedOut: 408,
  loggedOut: 401, badSession: 500, restartRequired: 515, multideviceMismatch: 411,
  forbidden: 403, unavailableService: 503,
};
export const isJidBroadcast = () => false, isJidNewsletter = () => false;
export const isPnUser = () => true, jidNormalizedUser = (jid) => jid;
export const useMultiFileAuthState = async () => ({ state: {}, saveCreds() {} });
const outcomes = process.env.STEPS.split(",");
export default function makeWASocket() {
  process.stdout.write(JSON.stringify({ type: "socket" }) + "\\n");
  const ev = new EventEmitter();
  const steps = (outcomes.length > 1 ? outcomes.shift() : outcomes[0]).split("+");
  setTimeout(() => {
    for (const step of steps) {
      if (step === "minute") {
        const later = Date.now() + 60_000;
        Date.now = () => later;
      } else ev.emit("connection.update", step === "open"
        ? { connection: "open" }
        : { connection: "close",
            lastDisconnect: { error: { output: { statusCode: Number(step) } } } });
    }
  }, 1);
  return { ev, end() {}, async sendMessage(jid) {
    if (jid.startsWith("bad")) throw new Error("not on whatsapp");
  } };
}
"""


def _node_strips_types() -> bool:
    if shutil.which("node") is None:
        return False
    version = subprocess.run(
        ["node", "--version"], capture_output=True, text=True, check=False
    ).stdout
    return version.startswith("v") and int(version[1:].split(".")[0]) >= 24


@pytest.mark.skipif(not _node_strips_types(), reason="needs Node.js 24")
class TestBridgeProcess:
    @pytest.fixture
    def run_bridge(self, tmp_path):
        """Run the bridge; its events so far, and a way to send commands."""
        shutil.copytree(_BRIDGE_SRC / "src", tmp_path / "src")
        shutil.copy2(_BRIDGE_SRC / "package.json", tmp_path / "package.json")
        for name, code in (
            ("@whiskeysockets/baileys", _FAKE_BAILEYS),
            ("qrcode-terminal", "export default { generate() {} };"),
        ):
            package = tmp_path / "node_modules" / name
            package.mkdir(parents=True)
            (package / "index.js").write_text(code)
            (package / "package.json").write_text(
                json.dumps({"name": name, "type": "module", "main": "index.js"})
            )
        processes: list[subprocess.Popen] = []

        def _run(steps: str) -> tuple[list[dict], subprocess.Popen]:
            process = subprocess.Popen(
                ["node", str(tmp_path / "src" / "bridge.ts")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
                env={**os.environ, "STEPS": steps},
            )
            processes.append(process)
            events: list[dict] = []

            def read() -> None:
                for line in process.stdout:
                    events.append({**json.loads(line), "at": time.monotonic()})

            threading.Thread(target=read, daemon=True).start()
            return events, process

        yield _run
        for process in processes:
            process.kill()
            process.wait(timeout=10)

    @staticmethod
    def _wait(events: list[dict], count: int, kind: str = "socket") -> list[dict]:
        """The first *count* events of *kind*, once they are there."""
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            found = [event for event in events if event["type"] == kind]
            if len(found) >= count:
                return found[:count]
            time.sleep(0.02)
        raise AssertionError(f"{count} x {kind} expected, got {events}")

    @pytest.mark.parametrize("code", ["428", "500"])
    def test_reconnects_back_off(self, run_bridge, code):
        """Regression: it reconnected at once, thousands of times a minute."""
        events, _ = run_bridge(code)
        first, second, third = self._wait(events, 3)
        assert second["at"] - first["at"] >= 0.9
        assert third["at"] - second["at"] >= 1.8
        assert not [event for event in events if event["type"] == "error"]

    def test_a_connection_closed_at_once_keeps_the_delay(self, run_bridge):
        """Regression: it signed in again every second while WhatsApp refused."""
        events, _ = run_bridge("open+503")
        first, second, third = self._wait(events, 3)
        assert second["at"] - first["at"] >= 0.9
        assert third["at"] - second["at"] >= 1.8

    def test_a_stable_connection_resets_the_delay(self, run_bridge):
        events, _ = run_bridge("428,428,open+minute+428,open")
        *_, third, fourth = self._wait(events, 4)
        # One second again, not the four that would come next.
        assert 0.9 <= fourth["at"] - third["at"] < 3.5

    def test_pairing_reconnects_at_once(self, run_bridge):
        events, _ = run_bridge("515,open")
        first, second = self._wait(events, 2)
        assert second["at"] - first["at"] < 0.9

    @pytest.mark.parametrize("code", ["401", "403", "411", "440"])
    def test_a_final_reason_stops_reconnecting(self, run_bridge, code):
        events, _ = run_bridge(code)
        self._wait(events, 1, "error")
        time.sleep(1.3)
        assert len([event for event in events if event["type"] == "socket"]) == 1

    def test_a_failed_send_is_reported_as_one(self, run_bridge):
        events, process = run_bridge("open")
        self._wait(events, 1, "status")
        command = {"type": "send", "jid": "bad@s.whatsapp.net", "text": "x"}
        process.stdin.write(json.dumps(command) + "\n")
        process.stdin.flush()
        (event,) = self._wait(events, 1, "send_error")
        assert event["jid"] == "bad@s.whatsapp.net"
        assert event["message"] == "not on whatsapp"
        assert not [event for event in events if event["type"] == "error"]
