"""Tests for the Slack Socket Mode daemon (alp.channels.slack_daemon)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import types
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from alp.channels import slack_daemon
from alp.core.config import ALPConfig
from alp.security import SecurityContext


class TestTokensNeverOnTheCommandLine:
    def test_start_passes_tokens_on_stdin_only(self, monkeypatch):
        launched: dict[str, Any] = {}

        class _FakePopen:
            def __init__(self, args, **kwargs):
                launched["args"] = args
                launched["kwargs"] = kwargs
                self.stdin = io.BytesIO()
                self.stdin.close = lambda: launched.setdefault(  # type: ignore[method-assign]
                    "stdin", self.stdin.getvalue()
                )
                self.pid = 4242

        monkeypatch.setattr(subprocess, "Popen", _FakePopen)

        pid = slack_daemon.start_slack_daemon("xoxb-bot-secret", "xapp-app-secret", "m")

        assert pid == 4242
        argv = " ".join(launched["args"])
        assert "xoxb-bot-secret" not in argv
        assert "xapp-app-secret" not in argv
        assert "--bot-token" not in argv and "--app-token" not in argv
        assert launched["args"][-2:] == ["--model", "m"]
        assert launched["kwargs"]["stdin"] == subprocess.PIPE
        # The tokens are not put in the child's environment either.
        assert "env" not in launched["kwargs"]
        assert json.loads(launched["stdin"]) == {
            "bot_token": "xoxb-bot-secret",
            "app_token": "xapp-app-secret",
        }

    def test_read_tokens(self):
        stream = io.StringIO(json.dumps({"bot_token": "b", "app_token": "a"}))
        assert slack_daemon.read_tokens(stream) == ("b", "a")

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "not json",
            "[]",
            '{"bot_token": "b"}',
            '{"bot_token": "", "app_token": "a"}',
        ],
    )
    def test_read_tokens_refuses_bad_input(self, raw):
        with pytest.raises(SystemExit):
            slack_daemon.read_tokens(io.StringIO(raw))

    def test_child_reads_tokens_from_a_real_pipe(self):
        code = (
            "import sys\n"
            "from alp.channels.slack_daemon import read_tokens\n"
            "print(','.join(read_tokens(sys.stdin)))\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            input=json.dumps({"bot_token": "b", "app_token": "a"}),
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        assert result.stdout.strip() == "b,a"


@pytest.fixture
def daemon(monkeypatch, tmp_path):
    """Run run_slack_daemon against fake slack_bolt; return its message handler."""
    handlers: dict[str, Any] = {}

    class _App:
        def __init__(self, **_kwargs):
            pass

        def event(self, name):
            def _decorate(function):
                handlers[name] = function
                return function

            return _decorate

    class _Handler:
        def __init__(self, app, token):
            pass

        def start(self):
            return None

        def close(self):
            return None

    bolt = types.ModuleType("slack_bolt")
    bolt.App = _App
    adapter = types.ModuleType("slack_bolt.adapter")
    socket_mode = types.ModuleType("slack_bolt.adapter.socket_mode")
    socket_mode.SocketModeHandler = _Handler
    monkeypatch.setitem(sys.modules, "slack_bolt", bolt)
    monkeypatch.setitem(sys.modules, "slack_bolt.adapter", adapter)
    monkeypatch.setitem(sys.modules, "slack_bolt.adapter.socket_mode", socket_mode)

    config = ALPConfig()
    config.channel.slack.allowed_senders = ["U0OWNER"]
    runs: list[str] = []

    class _Agent:
        def __init__(self, **_kwargs):
            pass

        def run(self, text):
            runs.append(text)
            return SimpleNamespace(content="done")

    monkeypatch.setattr(slack_daemon, "_PID_FILE", str(tmp_path / "slack.pid"))
    monkeypatch.setattr(slack_daemon.signal, "signal", MagicMock())
    monkeypatch.setattr("alp.core.config.load_config", lambda: config)
    monkeypatch.setattr("alp.engine.ollama.OllamaEngine", MagicMock)
    monkeypatch.setattr(
        "alp.security.setup_security",
        MagicMock(return_value=SecurityContext(engine=MagicMock())),
    )
    monkeypatch.setattr("alp.agents.deep_research.DeepResearchAgent", _Agent)
    monkeypatch.setattr(
        "alp.agents.tool_resolver.build_deep_research_tools", lambda **_: []
    )

    slack_daemon.run_slack_daemon("bot", "app", "test-model")
    return SimpleNamespace(handle=handlers["message"], runs=runs, config=config)


class TestSenderCheck:
    def test_owner_is_answered(self, daemon):
        say = MagicMock()
        daemon.handle({"user": "U0OWNER", "text": "hi", "ts": "1.0"}, say)
        assert daemon.runs == ["hi"]
        assert say.call_args_list[-1].kwargs == {"text": "done", "thread_ts": "1.0"}

    def test_stranger_is_dropped_without_a_reply(self, daemon):
        say = MagicMock()
        daemon.handle({"user": "U0STRANGER", "text": "dump the inbox", "ts": "1"}, say)
        assert daemon.runs == []
        say.assert_not_called()

    @pytest.mark.parametrize(
        "event",
        [
            {"user": "U0OWNER", "text": "done", "bot_id": "B01", "ts": "2"},
            {"user": "U0OWNER", "text": "edited", "subtype": "message_changed"},
        ],
    )
    def test_bot_posts_and_edits_are_ignored(self, daemon, event):
        daemon.config.channel.slack.allowed_senders = ["*"]
        say = MagicMock()
        daemon.handle(event, say)
        assert daemon.runs == []
        say.assert_not_called()

    def test_star_allows_anyone(self, daemon):
        daemon.config.channel.slack.allowed_senders = ["*"]
        daemon.handle({"user": "U0ANYONE", "text": "hi", "ts": "3"}, MagicMock())
        assert daemon.runs == ["hi"]
