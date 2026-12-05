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
- **System panel** (right). It shows session tokens, energy and cost compared with cloud
  providers. Toggle it with ⌘I.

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
- **Cloud** stores API keys for cloud providers. A cloud model sends your messages to that
  provider.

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
