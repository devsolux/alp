---
title: Memory That Doesn't Reset
description: Tell ALP something once, and every later conversation knows it
---

# 🧠 Memory That Doesn't Reset

ALP keeps what it should know about you in three plain Markdown files. Each conversation starts
by reading them, so a preference you stated once still applies next month, in an unrelated
conversation.

| File | What it holds | Example line |
|---|---|---|
| `~/.alp/SOUL.md` | How the agent should behave: tone, length, what to push back on | `Be concise. Challenge weak assumptions.` |
| `~/.alp/MEMORY.md` | Facts about you, your projects and your preferences | `I deploy to Postgres, never MySQL.` |
| `~/.alp/USER.md` | Who you are: your role, team and context | `Backend engineer on the payments team.` |

## How it works

- **They are loaded at the start of each conversation.** ALP adds each file to the system
  prompt. A missing or empty file is skipped, and each file is capped in length so it cannot
  crowd out the rest of the prompt.
- **The agent can add to them.** With the `memory_manage` and `user_profile_manage` tools
  enabled, the agent records a new fact in `MEMORY.md` or `USER.md` during a conversation. It
  can also change or remove a whole entry.
- **You stay in charge.** Open the files in any editor. Delete a line and the next conversation
  does not know it. Nothing is hidden in a vector database or an embedding cache.
- **Personas keep contexts apart.** `~/.alp/personas/work/` holds its own three files; choose
  it with `alp ask --persona work`, or use `--persona none` to load no persona at all.

These files are separate from ALP's searchable [memory backend](../user-guide/memory.md), which
indexes documents for the agent to look up on demand.

## How to set it up

Create the files you want and write a few lines in each:

```bash
$EDITOR ~/.alp/SOUL.md ~/.alp/MEMORY.md ~/.alp/USER.md
```

→ **[User Guide: Agents](../user-guide/agents.md)**: the *Persistent Persona* section covers
where the files live, how they are loaded and how named personas work.

→ **[Tutorial: Deep Research Assistant](../tutorials/deep-research.md)**: an agent that uses
them alongside the searchable memory backend.
