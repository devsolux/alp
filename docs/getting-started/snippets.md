---
title: Code Snippets
description: Copy-paste patterns for common ALP tasks
---

# Code Snippets

Ready-to-use patterns for the most common ALP tasks. Each snippet is self-contained and copy-pasteable.

## Ask a Question (3 lines)

```python
from alp import ALP

with ALP() as j:
    print(j.ask("What is the capital of France?"))
```

## Stream Tokens (4 lines)

```python
import asyncio
from alp import ALP

async def main():
    with ALP() as j:
        async for token in j.ask_stream("Tell me a story"):
            print(token, end="", flush=True)

asyncio.run(main())
```

## Agent with Tools (5 lines)

```python
from alp import ALP

with ALP() as j:
    result = j.ask_full(
        "Search the web for the latest Python release",
        agent="orchestrator",
        tools=["web_search", "think"],
    )
    print(result["content"])
```

## Memory: Index + Search (6 lines)

```python
from alp import ALP

with ALP() as j:
    j.memory.index("./docs/", chunk_size=512)
    results = j.memory.search("deployment options")
    for r in results:
        print(f"[{r['score']:.3f}] {r['content'][:100]}")
```

## Recipe TOML (4 lines)

Define an agent pipeline in TOML — no code required:

```toml
[recipe]
name = "research_assistant"
agent = "orchestrator"
tools = ["web_search", "think", "file_read"]
prompt = "Research the given topic and write a summary."
```

Run with: `alp compose run research_assistant "quantum computing advances"`

## API Server (1 command)

```bash
alp serve --port 8000 --engine ollama --model qwen3.5:9b
```

Any OpenAI-compatible client works against this endpoint.

## Docker Deployment (2 commands)

```bash
export ALP_API_KEY="$(openssl rand -hex 32)"
docker compose -f deploy/docker/docker-compose.yml up -d
```

This starts ALP and Ollama. See [Docker](../deployment/docker.md).

## Custom Tool (10 lines)

```python
from alp.core.registry import ToolRegistry
from alp.core.types import ToolResult
from alp.tools._stubs import BaseTool, ToolSpec

@ToolRegistry.register("my_tool")
class MyTool(BaseTool):
    tool_id = "my_tool"

    @property
    def spec(self):
        return ToolSpec(name="my_tool", description="My custom tool",
                        parameters={"type": "object", "properties": {"input": {"type": "string"}}})

    def execute(self, **params):
        return ToolResult(tool_name="my_tool", content=f"Processed: {params.get('input', '')}", success=True)
```

## Multi-Model Routing (5 lines)

```python
from alp import ALP

j = ALP()
# Router automatically selects the best model per query
simple = j.ask("What is 2+2?")            # routes to a small, fast model
complex = j.ask("Analyze this research paper...")  # routes to capable model
j.close()
```

## Human-in-the-Loop Confirmation

```python
from alp import ALP
from alp.core.run_context import Actor, RunContext, use_run
from alp.security.approvals import PromptApprover
from alp.tools.approval_store import ApprovalStore

def ask(card: str) -> bool:
    return input(f"{card}\nApprove? [y/N] ").strip().lower() == "y"

approver = PromptApprover(ApprovalStore(), ask, operator_id="me")
run = RunContext(actor=Actor(kind="cli", id="me", operator_id="me"), approver=approver)
with ALP() as j, use_run(run):
    result = j.ask_full(
        "Delete old log files in /tmp",
        agent="orchestrator",
        tools=["shell_exec", "file_read"],
    )
    print(result["content"])
```

A call that runs a command, such as `shell_exec`, always needs approval. Without a run
whose approver asks, it does nothing and returns `approval_required`. See
[Approvals](../user-guide/approvals.md#in-python).
