# Using the app

The ALP app is the same interface in the desktop app and in the browser at the address `alp
serve` prints. It has three areas:

- **Sidebar** (left). It starts with **New Chat**, then **Workspace** with Agents, Teams, MCP
  Servers, Connectors, Skills, Dashboard and Logs. Click the word Workspace to fold these away
  and give your chats the room; ALP remembers it. Below are your chats grouped by date, and at
  the bottom Settings and, as a rocket, Get Started. Hide the sidebar with the panel button at
  its top. In a narrow window it starts hidden and floats over the chat. Get Started opens with
  ALP's version, what ALP is and links to the repository and the changelog (in the desktop app,
  **What's New** opens [About](#about-and-release-notes) instead), then whether the server
  answers, how many models are on and **Start Chatting**.
- **Chat** (centre). A new chat greets you by the time of day: good morning from 5:00, good
  afternoon from 12:00 and good evening from 18:00. Type in the composer, which moves to the
  bottom with your first message. The model that will answer, and where it runs, is in the
  composer's lower corner. The suggestions under an empty composer, such as **Summarize a
  Text**, put the start of a request before what you typed, for you to finish; nothing is sent
  until you send it. Text you have not sent stays in the composer when you visit another page.
  It is never saved to disk, so it is gone when you quit ALP or reload the page. When chat can
  create teams (an operator session on a server with `[server] control_tools = true`), the empty
  composer suggests one. Each answer ends with Copy, Read Aloud (when voice output is on) and a
  line showing the engine, model, time and tokens. Click that line for the full trace.
- **System panel** (right). It shows the session's requests, input and output tokens, and
  energy, with this device's power and temperatures. It starts closed; show or hide it with ⌘I.
  ALP remembers your choice, but opens the panel by itself only in a window at least 1024
  pixels wide.

