"""Entry point of the sandbox image: answers one request of ``ContainerRunner``.

Reads the JSON payload from stdin, runs the agent it names and writes the result
to stdout between the markers that ``ContainerRunner`` looks for. A request that
fails is answered too, with ``error`` set. Only a crash exits with another code
than 0.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

from alp.core.config import load_config
from alp.core.registry import AgentRegistry
from alp.engine._discovery import get_engine
from alp.sandbox.runner import _OUTPUT_END, _OUTPUT_START

logger = logging.getLogger(__name__)


def run_request(request: Any) -> dict[str, Any]:
    """Run the agent that *request* names and return the runner's result dict."""
    if not isinstance(request, dict):
        raise ValueError("The request must be a JSON object.")
    for name in ("prompt", "agent_id", "model"):
        if not isinstance(request.get(name), str):
            raise ValueError(f"The request needs the text field '{name}'.")
    agent_id, model = request["agent_id"], request["model"]
    if not AgentRegistry.contains(agent_id):
        raise ValueError(
            f"Unknown agent: {agent_id}. Available: {', '.join(AgentRegistry.keys())}"
        )

    # Engines and tools read their keys from the environment. The runner sends them
    # in the payload, because `docker inspect` shows the variables of a container.
    os.environ.update(request.get("_secrets") or {})
    if workspace := request.get("_workspace"):
        os.chdir(workspace)

    resolved = get_engine(load_config(), model=model or None)
    if resolved is None:
        raise RuntimeError(
            f"No inference engine for model '{model}' is reachable from the container. "
            "ContainerRunner starts it without a network, so the engine has to run "
            "inside the container."
        )
    _, engine = resolved
    try:
        result = AgentRegistry.get(agent_id)(engine, model).run(request["prompt"])
    finally:
        engine.close()

    return {
        "content": result.content,
        "tool_results": [
            {
                "tool_name": tool.tool_name,
                "content": tool.content,
                "success": tool.success,
            }
            for tool in result.tool_results
        ],
        "metadata": result.metadata,
        "error": bool(result.metadata.get("error", False)),
    }


def frame(result: dict[str, Any]) -> str:
    """Put *result* between the markers of the runner.

    Text from a model can contain a marker. Its first dash is escaped, which is
    the same JSON, so that the text cannot end the answer early.
    """
    body = json.dumps(result, default=str)
    for marker in (_OUTPUT_START, _OUTPUT_END):
        body = body.replace(marker, f"\\u002d{marker[1:]}")
    return f"{_OUTPUT_START}\n{body}\n{_OUTPUT_END}\n"


def main() -> None:
    """Answer the request on stdin."""
    # Only the answer goes to stdout. Whatever the agent and its child processes
    # print goes to stderr, so it cannot pass for the answer.
    answer = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

    try:
        result = run_request(json.load(sys.stdin.buffer))
    except Exception as exc:
        logger.exception("The sandbox request failed")
        failure = {"error": True, "error_type": type(exc).__name__}
        result = {
            "content": f"Sandbox request failed: {exc}",
            "metadata": failure,
            **failure,
        }
    with answer:
        answer.write(frame(result))


if __name__ == "__main__":
    main()


__all__ = ["frame", "main", "run_request"]
