# Morning Digest

A personalized daily briefing that collects data from your connected services, synthesizes a spoken narrative with a local LLM, and delivers it as audio via text-to-speech.

## Quickstart (5 minutes)

### 1. Install and set up ALP

```bash
git clone https://github.com/devsolux/alp.git
cd alp
uv sync --extra dev
```

### 2. Start a local LLM via Ollama

```bash
# Install Ollama: https://ollama.com
ollama pull qwen3.5:9b    # or any model you prefer
```

### 3. Configure the digest

Edit `~/.alp/config.toml`:

```toml
[engine]
default = "ollama"

[intelligence]
default_model = "qwen3.5:9b"

[digest]
enabled = true
schedule = "0 6 * * *"          # 6 AM daily (cron syntax)
timezone = "Europe/Berlin"
persona = "alp"
honorific = "sir"               # or "ma'am", "boss", etc.
tts_backend = "cartesia"        # or "openai_tts", "elevenlabs", "kokoro"
voice_id = "c8f7835e-28a3-4f0c-80d7-c1302ac62aae"  # Alistair (British male)
voice_speed = 1.2
sections = ["health", "messages", "calendar", "world"]

[digest.health]
sources = ["oura"]

[digest.messages]
sources = ["gmail", "google_tasks", "slack", "imessage"]

[digest.calendar]
sources = ["gcalendar"]

[digest.world]
sources = ["weather", "hackernews", "news_rss"]
```

### 4. Connect your connectors

```bash
# Google (one sign-in covers Gmail, Calendar, Tasks, Contacts, Drive, Chat, Docs,
# Sheets and Slides)
alp connect gdrive
# The first time it asks for your OAuth client's Client ID and Client Secret
# (hidden as you type), then opens the browser sign-in. Set the client up first:
# Gmail, Calendar and Tasks are read through Google's MCP servers, which need
# their MCP APIs enabled and the client marked for use by an AI agent
# (see "Google sign-in" in channels-and-connectors.md)

# Oura Ring (personal access token from https://cloud.ouraring.com/personal-access-tokens)
alp connect oura

# Spotify and Strava (browser sign-in; the first time asks for the app's client ID and secret)
alp connect spotify
alp connect strava

# Weather (OpenWeatherMap key, free at https://openweathermap.org/api)
alp connect weather --location "San Francisco,CA,US"

# GitHub notifications (a classic token with the `notifications` scope,
# from https://github.com/settings/tokens)
alp connect github_notifications
```

Tokens and keys are asked for at a hidden prompt, and Oura, GitHub and Weather check them
with the service before they are saved. To script it, export the secret and pass its name, for example
`alp connect oura --token-env OURA_TOKEN`.

News RSS needs no account. Configure your feeds in a file:

```bash
cat > ~/.alp/connectors/news_rss.json << 'EOF'
{"feeds": [
  {"name": "Arxiv CS.AI", "url": "https://rss.arxiv.org/rss/cs.AI"},
  {"name": "TechCrunch", "url": "https://techcrunch.com/feed/"},
  {"name": "Bloomberg", "url": "https://feeds.bloomberg.com/markets/news.rss"},
  {"name": "WSJ", "url": "https://feeds.a.dj.com/rss/RSSWorldNews.xml"}
]}
EOF
```