![The ALP app: the sidebar and a new chat with suggestions](../assets/screenshots/chat-light.png#only-light)
![The ALP app: the sidebar and a new chat with suggestions](../assets/screenshots/chat-dark.png#only-dark)

## First-run setup in the desktop app

The first time the desktop app opens, it asks where models should run. Nothing is installed,
started or downloaded until you confirm a choice, and you can change it later in Settings →
Models → Startup source.

- **Local Ollama** runs models on this computer and keeps everything on it. The app first looks
  for Ollama. If it isn't installed, choose **Download Ollama**
  ([ollama.com/download](https://ollama.com/download)), install it, open it once, then choose
  **Check Again**. Once Ollama is found, choose the model to start with:
  - The list puts the model recommended for this computer's memory first, then the chat models
    Ollama has already downloaded, then the other Qwen models ALP knows
    (`qwen3.5:0.8b`, `qwen3.5:2b`, `qwen3.5:4b`, `qwen3.5:9b`, `qwen3.8:27b`, `qwen3.6:35b`,
    `qwen4:35b-a3b`, `qwen3.5:122b`), each with its download size.
  - When the recommended model is already downloaded, setup preselects it; otherwise it
    preselects a downloaded model, so nothing new downloads unless you pick it.
  - **Other model…** takes any model name from [ollama.com](https://ollama.com/library).

  The note under the list says what will download. Continuing starts Ollama and downloads the
  model if it isn't there yet, which can take several gigabytes.
- **OpenAI-compatible server** connects to a server you run: LM Studio, vLLM, SGLang, llama.cpp
  or MLX. Each type shows the command that starts it, a link to get it and its usual address:

  | Server | Usual address | Start it with |
  |---|---|---|
  | LM Studio | `http://localhost:1234/v1` | the Developer tab in LM Studio |
  | vLLM | `http://localhost:8001/v1` | `vllm serve <model> --port 8001` |
  | SGLang | `http://localhost:30000/v1` | `python -m sglang.launch_server --model-path <model>` |
  | llama.cpp | `http://localhost:8080/v1` | `llama-server -m <model>.gguf --port 8080` |
  | MLX | `http://localhost:8080/v1` | `mlx_lm.server --model <model>` |

  Port 8000 on this computer is ALP's own server, so start vLLM or any other server on
  another port. Leave **Model ID** blank and choose **Find Models**: ALP asks the server for
  its models (with the API key, if you entered one) and lists them, with the first one
  chosen. Pick one, or choose **Other model…** and type an ID, then **Check and Connect**,
  which checks the server again before anything is saved. If the server doesn't list the
  model you typed, pick one of its models, or choose **Use … Anyway**. Ollama stays off.
- **Cloud provider** uses a hosted model with your own API key: Anthropic, OpenAI, Google
  Gemini, OpenRouter, DeepSeek, MiniMax or Atlas Cloud. Choose a provider, paste the key
  (**Get an API Key** opens the provider's key page) and choose **Verify Key**. ALP checks the
  key with the provider and, when it is valid, loads the provider's current chat models:
  ALP's suggestions first, then the rest of the provider's list. Embedding, image, audio and
  moderation models are left out. Pick a model, or choose **Other model…** and type any ID,
  then **Continue**: ALP saves the key in the system keychain and starts the cloud engine.
  When a provider answers the check in a way ALP can't read, the list shows ALP's
  suggestions and you can **Continue Anyway**. Your messages, and any files you share in a
  chat, go to that provider.

The progress screen shows each step. If a step fails, it says why in your language, offers
**Try Again** (and **Download Ollama** when Ollama is missing) and keeps the full error under
**Technical details**.

## The operator session in the desktop app

Approving a guarded action, such as a send, a connector or MCP write, or a shell or code
run, takes an operator session. The desktop app is the operator of the server it starts:
each time it starts `alp serve`, it creates a new random operator credential and gives it to
that server only, in the `ALP_OPERATOR_TOKEN` environment variable. The app's main window
exchanges the credential for an operator session. The credential stays in the app's memory.
It is never written to disk, logs or settings, and a restart of the server replaces it.

When the app starts while an `alp serve` from your terminal already uses port 8000, it connects
to that server instead of starting its own, and has no credential to give. That server writes its
own credential to `~/.alp/operator-token` (readable only by you) when it listens on a loopback
address and `ALP_OPERATOR_TOKEN` isn't set. Sign in with that token in **Settings → Operator**.

The app sends its credential only to its own server: the one whose scheme, host and port
match the server the app started. If Settings points the app at another server, even another
port on this computer, the app doesn't sign in on its own. See
[Approvals](approvals.md#the-operator-session).

Any program on this computer could open port 8000 before ALP's server does, so an answer on
that port proves nothing by itself. Before the app reports its server ready, and again before
it gives the main window the credential or sends the server a cloud key, it sends a new random
challenge to `/health/operator-proof`. Only a server that holds this run's credential can
answer it, and the answer doesn't reveal the credential. When another program answers
instead, the app sends it nothing and setup stops with *Another program answered on port
8000*. The app starts its server on `127.0.0.1` only, whatever `[server] host` says.

The same challenge, with the credential from the `operator-token` file, decides whether the app
connects to a server that is already running. It refuses one that can't answer: a server in a
container, one that listens on the network (`--host 0.0.0.0`), one with its own
`ALP_OPERATOR_TOKEN`, and one of another user or with another ALP folder. Setup then says that
another server is using port 8000. Stop that server, for example with `alp stop`, and choose
**Try Again**.

The server that the app starts ends with the app, also when the app crashes. When the server stops
by itself, the app returns to the setup screen within a few seconds and offers **Try Again**.
What you typed in the chat but did not send is back in the composer once the server runs again.

## Which ALP checkout the desktop app runs

The desktop app runs `uv sync` and `alp serve` from an ALP checkout on this computer. It uses
the first of:

1. `ALP_ROOT`, when it is set. The app uses this folder as given.
2. A checkout beside the app, or in a folder above it (an app built inside the checkout).
3. `~/alp`, `~/ALP` (where the app clones ALP), `~/projects/alp`, `~/src/alp`,
   `~/Developer/alp` and the other usual clone folders.
4. `<folder>/alp` or `<folder>/<any folder>/ALP`, where `<folder>` is `~/Documents`,
   `~/Desktop`, `~/Developer`, `~/projects`, `~/code` or a similar folder.

Outside `ALP_ROOT`, a folder counts only when its `pyproject.toml` names the ALP project and,
on macOS and Linux, you own the folder and that file and no other user can change them. On
Linux, write access for your primary group (a private group on most distributions) still
counts. The search above the app stops at a folder anyone can write to, such as `/tmp` above
a running AppImage. When nothing counts, the app clones ALP into `~/ALP`; if that folder
exists but fails these checks, setup says why. Remove write access for others
(`chmod -R go-w <folder>`), or set `ALP_ROOT`.

## Models in Settings

ALP uses every model source at the same time: Ollama, each OpenAI-compatible server it finds
and every cloud provider with a key. Settings → Models decides which of their models chat,
agents, the model picker and setup offer.

- **Active models** counts the models that are on. Until you turn a model on or off, the
  models the ALP server lists itself are on (local engines, your servers and the model ALP
  started with), and cloud catalogs stay off. **Use Defaults** goes back to that.
- **Startup source** (desktop app) is the source and model ALP starts with, with the same
  lists as first-run setup:
  - **Bundled Ollama**: pick the model from the downloaded and recommended ones. Without a
    choice, the desktop app picks the model for this computer's memory.
  - **Custom OpenAI-compatible server**: pick the server type. ALP uses the address and key
    set for it under Local Models, and **Load Models** asks that server for its models.
  - **Cloud provider**: once the provider's key is saved under Cloud Providers, ALP loads its
    current models. If the provider can't be asked, the list shows ALP's suggestions.

  Every list has **Other model…** for an ID that isn't listed. A change applies after ALP
  restarts; **Restart Now** does that.
- **Local Models** has a group for Ollama and one for each OpenAI-compatible server type
  (LM Studio, vLLM, SGLang, llama.cpp, MLX). Each group lists the models the ALP server found
  on it, each with an on/off switch. In the desktop app a server's group also has its address
  and optional API key: **Load Models** checks what the server offers at that address, and
  **Save Address** writes it to `~/.alp/config.toml` (`[engine.<server>] host`), used after
  ALP restarts. In the browser, set the address in that file. Models of other engines, such as
  NVIDIA NIM or LiteLLM, appear under **Other**.
- **Cloud Providers** has a group for Anthropic, OpenAI, Google Gemini, OpenRouter, DeepSeek,
  MiniMax and Atlas Cloud. In the desktop app, paste the provider's key there; ALP keeps it in
  the system keychain and turns on the provider's first model, so it is ready at once. In the
  browser, the keys come from the ALP server's environment. Once a provider has a key, its
  group lists the provider's own models (or ALP's suggestions when the provider can't be
  asked), each with a switch. Long lists show the models that are on and the first few others,
  with a search and **Show More Models**. A cloud model sends your messages to that provider.

Settings → Tools holds the Tavily key for the web search tool. In the desktop app it goes to
the system keychain. In the browser the ALP server saves it, and saving or removing it needs
the [operator session](approvals.md#what-needs-the-operator-session) (**Settings →
Operator**); signed out, the field says so and links there.

## Embeddings, memory and voice in Settings

These settings live on the ALP server, in `~/.alp/config.toml`. Changes save as you make them
and apply from the next message, so there is nothing to restart unless Settings says so.

- **Embeddings** picks the Ollama model that lets ALP find memories and knowledge by meaning:
  the recommended models first (each says how many languages it understands), then every other
  embedding model Ollama has. **Status** says whether Ollama runs and has the model, with
  **Download** when it doesn't. **Knowledge index** counts the passages the model has embedded.
  After you switch models, the others are found by keyword until you choose **Re-embed**, which
  shows its progress and can be stopped. The `dense`, `faiss` and `hybrid` memory backends pick
  up a new model after ALP restarts.
- **Memory** shows the memory backend and its entries. **Memory context** adds relevant
  memories to each message; with it on, set how many are added, the minimum relevance and the
  most tokens they may take up.
- **Dictation** turns on the microphone button. Choose the speech engine (**Automatic** uses
  Whisper on this device, then a cloud engine that has a key), the Whisper model and the
  language you speak. Each engine shows what it still needs, such as a package on the server or
  an API key. In the Mac app, macOS asks once whether ALP may use the microphone. To change your
  answer, open System Settings → Privacy & Security → Microphone.
- **Spoken Replies** turns on the read-aloud button and automatic reading. Choose the voice
  engine, then a voice: voices are grouped by language, and **Preview** plays a short sample
  in the voice's language at the chosen **Speaking rate**. Kokoro runs on this device; OpenAI,
  Cartesia and ElevenLabs send the reply text to their provider. Only the engine you choose gets
  the text: with Kokoro, nothing leaves this device even if a key for another engine is saved.

Deepgram, Cartesia and ElevenLabs keys go in the row under their engine; the desktop app keeps
them in the system keychain, the browser in the ALP server's credentials file. The OpenAI key
comes from Settings → Models → Cloud Providers.

## Choosing a model

Click the model in the composer or press ⌘K. The picker has two tabs:

- **Models** lists the models that are on in Settings → Models and where each runs. The ALP
  server reports this for every model, and the app shows it as is:
  - **Local**: the model runs on this machine or your local network, on one of ALP's local
    engines such as Ollama, or on a self-hosted NVIDIA NIM.
  - **Cloud**: your messages go to a hosted provider, such as one reached through LiteLLM or
    NVIDIA's hosted NIM API.

  A NIM model is Local when `NIM_HOST` is a loopback address (`localhost`, `127.0.0.1`), a
  private-network address (`10.x`, `172.16.x` to `172.31.x`, `192.168.x`, `fc00::/7`) or a
  `.local` name. Any other host, including NVIDIA's default `integrate.api.nvidia.com`, is
  Cloud.

  Use ↑ and ↓ to move and Return to choose. To delete a model Ollama downloaded, hover over it
  and click the trash icon. ALP asks before it deletes anything. **Manage Models…** opens
  Settings → Models.
- **Download** fetches a model from the Ollama registry. The model then runs locally and is
  turned on.

## Keyboard shortcuts

Use Ctrl instead of ⌘ on Windows and Linux. Settings → Keyboard Shortcuts shows the same list
with the keys for your platform. On keyboard layouts that type non-Latin letters, such as
Russian or Arabic, press the keys in the same positions as on an English layout.

| Shortcut | Action |
|---|---|
| ⌘K | Choose a model |
| ⇧⌘O | New chat (⌘N also works in the desktop app) |
| ⌘, | Open Settings |
| ⌘I | Show or hide the system panel |
| Return | Send the message |
| Shift-Return | New line in the message |
| Esc or ⌘. | Stop the answer that is being generated |
| Esc | Close the model picker, a dialog or the floating sidebar |
| ⇧⌘Space | Show or hide the quick-chat panel (desktop app on macOS) |

The quick-chat panel floats above other apps. It shows answers as plain text with simple
formatting. Only `https://` links are clickable, and they open in your default browser; other
links show as text. Until ALP's server is ready, the shortcut opens the main window instead. The
panel keeps its chat in `overlay-conversation.json` in the ALP folder (usually `~/.alp`), and the
main window adds its new messages to your chats. If you delete that chat in the main window, it
stays deleted until you continue it in the panel.

## Chats

- **New chat:** **New Chat** at the top of the sidebar, or ⇧⌘O. An empty chat is reused
  rather than adding another "New chat" to the list.
- **Search:** filter chats by title with the field above the list. Esc clears it.
- **Delete:** hover over a chat (or move to it with Tab) and click the trash icon. The chat
  is removed at once, and **Undo** in the notification brings it back.
- **Scrolling:** a chat opens at its latest message. You can keep typing while an answer streams. If you scroll up to read, the
  view stays put; **Jump to Latest** takes you back to the end.

## Approvals in chat

When a call in your chat needs your approval, the chat shows an approval card with the
tool, its effect, the reason it asks, the arguments (redacted) and a countdown, with
**Approve** and **Deny**. A change to an agent or a team also shows ALP's plan: a summary,
what will change and any warnings. The **Approval Bell** lists the same requests, plans
included. See [Approvals](approvals.md).

## Agents

Each managed agent has the tabs Interact, Overview, Skills, MCP Servers, Connectors,
Messaging Channels, Tasks, Memory, Learning and Logs. An agent uses only the skills, MCP
servers and connectors you grant it on those tabs
([Grants](agents.md#grants-what-a-managed-agent-may-use)):

- **Skills** assigns and unassigns installed skills, turns one on or off for the agent and
  shows whether the agent has what the skill needs. For a skill with MCP slots, choose the
  server each slot uses; a server the agent isn't granted is marked **(not granted)**, with
  a reminder to grant it on the MCP Servers tab. Install and write skills on the **Skills**
  page.
- **MCP Servers** grants and revokes managed servers and the servers from `config.toml`,
  and for each grant chooses **All permitted tools** (tools added later included) or
  **Selected tools**. **New Server** creates a server and grants it to this agent only.
- **Connectors** grants and revokes connected connectors, chooses their tools the same way
  and whether the agent's connector search includes what the connector synced (**Search
  its synced data**). **Let this agent use connectors** turns all of them off for the agent
  and keeps the grants.

Changes on these tabs wait until you choose **Review Changes**. ALP then checks them and
shows its plan (what will change, and warnings), and nothing changes until you choose
**Apply Changes**. Editing the instruction, switching the model and the connectors switch
work the same way, and send only the setting you changed. If the agent was changed
elsewhere in the meantime, for example in chat or another window, ALP loads the latest
version and offers **Review Again** instead of overwriting it.

**Archive Agent…** (in the agent's header and its list menu) shows what stops, then
archives the agent: it stops running, its grants stop giving access, and its history stays
on this computer. An archived agent leaves the list and can't be changed.

**New Agent** works the same way: after the template and settings, **Review Agent…** shows
the agent ALP would create, with its settings and any warnings, and nothing is created until
you choose **Create Agent**. Cancelling the review keeps what you typed.

A notice at the top of the Agents page lists the agents that have no skill, MCP server or
connector at all, with a link to each. **Dismiss** hides it until that list of agents
changes.

## Teams

The **Teams** page lists your teams with their status, lead, member count and schedule;
**Show archived teams** adds the archived ones. Create a team, import one from a template,
and open a team to see who takes part in a run (each agent's model and where it runs, its
tools and the data it receives), run it, read its past runs and its change log. Every change
shows its plan first, as on the Agents page. See [Teams](teams.md).

## About and release notes

**About ALP** in the desktop app shows the version you are running and what is new in exactly that
version. Open it from:

- the **ALP** menu on macOS,
- the menu of the tray icon on Windows and Linux,
- **What's New** in Get Started, on every system.

The notes are part of the installed app, so they also open without a network connection, and
opening About connects to nothing. They are in English. Links in them show as text. If the changelog
had no entry for the version when the app was built, About says so instead of showing the notes of
another version.

## Language, appearance and accessibility

Settings → Appearance has:

- **App language** defaults to **Automatic**: ALP uses the first language in your device or
  browser preferences that it supports, and English if there is none. Regional variants such
  as German (Austria) use the base language. The line below the setting names the language in
  use.
  - Choose English, Deutsch, Türkçe, Español (España), Français or العربية here or during
    desktop setup. Your choice applies immediately, stays on this device and wins over the
    device language. If ALP can't save it, a message says so, and the choice lasts until you
    close the app.
  - Select **Automatic** again to follow your device or browser, also when its languages
    change while ALP is open.
  - German, Turkish and Spanish address you informally (`du`, `sen`, `tú`), French with
    `vous`. Arabic switches the interface to right-to-left.
  - The desktop app's menus, tray, quick chat window and microphone request use the same
    language. macOS picks the language of the microphone request itself, from your system
    languages.
  - Your chats, names, files and logs stay as they are. So do the descriptions of tools, which
    the models read, and error details that come from the server or a provider.
- **Theme:** Light, Dark or System. System follows macOS and switches as soon as the system
  appearance changes.
- **Text size:** Small, Default or Large. It scales all interface text. Browser zoom works on
  top of it.

The app also follows these system settings:

- **Reduce Motion** stops decorative animation. Loading spinners keep turning slowly.
- **Increase Contrast** (`prefers-contrast: more`) darkens secondary text and borders.
- **High-contrast modes** (`forced-colors`) use the system colours for focus rings.

Every control can be reached and used from the keyboard, and screen readers hear when ALP
starts and finishes an answer.

The app language is independent of the language you use in chats and dictation. Dictation
auto-detects the spoken language by default. To specify a language for the configured speech
backend, set `language = "de"`, `"tr"` or `"ar"` in the server's `[speech]` settings when the
backend supports that language.
