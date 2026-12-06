# Using the app

The ALP app is the same interface in the desktop app and in the browser at the address `alp
serve` prints. It has three areas:

- **Sidebar** (left). It shows the model in use and where it runs, then the main sections
  (Chat, Agents, Data Sources, Dashboard, Logs). Below those are your chats grouped by date,
  and at the bottom Get Started and Settings. Hide it with the panel button at its top. In a
  narrow window it starts hidden and floats over the chat.
- **Chat** (centre). Type in the composer at the bottom. Each answer ends with Copy, Read
  Aloud (when voice output is on) and a line showing the engine, model, time and tokens. Click
  that line for the full trace.
- **System panel** (right). It shows the session's requests, input and output tokens, and
  energy, with this device's power and temperatures. Toggle it with ⌘I.

## First-run setup in the desktop app

The first time the desktop app opens, it asks where models should run. Nothing is installed,
started or downloaded until you confirm a choice, and you can change it later in Settings →
Models → Inference source.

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

Settings → Models → Inference source changes the choice later, with the same lists:

- **Bundled Ollama**: pick the model from the downloaded and recommended ones. Without a
  choice, the desktop app picks the model for this computer's memory.
- **Custom OpenAI-compatible server**: **Load Models** asks the server for its models.
- **Cloud provider**: once the provider's key is saved under API Keys, ALP loads its current
  models. If the provider can't be asked, the list shows ALP's suggestions.

Every list has **Other model…** for an ID that isn't listed. A change applies after you
restart ALP.

## Choosing a model

Click the model at the top of the sidebar or press ⌘K. The picker has three tabs:

- **Installed** lists your models and where each runs. The ALP server reports this for every
  model, and the app shows it as is:
  - **Local**: the model runs on this machine or your local network, on one of ALP's local
    engines such as Ollama, or on a self-hosted NVIDIA NIM.
  - **Cloud**: your messages go to a hosted provider, such as one reached through LiteLLM or
    NVIDIA's hosted NIM API.

  A NIM model is Local when `NIM_HOST` is a loopback address (`localhost`, `127.0.0.1`), a
  private-network address (`10.x`, `172.16.x` to `172.31.x`, `192.168.x`, `fc00::/7`) or a
  `.local` name. Any other host, including NVIDIA's default `integrate.api.nvidia.com`, is
  Cloud.

  Use ↑ and ↓ to move and Return to choose. To delete a downloaded model, hover over it and
  click the trash icon. ALP asks before it deletes anything.
- **Download** fetches a model from the Ollama registry. The model then runs locally.
- **Cloud** stores API keys for cloud providers (in the desktop app) and lists each connected
  provider's models. For a provider whose key the ALP server has, the list is the provider's
  own, fetched by the server and cached for 10 minutes; otherwise it is ALP's suggestions.
  The first eight show, and the search field finds the rest. **Or enter any cloud model ID**
  uses a model that isn't listed. A cloud model sends your messages to that provider.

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

## Chats

- **New chat:** the pen button at the top of the sidebar, or ⇧⌘O. An empty chat is reused
  rather than adding another "New chat" to the list.
- **Search:** filter chats by title with the field above the list. Esc clears it.
- **Delete:** hover over a chat (or move to it with Tab) and click the trash icon. The chat
  is removed at once, and **Undo** in the notification brings it back.
- **Scrolling:** you can keep typing while an answer streams. If you scroll up to read, the
  view stays put; **Jump to Latest** takes you back to the end.

## Language, appearance and accessibility

Settings → Appearance has:

- **App language** defaults to **Automatic (device language)**. ALP uses the first supported
  language in your device or browser preferences and falls back to English if none match.
  Regional variants such as German (Austria) use the base language. Choose English, Türkçe,
  Deutsch, Français, Italiano, Nederlands, Русский or العربية here or during desktop setup.
  Your choice takes effect immediately and is saved on this device. Select **Automatic
  (device language)** again to follow changes to your device or browser preferences.
  German uses informal `du`, and Turkish uses the equivalent singular form. Arabic switches
  the interface to right-to-left.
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