Hacker News, iMessage and Apple Music need no account, but they connect only when you ask:
click **Connect** on their cards, or run `alp connect hackernews` (and `imessage`,
`apple_music`). iMessage needs Full Disk Access and Apple Music needs Automation access to
Music; see [Apple connectors](channels-and-connectors.md#apple-connectors).

These sources also give read-only tools, while they are connected, to the managed agents you
grant them (see [Connectors](channels-and-connectors.md#connectors)):

| Source | Agent tools |
|---|---|
| Weather | `weather_current`, `weather_forecast` (the saved location unless the agent names another) |
| News / RSS | `news_rss_list_feeds` (shows each feed's host only), `news_rss_latest`, `news_rss_search`; they read only your configured feeds |
| Hacker News | `hackernews_stories` (top, new, best, ask, show), `hackernews_read_story` (with its top-level comments) |
| Oura | `oura_daily_summaries` (sleep, readiness and activity for up to 92 days) |
| Strava | `strava_recent_activities`, `strava_get_activity` |
| Spotify | `spotify_recently_played`; ALP asks Spotify only for recently played tracks, so top tracks and playback aren't available |
| GitHub notifications | `github_notifications_list`, and `github_notifications_mark_read`, which changes data |

A feed that fails is named in the News / RSS status; the sync fails only when every feed does.

### 5. Set your TTS API key

```bash
# Cartesia (sign up at https://play.cartesia.ai)
export CARTESIA_API_KEY="sk_car_..."

# Or OpenAI (https://platform.openai.com/api-keys)
export OPENAI_API_KEY="sk-proj-..."

# Or ElevenLabs (https://elevenlabs.io/app/settings/api-keys)
export ELEVENLABS_API_KEY="<ELEVENLABS_API_KEY>"
```

To use ElevenLabs, edit the following settings in your `[digest]` section.
Use a voice ID available through your ElevenLabs plan.

```toml
tts_backend = "elevenlabs"
voice_id = "6WwXjDDEMyNmFG95zycZ"  # Eldrin
```

Cloud text-to-speech sends the digest narrative, which can contain personal
information from connectors, to the provider. `--text-only` skips playback
and still generates audio. To synthesize locally, select `tts_backend = "kokoro"`
with an installed Kokoro backend and a Kokoro voice ID.

### 6. Run your first digest

```bash
alp digest --fresh
```

The digest will:
1. Collect data from all connected sources
2. Synthesize a spoken briefing with Qwen3.5 9B
3. Generate audio with your configured voice
4. Print the text and play the audio

## CLI Commands

```bash
alp digest --fresh          # Generate a new digest now
alp digest                  # Show today's cached digest
alp digest --text-only      # Print text without audio
alp digest --history        # Show past digests
alp digest --schedule "0 6 * * *"   # Set daily schedule
alp digest --schedule off   # Disable schedule
alp digest --schedule       # Show current schedule
```

`--schedule` rejects an invalid cron expression and leaves the config unchanged.

## Saying "Good morning"

When chatting with ALP (via CLI, desktop, or browser), saying "Good morning" or "morning digest" automatically triggers the digest — no need to use the `digest` command explicitly.

## Configuration Reference

### Sections

The `sections` list controls what the digest covers, in order of priority:

| Section | Sources | What it provides |
|---------|---------|-----------------|
| `health` | `oura`, `apple_health`, `strava` | Sleep, readiness, activity, workouts. Apple Health totals always cover whole days, and count steps that reach the Mac up to 30 days late |
| `messages` | `gmail`, `google_tasks`, `slack`, `notion`, `imessage`, `github_notifications` | Email triage, tasks, texts, Slack, PRs |
| `calendar` | `gcalendar` | Today's events and schedule |
| `world` | `weather`, `hackernews`, `news_rss` | Weather forecast, tech news, RSS feeds |
| `music` | `spotify`, `apple_music` | Recently played tracks (opt-in) |

### TTS Voices

Cartesia uses `sonic-3` by default. Set `CARTESIA_MODEL` to use another
supported model; an explicit backend constructor model takes precedence.
For example: `CARTESIA_MODEL=sonic-3.5 alp digest --fresh`.

**Cartesia** (recommended — natural, expressive):
| Voice | ID | Description |
|-------|----|-------------|
| Alistair | `c8f7835e-28a3-4f0c-80d7-c1302ac62aae` | Sophisticated British male |
| Benedict | `3c0f09d6-e0d7-499c-a594-70c5b7b93048` | Polished, formal British male |
| Harrison | `df89f42f-f285-4613-adbf-14eedcec4c9e` | Crisp, professional British male |
| Sterling | `b134c304-d095-4d2b-a77a-914f5e8e84e7` | Deep, commanding, dignified |

**OpenAI TTS**:
| Voice | Description |
|-------|-------------|
| `onyx` | Deep male |
| `nova` | Female, warm |
| `alloy` | Neutral |
| `shimmer` | Female, expressive |

### Persona

The `persona` field loads a prompt file from `configs/alp/prompts/personas/{name}.md`. The default `alp` persona delivers briefings with dry British wit, prioritizes urgent items, and interprets health data as trends rather than raw numbers.

To create a custom persona, add a new `.md` file in the personas directory.

### News Feeds

Add any RSS or Atom feed to `~/.alp/connectors/news_rss.json`:

```json
{"feeds": [
  {"name": "Arxiv CS.AI", "url": "https://rss.arxiv.org/rss/cs.AI"},
  {"name": "Arxiv CS.LG", "url": "https://rss.arxiv.org/rss/cs.LG"},
  {"name": "NYT Top Stories", "url": "https://rss.nytimes.com/services/xml/rss/nyt/HomePage.xml"},
  {"name": "TechCrunch", "url": "https://techcrunch.com/feed/"},
  {"name": "Bloomberg Markets", "url": "https://feeds.bloomberg.com/markets/news.rss"},
  {"name": "WSJ World News", "url": "https://feeds.a.dj.com/rss/RSSWorldNews.xml"},
  {"name": "Hacker News", "url": "https://hnrss.org/frontpage"}
]}
```

## API Endpoints

The digest is also available via the FastAPI server:

```bash
alp serve  # Start the server

# GET  /api/digest           — Get today's digest text
# GET  /api/digest/audio     — Stream the digest audio (MP3)
# POST /api/digest/generate  — Force re-generation
# GET  /api/digest/history   — Past digests
# GET  /api/digest/schedule  — Current schedule config
# POST /api/digest/schedule  — Update schedule {"enabled": true, "cron": "0 6 * * *"}
```

## Frontend

The desktop and browser apps show an inline audio player when a digest is generated.

The digest sources are in the **External** section of the Connectors page:

- **GitHub Notifications**, **Oura Ring** and **Weather** link to the page where you create
  the token or key, and ask for it on the card. ALP checks it with the service before saving it.
- **Hacker News** connects with one click.
- **News / RSS** takes one feed URL per line.
- **Spotify** and **Strava** show the redirect URI to add to your app, then open the
  provider's sign-in in the browser.

An agent's **Connectors** tab connects GitHub, Oura, Weather and Hacker News the same way;
set up Spotify, Strava and News / RSS on the Connectors page.

## Troubleshooting

**"No digest for today"** — Run `alp digest --fresh` to generate one.

**Empty sections** — Check connector status with `alp connect --list`. Google, Spotify and Strava access tokens expire after a few hours and are refreshed automatically. If the service refuses the refresh, the sync asks you to disconnect the source and connect it again. A Google source that fails with HTTP 401 or 403 names what to change in Google Cloud; see [Google sign-in](channels-and-connectors.md#google-sign-in).

**Weather not working** — OpenWeatherMap API keys can take up to 2 hours to activate after creation. Use the format `City,State,Country` (e.g., `Palo Alto,CA,US`).

**GitHub 401 or 403** — GitHub's notifications API accepts only a personal access token (classic) with the `notifications` or `repo` scope, not a fine-grained token. Create a classic token at https://github.com/settings/tokens, then run `alp connect github_notifications` again. ALP sends GitHub's API version `2022-11-28` with every request.

**Audio not playing** — Ensure `CARTESIA_API_KEY` or `OPENAI_API_KEY` is set. Check credits at https://play.cartesia.ai or https://platform.openai.com.

On native Windows, install the playback dependencies with
`uv sync --extra speech`. If an external audio player is unavailable,
the digest command decodes the saved file and plays it through PortAudio. The
command shows the digest text first, waits for playback to finish, and reports
playback errors. Use `--text-only` to skip playback or Ctrl+C to stop playback.
