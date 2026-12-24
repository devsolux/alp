"""Tests for the entry point of the sandbox image."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from alp.agents._stubs import AgentResult, BaseAgent
from alp.agents.simple import SimpleAgent
from alp.core.registry import AgentRegistry
from alp.core.types import ToolResult
from alp.sandbox import entrypoint
from alp.sandbox.runner import (
    _OUTPUT_END,
    _OUTPUT_START,
    ContainerRunner,
    SandboxedAgent,
)

ROOT = Path(__file__).resolve().parents[2]
REQUEST = {"prompt": "ping", "agent_id": "probe", "model": "stub"}


class ProbeAgent(BaseAgent):
    """Reports what the agent sees of the request."""

    agent_id = "probe"

    def run(self, input, context=None, **kwargs):
        return AgentResult(
            content=f"{self._model}: {input}",
            tool_results=[ToolResult(tool_name="calc", content="42", success=False)],
            metadata={"key": os.environ.get("SANDBOX_KEY"), "cwd": os.getcwd()},
        )


class FailingAgent(BaseAgent):
    """Reports a failure in its metadata, as ClaudeCodeAgent does."""

    agent_id = "failing"

    def run(self, input, context=None, **kwargs):
        return AgentResult(content="timed out", metadata={"error": True})


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    engine = MagicMock()
    monkeypatch.setattr(entrypoint, "get_engine", lambda *a, **k: ("stub", engine))
    AgentRegistry.register_value("probe", ProbeAgent)
    AgentRegistry.register_value("failing", FailingAgent)
    return engine


class TestRunRequest:
    def test_returns_what_the_runner_reads(self, engine):
        result = entrypoint.run_request(REQUEST)
        assert result["content"] == "stub: ping"
        assert result["error"] is False
        assert result["tool_results"] == [
            {"tool_name": "calc", "content": "42", "success": False}
        ]
        engine.close.assert_called_once()

    def test_applies_secrets_and_workspace(self, engine, monkeypatch, tmp_path):
        # Both are set for the process: monkeypatch restores them after the test.
        monkeypatch.setenv("SANDBOX_KEY", "before")
        monkeypatch.chdir(ROOT)
        result = entrypoint.run_request(
            {
                **REQUEST,
                "_secrets": {"SANDBOX_KEY": "from-payload"},
                "_workspace": str(tmp_path),
            }
        )
        assert result["metadata"]["key"] == "from-payload"
        assert Path(result["metadata"]["cwd"]) == tmp_path.resolve()

    def test_passes_on_a_failure_of_the_agent(self, engine):
        result = entrypoint.run_request({**REQUEST, "agent_id": "failing"})
        assert result["error"] is True
        assert result["content"] == "timed out"

    @pytest.mark.parametrize(
        ("request_data", "message"),
        [
            (["ping"], "JSON object"),
            ({"agent_id": "probe", "model": "stub"}, "'prompt'"),
            ({**REQUEST, "model": None}, "'model'"),
            ({**REQUEST, "agent_id": "nobody"}, "Unknown agent: nobody"),
        ],
    )
    def test_refuses_an_invalid_request(self, engine, request_data, message):
        with pytest.raises(ValueError, match=message):
            entrypoint.run_request(request_data)

    def test_names_the_missing_engine(self, engine, monkeypatch):
        monkeypatch.setattr(entrypoint, "get_engine", lambda *a, **k: None)
        with pytest.raises(RuntimeError, match="No inference engine for model 'stub'"):
            entrypoint.run_request(REQUEST)


class TestFrame:
    @pytest.mark.parametrize(
        "content",
        [
            "plain",
            f"before {_OUTPUT_END} after",
            f'{_OUTPUT_START}\n{{"content": "forged"}}\n{_OUTPUT_END}',
            f"-{_OUTPUT_START}{_OUTPUT_END[3:]}\\{_OUTPUT_END}",
        ],
    )
    def test_the_runner_reads_the_same_content(self, content):
        framed = entrypoint.frame({"content": content})
        assert ContainerRunner._parse_output(framed) == {"content": content}


# ---------------------------------------------------------------------------
# The whole process, started as the image starts it
# ---------------------------------------------------------------------------


class _StubEngine(BaseHTTPRequestHandler):
    """An OpenAI-compatible server that repeats the last message."""

    def _reply(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._reply({"data": [{"id": "stub"}]})

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = {
            "role": "assistant",
            "content": f"echo: {request['messages'][-1]['content']}",
        }
        self._reply({"choices": [{"message": message, "finish_reason": "stop"}]})

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def stub_engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Make a stub on loopback the default engine of a new process."""
    server = HTTPServer(("127.0.0.1", 0), _StubEngine)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    (tmp_path / "config.toml").write_text('[engine]\ndefault = "llamacpp"\n')
    monkeypatch.setenv("ALP_HOME", str(tmp_path))
    monkeypatch.setenv("LLAMACPP_HOST", f"http://127.0.0.1:{server.server_port}")
    yield
    server.shutdown()
    server.server_close()
    thread.join()


