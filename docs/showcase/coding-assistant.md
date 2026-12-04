---
title: Offline Code Reviewer
description: Review a diff, explain code and fix tests with a local model, without an internet connection
---

# 🛠️ Offline Code Reviewer

The `code-assistant` preset gives an agent file, shell and code-execution tools on top of a
local model. It reads your repository directly, so you can review a change, explain a module or
chase a failing test with no network connection once the model is downloaded.

## What you can ask

- **Review**: "Review the changes in `git diff main` and list the bugs."
- **Explain**: "Read `src/server.py` and explain how requests are routed."
- **Debug**: paste a traceback, and the agent opens the files in the stack and suggests a fix.
- **Test**: "Write pytest tests for `parse_config`, including the edge cases."

The agent asks before it runs code or shell commands.

## What stays on your machine

- With a local engine such as Ollama, your code, the prompts and the answers stay on your
  machine.
- The agent reads files in place. Nothing is uploaded to build its context.
- Tools that use the network, such as web search, work only while you are online; leave them
  out of the configuration to keep a session fully offline.

## How to set it up

```bash
alp init --preset code-assistant
ollama pull qwen3.5:9b
alp ask "Review the changes in git diff main and list the bugs"
```

To use the same model from an editor extension that accepts an OpenAI-compatible endpoint, run
`alp serve` and point the extension at `http://localhost:8000/v1`.

→ **[User Guide: Code Assistant](../user-guide/code-assistant.md)**: the preset, its tools and
its settings.

→ **[Tutorial: Code Companion](../tutorials/code-companion.md)**: the ReAct agent with git, file
and shell tools, step by step.

→ **[Quickstart](../getting-started/quickstart.md)**: the server and its OpenAI-compatible
endpoints.
