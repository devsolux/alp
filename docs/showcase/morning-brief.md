---
title: Morning Brief
description: Your mail, calendar, tasks, health data and news, summarized by a local model every morning
---

# ☕ Morning Brief

ALP's **morning digest** collects what happened overnight from the services you connect and
has a local model write it up as one short briefing. You can read it as text, or have it read
aloud.

## What you get

The digest covers the sections you list, in the order you list them:

- **Messages**: Gmail, Google Tasks, Slack, Notion, iMessage and GitHub notifications.
- **Calendar**: today's events from Google Calendar.
- **Health**: sleep, readiness and workouts from Oura, Apple Health or Strava.
- **World**: the weather, Hacker News and the RSS or Atom feeds you choose.

Run it on demand with `alp digest --fresh`, set a daily schedule, or say "good morning" in a
chat with ALP.

## What stays on your machine

- The briefing is written by the model you configure. With a local engine such as Ollama, the
  collected data is summarized on your machine.
- Each connector talks only to its own service (Gmail to Google, Oura to Oura), using
  credentials you set up.
- **Choose a local voice.** Every digest is also turned into audio, and the default voice
  backend, Cartesia, is a cloud service that receives the briefing text. So do OpenAI and
  ElevenLabs. `tts_backend = "kokoro"` speaks it on your machine instead. `--text-only` only
  skips playback; it does not skip the voice.

## What you need

- A machine that is on when the digest runs, with ALP installed.
- A local model, for example `ollama pull qwen3.5:9b`.
- Credentials for the services you want summarized.
- For a local voice: the `voice` extra (`uv sync --extra voice`) and `espeak-ng`
  (`brew install espeak-ng` on macOS).

## How to set it up

Enable the digest in `~/.alp/config.toml`:

```toml
[digest]
enabled = true
tts_backend = "kokoro"       # local voice
voice_id = "bm_george"
sections = ["messages", "calendar", "world"]

[digest.messages]
sources = ["gmail", "google_tasks"]

[digest.calendar]
sources = ["gcalendar"]

[digest.world]
sources = ["weather", "news_rss"]
```

Then generate one and set a schedule:

```bash
alp digest --fresh                   # generate a briefing now and play it
alp digest --schedule "0 7 * * *"    # every day at 7:00
```

→ **[User Guide: Morning Digest](../user-guide/morning-digest.md)**: every section, source,
voice and setting.

→ **[Channels & Connectors](../user-guide/channels-and-connectors.md)**: connecting Gmail,
Google Calendar, Slack and the other sources.

→ **[Tutorial: Scheduled Personal Ops](../tutorials/scheduled-ops.md)**: the scheduled-agent
pattern behind it, if you want to build your own.
