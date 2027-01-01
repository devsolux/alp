# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2027-01-01

ALP runs AI agents on your own computer: as an app for macOS, Windows and Linux, in the browser,
in the terminal and from Python.

- **Private by default.** Models run on your computer, with Ollama or a server you already use.
  A cloud model answers only when you set one up with your own key. ALP has no usage analytics.
- **Chat** with answers that appear as they are written, dictation and reading aloud. The model
  that will answer is always in view, and you can change it at any time. Text you have not sent
  stays when you open another page. Whisper and Kokoro listen and speak on your computer; a speech
  provider gets text only when you choose it.
- **Agents and teams** research, watch things on a schedule and split bigger work between them.
  Guarded tools ask for your approval before they act.
- **Your own data.** Connectors let agents read your mail, calendar, files and notes, for example
  from Google, Microsoft 365, Apple's apps on a Mac, Slack, Notion and Obsidian.
- **Skills and MCP servers** add abilities. ALP speaks MCP 2026-07-28, and other MCP clients can
  use ALP's tools too.
- **Channels** such as Telegram, Slack, WhatsApp and email reach your agents from outside. They
  answer only the senders you list.
- **Energy, time and tokens.** ALP shows what your requests use. The figures stay on your computer.
- **Six languages:** English, German, Turkish, Spanish, French and Arabic. ALP follows the language
  of your device.
- **About ALP** in the desktop app shows what is new in the version you are running, also offline.
- **A native app for each system**, for Intel and Arm processors. Every file is signed, and the
  Windows installer needs no administrator rights.

### If you installed ALP before this release

ALP starts again at 1.0.0, so an older copy does not see this release as an update. Remove the old
app once, then install this one:

- **macOS:** quit ALP and move it to the Trash.
- **Windows:** uninstall ALP in Settings > Apps, also if you used the `.msi` file. Leave the
  checkbox for deleting the application data off, because your chats are in there.
- **Linux:** remove the `.deb` or `.rpm` package with your package manager, or delete the old
  AppImage.
- **Command line:** run this once, then `alp self-update`:

    ```bash
    git -C $HOME/.alp/src fetch --tags --force
    ```

Your chats, settings, keys and models stay. ALP no longer records whole runs for the Traces page
unless you turn that on: `alp config set traces.enabled true`. Settings that never had an effect are
gone; ALP names them in its log when your config file still has one.

Parts that no command or server used are gone from the Python package: the folder `alp.sandbox`
(`SandboxedAgent`, `ContainerRunner`, `WasmRunner`) with the extra `sandbox-wasm`, and the training
cycle (`LearningOrchestrator`). To run code in a container, enable the tool
`code_interpreter_docker`. To improve skills from your traces, run `alp optimize skills`.

If you set `ALP_HOME` or `XDG_DATA_HOME`, the desktop app now uses that folder too: move
`inference.json` and `overlay-conversation.json` there from `~/.alp`, or set up the app again.

Files from before this release keep a valid signature, but the check described with this release
accepts only the new ones.
