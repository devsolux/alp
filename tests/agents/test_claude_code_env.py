"""The Claude Code runner gets an allow-listed environment, not the server's."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock, patch

import pytest

from alp.agents.claude_code import ClaudeCodeAgent, runner_environment

_SERVER_SECRETS = {
    "OPENAI_API_KEY": "sk-openai",
    "GITHUB_TOKEN": "ghp_x",
    "ALP_API_KEY": "alp-key",
    "TWILIO_AUTH_TOKEN": "twilio",
    "AWS_SECRET_ACCESS_KEY": "aws-secret",
    "GOOGLE_APPLICATION_CREDENTIALS": "/keys/sa.json",
}


@pytest.fixture
def server_env(monkeypatch):
    for name in (
        "CLAUDE_CODE_USE_BEDROCK",
        "CLAUDE_CODE_USE_MANTLE",
        "CLAUDE_CODE_USE_ANTHROPIC_AWS",
        "CLAUDE_CODE_USE_VERTEX",
        "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in _SERVER_SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("HOME", "/home/owner")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/owner/.claude")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")


@pytest.mark.usefixtures("server_env")
class TestRunnerEnvironment:
    def test_keeps_what_the_runner_needs(self):
        env = runner_environment()
        assert env["PATH"] == "/usr/bin:/bin"
        assert env["HOME"] == "/home/owner"
        assert env["ANTHROPIC_API_KEY"] == "sk-ant"
        assert env["ANTHROPIC_BASE_URL"] == "https://gateway.example"
        assert env["CLAUDE_CONFIG_DIR"] == "/home/owner/.claude"
        assert env["HTTPS_PROXY"] == "http://proxy.example:3128"

    def test_drops_the_servers_other_secrets(self):
        env = runner_environment()
        for name in _SERVER_SECRETS:
            assert name not in env, name

    def test_bedrock_gets_aws_credentials(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        env = runner_environment()
        assert env["CLAUDE_CODE_USE_BEDROCK"] == "1"
        assert env["AWS_SECRET_ACCESS_KEY"] == "aws-secret"
        assert env["AWS_REGION"] == "us-east-1"
        assert "GOOGLE_APPLICATION_CREDENTIALS" not in env

    def test_vertex_gets_google_credentials(self, monkeypatch):
        monkeypatch.setenv("CLAUDE_CODE_USE_VERTEX", "1")
        monkeypatch.setenv("CLOUD_ML_REGION", "us-east5")
        monkeypatch.setenv("VERTEX_REGION_CLAUDE_HAIKU_4_5", "us-central1")
        env = runner_environment()
        assert env["GOOGLE_APPLICATION_CREDENTIALS"] == "/keys/sa.json"
        assert env["CLOUD_ML_REGION"] == "us-east5"
        assert env["VERTEX_REGION_CLAUDE_HAIKU_4_5"] == "us-central1"
        assert "AWS_SECRET_ACCESS_KEY" not in env


@pytest.mark.usefixtures("server_env")
def test_the_runner_is_started_with_the_allow_listed_environment(tmp_path):
    agent = ClaudeCodeAgent(engine=MagicMock(), model="m", workspace=str(tmp_path))
    completed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="plain answer", stderr=""
    )
    with (
        patch.object(ClaudeCodeAgent, "_ensure_runner", return_value=tmp_path),
        patch("alp.agents.claude_code.subprocess.run", return_value=completed) as run,
    ):
        result = agent.run("hello")

    assert result.content == "plain answer"
    env = run.call_args.kwargs["env"]
    assert env["ANTHROPIC_API_KEY"] == "sk-ant"
    assert "OPENAI_API_KEY" not in env
    assert "ALP_API_KEY" not in env
