# Releases

A pushed tag `vX.Y.Z` publishes a release: the desktop app for six targets, signed and complete,
then the documentation. `.github/workflows/release.yml` does it. Either everything is published in
one step or nothing is.

Only SoluxHub installs and updates the desktop app; the app has no update logic of its own:

1. GitHub stores the files of a release. Nobody else does.
2. DevSolux Studio reads the list of releases, tells SoluxHub which version exists and redirects a
   download to the file on GitHub.
3. SoluxHub downloads the package, checks its Sigstore bundle, asks the person and installs or
   updates the app. The bundle is the proof. Studio only delivers, so a wrong link there can never
   install a foreign app.

People can also download the files by hand. SoluxHub is not available to everyone yet, so texts for
them name the download first and do not say that they can get SoluxHub.

GitHub checks only what is new in a release. Everything else is checked here, once, before the
tag exists.

## Make a release

On `main`, in this order:

1. **Set the version** in every file that repeats it, and refresh the lockfiles:

    ```bash
    make set-version VERSION=1.2.3
    ```

2. **Update the changelog.** Rename `## [Unreleased]` in `CHANGELOG.md` to
   `## [1.2.3] - <date>` and add a new, empty `## [Unreleased]` above it. The section becomes the
   text of the release. The desktop build (`frontend/src-tauri/build.rs`) also puts this one section
   into the app, where About shows it.
3. **Commit.** The message must not contain `[skip ci]`, `skip-checks: true` or a similar mark:
   GitHub would ignore the tag as well.

    ```bash
    git commit -am 'chore: release 1.2.3'
    ```

4. **Check this commit.** `make release-check` runs `make ci`, `make security` and `make audit`,
   then the version, the changelog and the tests of the release scripts. If it fails, fix the
   cause, commit and start this step again.

    ```bash
    make release-check
    ```

5. **Create the tag.** `make release-tag` refuses when files are uncommitted, or when the last
   `make release-check` did not pass for exactly this commit.

    ```bash
    make release-tag
    ```

6. **Push the branch, then only this tag.** Never use `git push --tags`: with more than three tags
   at once GitHub starts nothing.

    ```bash
    git push origin main
    ```

    ```bash
    git push origin refs/tags/v1.2.3
    ```

