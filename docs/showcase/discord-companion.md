---
title: Discord Companion
description: Message your ALP agent from Discord on your phone, laptop or anywhere Discord runs
---

# 💬 Discord Companion

Connect ALP to a Discord bot and you can message your agent from any device that runs Discord.
`alp serve` passes each incoming message to the agent you choose and posts the reply. Each
chat gets its own session, so separate conversations do not mix.

## What you can ask

Whatever the agent and its tools can do. With the orchestrator agent and the right tools:

- "What's on my calendar tomorrow?", with the Google Calendar connector.
- "Remember that Sam's birthday is March 12.", with the `memory_manage` tool, which writes it to
  [`MEMORY.md`](persistent-memory.md).
- "Summarize the last hour in `#deploys`.", with the Slack connector or the Slack MCP server.

## What stays on your machine

- The model runs where you configure it; with Ollama, on your machine.
- **Discord carries the messages.** What you send the bot and what it replies passes through
  Discord's servers, like any other Discord message.
- Anyone who can message the bot can talk to the agent and use its tools. Keep the bot in a
  private server, and give the agent only the tools it needs.

`alp scan --data-boundaries` reports what an enabled channel can expose.

## What you need

- A Discord application with a bot, created in the
  [Discord Developer Portal](https://discord.com/developers/applications), with the
  **Message Content** intent turned on.
- The bot's token in the `DISCORD_BOT_TOKEN` environment variable.
- ALP with the Discord extra: `uv sync --extra channel-discord`.

## How to set it up

Enable the channel in `~/.alp/config.toml`:

```toml
[channel]
enabled = true
default_channel = "discord"
default_agent = "orchestrator"

[channel.discord]
allowed_senders = ["987654321098765432"]   # your Discord user ID
```

The bot answers only the user IDs in `allowed_senders`; an empty list answers nobody. To
copy your ID, turn on **Developer Mode** in Discord's advanced settings, then right-click
your name and choose **Copy User ID**. A message from anyone else leaves one `INFO` line in
the server log with their ID.

Then start the server, and message the bot:

```bash
alp serve
```

→ **[User Guide: Channels](../user-guide/channels.md)**: every supported channel and its
credentials.

→ **[External MCP Servers](../user-guide/mcp-external-servers.md)**: give the agent tools from
other services.

→ **[Tutorial: Messaging Hub](../tutorials/messaging-hub.md)**: triage and replies across
several channels.
