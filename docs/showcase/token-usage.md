---
title: Track Your Token Usage
description: See how many tokens your local models process, measured on your own machine
---

# 🔢 Track Your Token Usage

ALP can record every inference call you make: the input and output tokens, the latency and the
energy. The numbers are counted and kept on your machine; nothing is shared or uploaded. ALP
counts tokens and never estimates prices.

## What you see

- **System panel** (in the chat, web and desktop app): the session's requests, total tokens,
  input tokens and output tokens.
- **Dashboard → Tokens**: the same counts with the exact number on hover, and the energy the
  same tokens would take on GPT-6.2 Sol, Claude Fable 5.2 and Gemini 3.1 Pro, estimated from
  each model's size and published per-token energy figures.

Large counts are shortened in your interface language, for example `12.3K` or `1.5M`.

Cloud models you route requests to are left out: only local inference counts.

## How to set it up

Token counts come from local telemetry, which is off by default. Turn it on and restart the
server (or the desktop app):

```bash
alp config set telemetry.enabled true
```

Then inspect the records yourself:

```bash
alp telemetry stats    # calls, tokens in and out, latency and energy per model and engine
alp telemetry export   # every record
alp telemetry clear    # delete them
```

The server returns the same session summary at `GET /v1/usage`; see
[API Server](../deployment/api-server.md).

→ **[Telemetry & Traces](../user-guide/telemetry.md)**: what is measured and where it is stored.

→ **[Privacy](../telemetry.md)**: what ALP keeps on your machine and what connects out.