7. **Check the result.** The release is marked **Latest**, SoluxHub offers it, and the
   [manual tests](#manual-tests) pass.

If a run fails because GitHub, Apple, Azure or Sigstore did not answer, start only the failed jobs
again:

```bash
gh run rerun <run-id> --failed --repo devsolux/alp
```

If the code has to change, use the next higher version. A tag is never moved or used again, and a
published release never changes.

### The first release, 1.0.0

ALP starts again at 1.0.0: the releases and tags from before are deleted from GitHub. These points
apply only to this release:

- **The changelog section exists already.** In step 2, only add the date of the release to
  `## [1.0.0]`. `make set-version` is not needed.
- **`v1.0.0` may be set again, once and only before it is published.** If the run fails before the
  release is published and the code has to change, delete the tag and create it again, after the
  owner agrees. As soon as release 1.0.0 is published, every rule on this page applies without
  exception.
- **Nobody with an older copy is offered this release.** SoluxHub never replaces an app on a Mac with
  the same or a lower version, and on Linux and Windows it does not know the old copy. People remove
  the old app once and install 1.0.0. The changelog section tells them how.
- **Their data stays.** The server keeps it in `~/.alp`, the window in the folder
  `com.devsolux.alp` that the system gives the app, and API keys are in the system keychain. The
  Trash, the package managers and the old uninstallers leave all of it. Only the uninstaller on
  Windows can delete `com.devsolux.alp`, with a checkbox that is off by default.
- **Files from before keep a valid signature.** Sigstore's public log cannot be deleted, and some of
  those files were signed in a run for a tag `v1.0.0`. The workflow was `desktop.yml`, so the check
  in the release notes, which names `release.yml`, refuses them.
- **An installed command line tool has the old tag.** `alp self-update` replaces it. The version from
  before could not, so its first update needs the command in the changelog section.

### Try it without a release

A manual start is a dry run. It builds, signs and checks everything, builds the documentation and
keeps the files as workflow artifacts for five days. It never touches a release or the website,
also when it selects a tag. A dry run on `main` also fills the build cache, which a release reads
but never writes.

```bash
gh workflow run release.yml --repo devsolux/alp --ref main
```

`make act` tries a Linux job of a changed workflow on this machine with
[act](https://nektosact.com). It gets no secrets and never signs, publishes or deploys.

### Withdraw a version

SoluxHub never goes back to an older version. To withdraw one:

1. Mark its GitHub release as a pre-release. SoluxHub then stops offering it.
2. Publish a higher version with the fix.

### Deploy the documentation again

The website describes the released version. To deploy the site of a version that is already
released, for example to go back to it, start `docs.yml` by hand. The summary of each deployment
names the version that was live before.

```bash
gh workflow run docs.yml --repo devsolux/alp --ref main -f version=1.2.3
```

## The run on GitHub

| Job | What it does |
|---|---|
| `prepare` | Stops a tag that is not `vX.Y.Z`, does not match every version in the repository, is not on `main`, is not higher than every stable release, or has no changelog section. Chooses the signatures and writes them into the summary. In a dry run only versions that disagree stop it |
| `build` | Builds, signs and checks each target on its own runner |
| `start (…)` | Starts the finished AppImages in Debian, Fedora and AlmaLinux containers and proves the Arm installer on Windows for Arm |
| `collect` | Checks with `scripts/release/files.py` that exactly the files of a release are there, writes `SHA256SUMS` and the release notes |
| `sign` | Signs every file with Sigstore and creates a GitHub attestation. It runs no code from the repository |
| `publish` | Uploads a draft, compares names, sizes and SHA-256 values, then publishes it as the latest release. Only for a pushed tag |
| `docs` | Deploys the documentation of the release. In a dry run it only builds it |

These checks need another system than an Apple Silicon Mac, so they run only there, and each one
stops the release:

- Windows x64: the tests in `windows_tests` of the desktop crate, and the finished installer:
  silent installation, start, update, removal (`scripts/release/test-installer.ps1`).
- Windows arm64: the same proof of the installer, on `windows-11-arm`.
- Mac with Intel processor: the signature, the archive and one start of the app.
- Linux x86_64: one start of the AppImage in each container.

## Signatures

Every file and `SHA256SUMS` get a keyless Sigstore bundle, `<file>.sigstore.json`. SoluxHub accepts
a package only with a bundle that this workflow made in a run for exactly this tag. Sigstore needs
no secret, and without it nothing is published.

**Sigstore's public log shows the names of the repository, the workflow and the tag of every
signature.** That would also be true if the repository were private.

The repository secrets decide how the systems' own signatures look:

| Secrets that are set | Mac app |
|---|---|
| Certificate and Apple ID, or certificate and API key | Developer ID, notarized, ticket stapled |
| Certificate alone | Developer ID, not notarized, with a warning |
| No certificate | Ad-hoc signature without a name, with a warning. An Apple login alone changes nothing |

| Values that are set | Windows programs, uninstaller and installer |
|---|---|
| All six Azure values | Authenticode with a timestamp, through Azure Artifact Signing |
| Any other number | No Authenticode signature. A notice names the missing values |

**The Mac app may use the microphone, and nothing else that needs an entitlement.** Dictation
records in the web view, and macOS asks the user before the first recording. That takes two things:

- `NSMicrophoneUsageDescription` in `frontend/src-tauri/Info.plist`, the text of the question.
  Without it WebKit removes `navigator.mediaDevices` from the page.
- `com.apple.security.device.audio-input` in `frontend/src-tauri/Entitlements.plist`. Under the
  hardened runtime macOS refuses the microphone without it and does not ask the user.

`macos.sh` gives the entitlement to the main program only, never to `ollama`, and `macos.sh check`
stops when the finished app differs. An ad-hoc release has no hardened runtime and gets no
entitlement.

A part of a set of Apple secrets stops the run before anything is built. So does a login or a
certificate that does not work: there is no silent step down to a weaker signature. A release also
stops when its Mac app would be signed more weakly than the one of the newest release, because
SoluxHub would refuse it as an update.

All of these are stored in the repository, not in an environment:

| Name | Kind | Content |
|---|---|---|
| `APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD` | secret | The Developer ID Application certificate as `.p12` in base64, and its password. The team must be `BJN7MCFNM8` |
| `APPLE_ID`, `APPLE_PASSWORD`, `APPLE_TEAM_ID` | secret | The Apple ID, an app-specific password for it, and the team |
| `APPLE_API_KEY`, `APPLE_API_ISSUER`, `APPLE_API_PRIVATE_KEY` | secret | Optional instead of the Apple ID: key ID, issuer, and the content of the `.p8` file |
| `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` | secret | The service principal that may sign |
| `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_SIGNING_PROFILE` | variable | The Artifact Signing account and its certificate profile |
| `COSIGN_PRIVATE_KEY`, `COSIGN_PASSWORD` | secret | Only for a fork that gets no identity from GitHub. SoluxHub does not accept these signatures |

## Project profile

| | |
|---|---|
| App name in file names | `ALP` |
| Repository, default branch | `devsolux/alp`, `main` |
| Source of the version | `frontend/src-tauri/tauri.conf.json` |
| Files that repeat it | `frontend/package.json`, `frontend/src-tauri/Cargo.toml`, `rust/Cargo.toml`, `rust/crates/alp-python/pyproject.toml`, `pyproject.toml` (`fallback_version`), `server.json`, `mkdocs.yml`, and the lockfiles `frontend/package-lock.json`, `frontend/src-tauri/Cargo.lock`, `rust/Cargo.lock` and `uv.lock`. `make versions` compares them |
| Apps in the repository | One, the desktop app. The Python package is installed from a clone of the repository and is in no registry |
| App ID | `com.devsolux.alp` on every system |
| Mac app | `ALP.app`, macOS 10.15 or newer, not a menu bar app. It has a menu bar icon, but also a Dock icon and a window. The bundled Ollama needs macOS 14 |
| Windows | NSIS through Tauri, installed to `%LOCALAPPDATA%\ALP`, main program `alp-desktop.exe` |
| Programs inside the app | `alp-desktop` (in the AppImage `com.devsolux.alp`, because GTK reports the program's name as the application ID of the window) and `ollama`; on Windows for Arm also Ollama's `llama-server` |
| Programs that can keep running | None. While the app runs it can start `ollama` and, from an ALP checkout, `uv run alp serve`. Quitting ends both with everything they started. A server that already ran before is not ended |
| Targets | All six: `linux-x86_64`, `linux-aarch64`, `macos-aarch64`, `macos-x86_64`, `windows-x64`, `windows-arm64` |
| Additional files | None |
| Registries and servers | GitHub Pages: the documentation with `install.sh` and `install.ps1`. The container images are built by the people who use them and are not published |
| Signing secrets | In the repository, see [Signatures](#signatures) |
| Checks and tools | See [Local checks](workflow.md#local-checks) and [Tools](workflow.md#tools) |

A release has these files, and each one has a `.sigstore.json` bundle:

| File | For |
|---|---|
| `ALP-<version>-macos-aarch64.app.tar.gz`, `ALP-<version>-macos-x86_64.app.tar.gz` | SoluxHub |
| `ALP-<version>-macos-aarch64.dmg`, `ALP-<version>-macos-x86_64.dmg` | Download |
| `ALP-<version>-linux-x86_64.AppImage`, `ALP-<version>-linux-aarch64.AppImage` | SoluxHub and download |
| `ALP-<version>-windows-x64.exe`, `ALP-<version>-windows-arm64.exe` | SoluxHub and download |
| `SHA256SUMS` | The checksums of all of them |

Decisions that must not change, because SoluxHub finds and checks the app by them:

- the app ID, the app name, the name `ALP.app` and the installation folder on Windows
- the name and the account of the repository, and the path `.github/workflows/release.yml`,
  because every signature names them
- the major version 3 of cosign. Use version 4 only after SoluxHub has accepted a package signed
  with it
- the tag form `vX.Y.Z`

The AppImage is built on Ubuntu 24.04 and contains every library except glibc and the graphics
driver, so it needs **glibc 2.39 or newer**: Ubuntu 24.04, Debian 13, Fedora 40, RHEL 10 and
everything after them.

## Manual tests

Run these on real machines after a release, not only in containers. Start from a fresh user account
or VM snapshot.

| Platform | Command |
|---|---|
| macOS with Intel processor, macOS with Apple Silicon, Ubuntu, Fedora, WSL2 | `curl -fsSL https://devsolux.github.io/alp/install.sh \| bash` |

1. **The installation ends** within 5 minutes on typical broadband.
2. **`alp`** without arguments opens a chat within 2 seconds.
3. **The first message gets an answer** from the starter model through Ollama.
4. **The status line shows background work** while it is still going, and a notice appears between
   two messages when it is done.
5. **`alp doctor`** ends with 0 once the background work is done, and lists it.
6. **A second run of the installer** ends within 30 seconds and says `[ok] step already done` for
   every step.
7. **`alp-uninstall`** removes `~/.alp/` and `~/.local/bin/alp*`.

On one platform, check the cloud path as well. This is the command with which the installer writes
the config. `config.toml` must then have `[engine] default = "cloud"` and a Claude model under
`[intelligence]`:

```bash
ANTHROPIC_API_KEY=test-fake-key alp _bootstrap --write-config --prefer-cloud-when-available
```

Break one thing in each release, a different one each time: disconnect the network during the
installation, delete `~/.alp/config.toml`, delete `~/.alp/.venv`, or run the installer as root. The
error must be clear, and running the installer again must repair the installation.

Check the privacy defaults on one fresh installation:

- The installer asks no question about sharing and makes no request beyond its downloads.
- `~/.alp/config.toml` has no `[telemetry] enabled = true`, and `~/.alp/telemetry.db` does not
  appear after a chat.
- `alp scan --data-boundaries` shows no `telemetry-enabled` finding.