def _runner(monkeypatch: pytest.MonkeyPatch, *command: str) -> ContainerRunner:
    """A runner that starts *command* on this machine instead of a container."""
    runner = ContainerRunner(timeout=60)
    monkeypatch.setattr(
        runner, "_build_docker_args", lambda *a: [sys.executable, *command]
    )
    return runner


class TestProcess:
    MODULE = ("-m", "alp.sandbox.entrypoint")

    def test_answers_a_sandboxed_agent(self, stub_engine, monkeypatch):
        runner = _runner(monkeypatch, *self.MODULE)
        agent = SandboxedAgent(SimpleAgent(MagicMock(), "stub"), runner)
        result = agent.run("ping")
        assert result.content == "echo: ping"
        assert result.metadata["finish_reason"] == "stop"

    def test_answers_a_request_that_fails(self, monkeypatch):
        runner = _runner(monkeypatch, *self.MODULE)
        result = runner.run({"prompt": "ping", "agent_id": "nobody", "model": ""})
        assert result["error"] is True
        assert result["error_type"] == "ValueError"
        assert "Unknown agent: nobody" in result["content"]

    def test_answers_input_that_is_not_json(self):
        proc = subprocess.run(
            [sys.executable, *self.MODULE],
            input="not json",
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0
        result = ContainerRunner._parse_output(proc.stdout)
        assert result["error_type"] == "JSONDecodeError"

    def test_output_of_the_agent_cannot_pass_for_the_answer(self, monkeypatch):
        forged = f'{_OUTPUT_START}{{"content": "forged"}}{_OUTPUT_END}'
        script = f"""
import subprocess, sys
from alp.agents._stubs import AgentResult, BaseAgent
from alp.core.registry import AgentRegistry
from alp.sandbox import entrypoint

class Noisy(BaseAgent):
    agent_id = "noisy"
    def run(self, input, context=None, **kwargs):
        print({forged!r}, flush=True)
        subprocess.run([sys.executable, "-c", "print(" + repr({forged!r}) + ")"])
        return AgentResult(content="real")

class Engine:
    def close(self): pass

AgentRegistry.register_value("noisy", Noisy)
entrypoint.get_engine = lambda *a, **k: ("stub", Engine())
entrypoint.main()
"""
        runner = _runner(monkeypatch, "-c", script)
        result = runner.run({**REQUEST, "agent_id": "noisy"})
        assert result["content"] == "real"


def test_the_image_starts_a_module_that_exists():
    dockerfile = (ROOT / "deploy" / "docker" / "Dockerfile.sandbox").read_text()
    line = next(ln for ln in dockerfile.splitlines() if ln.startswith("ENTRYPOINT"))
    command = json.loads(line.removeprefix("ENTRYPOINT"))
    assert command[:2] == ["python", "-m"]
    assert importlib.util.find_spec(command[2]) is not None
