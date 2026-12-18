"""ClaudeCodeAgent -- wraps the Claude Agent SDK via Node.js subprocess bridge.

Spawns a Node.js runner process that calls the
``@anthropic-ai/claude-agent-sdk`` package, communicating via JSON over
stdin/stdout with sentinel-delimited output.

The engine parameter is accepted for interface conformance with BaseAgent but
is not used -- inference is handled entirely by the Claude Agent SDK.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from alp.agents._stubs import AgentContext, AgentResult, BaseAgent
from alp.core.events import EventBus
from alp.core.paths import get_config_dir
from alp.core.registry import AgentRegistry
from alp.core.types import ToolResult
from alp.engine._stubs import InferenceEngine

logger = logging.getLogger(__name__)

# Sentinel markers for parsing subprocess output
_OUTPUT_START = "---ALP_OUTPUT_START---"
_OUTPUT_END = "---ALP_OUTPUT_END---"

# The runner gets only the variables it needs, never the server's whole
# environment (cloud keys, connector tokens, ALP's own secrets). On top of
# what any program needs to run (default_stdio_environment): the variables
# the Claude Agent SDK and the Claude Code CLI it starts read for sign-in,
# endpoint, model and provider choice
# (https://code.claude.com/docs/en/env-vars).
_RUNNER_ENV_PREFIXES = ("ANTHROPIC_", "CLAUDE_CODE_")
_RUNNER_ENV_NAMES = ("CLAUDE_CONFIG_DIR",)
# Cloud credentials, passed only when the matching provider is selected
# (https://code.claude.com/docs/en/amazon-bedrock,
# https://code.claude.com/docs/en/claude-platform-on-aws,
# https://code.claude.com/docs/en/google-vertex-ai,
# https://code.claude.com/docs/en/claude-models-on-google-cloud-anthropic-managed).
_AWS_PROVIDERS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
)
_AWS_ENV = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_PROFILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "AWS_CONFIG_FILE",
    "AWS_SHARED_CREDENTIALS_FILE",
    "AWS_BEARER_TOKEN_BEDROCK",
)
_GOOGLE_PROVIDERS = ("CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD")
_GOOGLE_ENV = (
    "CLOUD_ML_REGION",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "GCLOUD_PROJECT",
)
_GOOGLE_ENV_PREFIXES = ("VERTEX_REGION_",)


def runner_environment() -> dict[str, str]:
    """The environment of the Node runner: an allow-list of ``os.environ``."""
    from alp.mcp.transport import default_stdio_environment

    env = default_stdio_environment()
    prefixes = _RUNNER_ENV_PREFIXES
    names = set(_RUNNER_ENV_NAMES)
    if any(os.environ.get(name) for name in _AWS_PROVIDERS):
        names.update(_AWS_ENV)
    if any(os.environ.get(name) for name in _GOOGLE_PROVIDERS):
        names.update(_GOOGLE_ENV)
        prefixes += _GOOGLE_ENV_PREFIXES
    for name, value in os.environ.items():
        if name in names or name.startswith(prefixes):
            env[name] = value
    return env


# Path to the bundled runner source (relative to this module).
# In editable installs this lives next to this file; in wheel installs
# it is placed under _node_modules/ to avoid namespace package conflicts.
_RUNNER_SRC = Path(__file__).resolve().parent / "claude_code_runner"
if not _RUNNER_SRC.exists():
    _RUNNER_SRC = (
        Path(__file__).resolve().parents[2] / "_node_modules" / "claude_code_runner"
    )


@AgentRegistry.register("claude_code")
class ClaudeCodeAgent(BaseAgent):
    """Agent that wraps the Claude Agent SDK via a Node.js subprocess.

    Spawns a Node.js process running ``index.mjs`` which imports
    ``@anthropic-ai/claude-agent-sdk`` and streams agentic responses.  Results
    are communicated back via sentinel-delimited JSON on stdout.

    The ``engine`` parameter is accepted for BaseAgent interface conformance
    but is not used -- all inference is handled by the Claude Agent SDK.
    """

    agent_id = "claude_code"
    accepts_tools = False
    required_capabilities = ("code:execute", "file:read", "file:write")
    _default_temperature = 0.7
    _default_max_tokens = 1024

    def __init__(
        self,
        engine: InferenceEngine,
        model: str,
        *,
        bus: EventBus | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        api_key: str = "",
        workspace: str = "",
        session_id: str = "",
        allowed_tools: list[str] | None = None,
        system_prompt: str = "",
        timeout: int = 300,
        capability_policy: Any | None = None,
        rate_limiter: Any | None = None,
        agent_id: str | None = None,
    ) -> None:
        super().__init__(
            engine,
            model,
            bus=bus,
            temperature=temperature,
            max_tokens=max_tokens,
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
            agent_id=agent_id,
        )
        self._api_key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        self._workspace = workspace or os.getcwd()
        self._session_id = session_id
        self._allowed_tools = allowed_tools
        self._system_prompt = system_prompt
        self._timeout = timeout
        self._node_executable = "node"

    # ------------------------------------------------------------------
    # Runner management
    # ------------------------------------------------------------------

    def _ensure_runner(self) -> Path:
        """Copy the bundled runner to ``~/.alp/claude_code_runner/``
        and install the Agent SDK when it is missing or outdated.

        Returns the path to the runner directory.

        Raises :class:`RuntimeError` if Node.js or npm is not available.
        """
        node_path = shutil.which("node")
        if node_path is None:
            raise RuntimeError(
                "ClaudeCodeAgent requires Node.js (>=24). "
                "Install it from https://nodejs.org/ or via your package manager."
            )
        npm_path = shutil.which("npm")
        if npm_path is None:
            raise RuntimeError(
                "ClaudeCodeAgent requires npm. Install Node.js (>=24) with npm."
            )
        self._node_executable = node_path

        dest = get_config_dir() / "claude_code_runner"
        dest.mkdir(parents=True, exist_ok=True)

        for name in ("package.json", "index.mjs"):
            shutil.copy2(_RUNNER_SRC / name, dest / name)

        package = json.loads((dest / "package.json").read_text(encoding="utf-8"))
        expected_sdk = package["dependencies"]["@anthropic-ai/claude-agent-sdk"]
        installed_package = (
            dest
            / "node_modules"
            / "@anthropic-ai"
            / "claude-agent-sdk"
            / "package.json"
        )
        try:
            installed_sdk = json.loads(
                installed_package.read_text(encoding="utf-8")
            ).get("version")
        except (OSError, json.JSONDecodeError):
            installed_sdk = None

        # Validate the installed SDK version instead of trusting that
        # node_modules exists, so a cache built for another SDK is reinstalled.
        if installed_sdk != expected_sdk:
            logger.info("Installing claude_code_runner dependencies...")
            subprocess.run(
                [npm_path, "install", "--omit=dev", "--include=optional"],
                cwd=str(dest),
                check=True,
                capture_output=True,
                timeout=120,
            )

        return dest

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(
        self,
        input: str,
        context: AgentContext | None = None,
        **kwargs: Any,
    ) -> AgentResult:
        """Execute a query via the Claude Agent SDK subprocess.

        Spawns ``node index.mjs``, writes a JSON request to stdin, and
        reads sentinel-delimited JSON output from stdout.
        """
        denied = self._execution_denied_result()
        if denied is not None:
            return denied
        self._emit_turn_start(input)

        runner_dir = self._ensure_runner()

        # Build the request payload
        request = {
            "prompt": input,
            "api_key": self._api_key,
            "workspace": self._workspace,
            "allowed_tools": self._allowed_tools or [],
            "system_prompt": self._system_prompt,
            "session_id": self._session_id,
        }

        try:
            proc = subprocess.run(
                [self._node_executable, "index.mjs"],
                cwd=str(runner_dir),
                input=json.dumps(request),
                capture_output=True,
                text=True,
                timeout=self._timeout,
                env=runner_environment(),
            )
        except subprocess.TimeoutExpired:
            self._emit_turn_end(turns=1, error=True)
            return AgentResult(
                content=f"Claude Code agent timed out after {self._timeout}s.",
                turns=1,
                metadata={"error": True, "error_type": "timeout"},
            )

        if proc.returncode != 0:
            stderr = proc.stderr.strip() if proc.stderr else "Unknown error"
            logger.error(
                "claude_code_runner exited with code %d: %s",
                proc.returncode,
                stderr,
            )
            self._emit_turn_end(turns=1, error=True)
            return AgentResult(
                content=f"Claude Code agent failed: {stderr}",
                turns=1,
                metadata={"error": True, "returncode": proc.returncode},
            )

        # Parse sentinel-delimited output
        content, tool_results, metadata = self._parse_output(proc.stdout)

        self._emit_turn_end(turns=1)
        return AgentResult(
            content=content,
            tool_results=tool_results,
            turns=1,
            metadata=metadata,
        )

    # ------------------------------------------------------------------
    # Output parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_output(
        stdout: str,
    ) -> tuple[str, list[ToolResult], dict[str, Any]]:
        """Extract the sentinel-wrapped JSON from subprocess stdout.

        Returns ``(content, tool_results, metadata)``.
        """
        start = stdout.find(_OUTPUT_START)
        end = stdout.find(_OUTPUT_END)

        if start == -1 or end == -1:
            # No sentinels -- treat entire stdout as plain content
            return stdout.strip(), [], {}

        json_str = stdout[start + len(_OUTPUT_START) : end].strip()

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError:
            return stdout.strip(), [], {"parse_error": True}

        content = data.get("content", "")
        raw_tools = data.get("tool_results", [])
        metadata = data.get("metadata", {})

        tool_results = [
            ToolResult(
                tool_name=tr.get("tool_name", "unknown"),
                content=tr.get("content", ""),
                success=tr.get("success", True),
            )
            for tr in raw_tools
        ]

        return content, tool_results, metadata


__all__ = ["ClaudeCodeAgent", "runner_environment"]
