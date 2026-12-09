# Desktop Auto-Update

The ALP desktop app updates itself to **stable releases only**: a `desktop-vX.Y.Z` release that
is newer than the installed app. It never installs an edge or dev build, never downgrades and
never reinstalls the version it runs. It checks at launch and every 30 minutes, shows a banner
when a stable release is out, and downloads nothing until you choose **Download and install**.

## How it works

```
at launch, every 30 min, or Settings → Updates → Check now
        │
        ▼
GET https://github.com/devsolux/alp/releases/download/desktop-latest/latest.json
        │
        ▼
{ "version": "X.Y.Z", "platforms": { "<os>-<arch>": { "url": ..., "signature": ... } } }
        │
        ▼
A stable version above the installed one?  ── no ──▶  nothing to do
        │ yes
        ▼
banner: "Update available"  ──  you choose Download and install
        │
        ▼
download the bundle for this platform, verify it against the minisign public key
built into the app, install, then offer a relaunch
```

## What the app enforces

The release workflow only ever points the update channel at a stable release. The app does not
rely on that alone:

| Rule | Where |
|---|---|
| Only a version without a pre-release or build part (`1.0.1`, never `1.0.1-500`) is an update | Rust: [`updater.rs`](https://github.com/devsolux/alp/blob/main/frontend/src-tauri/src/updater.rs), the updater's default version comparator |
| Only a version above the installed one: no downgrade, no reinstall | Same comparator |
| Every bundle is verified against the minisign public key before it installs | `plugins.updater.pubkey` in [`tauri.conf.json`](https://github.com/devsolux/alp/blob/main/frontend/src-tauri/tauri.conf.json) |
| One endpoint, over HTTPS: the `desktop-latest` channel | `plugins.updater.endpoints` in `tauri.conf.json` |
| The webview cannot steer a check | The webview has no `updater:` permission. It calls the `check_for_update` and `install_update` commands, which take no endpoint, proxy, target or header, and it can only install what the last check found |

The update manifest (`latest.json`) is not signed; only the bundles are. That is why the webview
gets no say in where the app looks for updates: with the updater plugin's own permissions, a
script in the webview could send the check through a proxy and announce an older signed build
under a new version number.

The banner and Settings share one update flow
([`desktop-update.ts`](https://github.com/devsolux/alp/blob/main/frontend/src/lib/desktop-update.ts)),
so a check from Settings shows the same banner.

## Release channels

| Channel | What it is | Who uses it |
|---|---|---|
| `desktop-latest` | A pre-release that holds only `latest.json`, copied from the newest stable release | **The only endpoint installed apps poll** |
| `desktop-vX.Y.Z` | A stable release: installers, signed update bundles and its own `latest.json` | Downloads, and the source of `desktop-latest` |
| `desktop-edge` | A rolling pre-release, rebuilt by every `v*` tag (`make github-release`, `make dev-tag PUSH=1`) and manual runs. The workflow creates it once, before the platform builds upload to it | Testers who install it by hand |

Edge builds carry no updater signature and no `latest.json`, and the updater signing key is not
given to their builds. No installed app can take an edge build as an update, whatever the
channel says. An app installed from an edge build (version `X.Y.Z-N`) updates to the next
stable release.

The update channel and the release downloads live on GitHub, so they only work while the
`devsolux/alp` repository is **public**.

## Publishing an update

```bash
make github-release-desktop   # tags the pushed main as desktop-v<version>
```

The [`Desktop Build & Release`](https://github.com/devsolux/alp/blob/main/.github/workflows/desktop.yml)
workflow then:

1. checks that the tag is `desktop-vX.Y.Z` with no pre-release part and that it matches
   `tauri.conf.json` (`make versions` keeps the manifests in step);
2. builds every platform into a draft release, with signed update bundles;
3. verifies that `latest.json` names the version, has a signed entry for `darwin-aarch64`,
   `darwin-x86_64`, `linux-x86_64`, `windows-x86_64` and `windows-aarch64`, and that each entry
   points at an asset of this release whose signature matches;
4. publishes the release, then points each entry of its `latest.json` at the asset's public
   download link (`releases/download/desktop-vX.Y.Z/<file>`). tauri-action wrote the manifest
   while the release was a draft, when only API asset addresses existed; the signatures cover
   the files, so they stay valid
   ([`point-updater-manifest.mjs`](https://github.com/devsolux/alp/blob/main/frontend/src-tauri/scripts/point-updater-manifest.mjs));
5. copies its `latest.json` into `desktop-latest`. It checks that the manifest names this
   stable version and points only at this release's assets. It never moves the channel to a
   version older than the one it offers, and two releases never update it at the same time.

Windows ARM64 releases use an NSIS `arm64-setup.exe` installer with its own `windows-aarch64`
entry, so an ARM64 app is never offered the x64 package.

## Stopping a bad release

Installed apps never downgrade, so an app that already took a bad release keeps it until a
newer stable release ships. The fix is the next patch release: raise the version in every
manifest, `make github-push`, `make github-release-desktop`.

To stop offering the bad release to apps that have not updated yet, point the channel back at
the previous release by hand. The workflow never moves the channel back; this is the deliberate
way to do it:

```bash
gh release download desktop-v1.0.1 --repo devsolux/alp --pattern latest.json --dir /tmp/alp-channel
gh release upload desktop-latest /tmp/alp-channel/latest.json --repo devsolux/alp --clobber
```

The next stable release moves the channel forward again.

## Signing

The installers are signed separately, natively or with a cosign bundle; see
[Desktop signing](development/workflow.md#desktop-signing). This section covers the update
signature, which nothing else can replace.

Update bundles are signed by `tauri-action` with a minisign key pair. The private key is
available to stable (`desktop-v*`) builds only, and the workflow refuses to build a stable
release without it:

| Secret | Purpose |
|---|---|
| `TAURI_SIGNING_PRIVATE_KEY` | The minisign private key |
| `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | Its passphrase |

The matching public key is built into the app as `plugins.updater.pubkey` in
`tauri.conf.json`. Before a stable release is published, the workflow checks every update
signature against that key, so a private key from another pair fails the build.

### Creating the key pair

Do this once, before the first stable release:

```bash
cd frontend
npx tauri signer generate -w ~/.tauri/alp-desktop-updater.key
```

1. Store the private key file and its password as the two secrets above.
2. Put the content of `~/.tauri/alp-desktop-updater.key.pub` in `plugins.updater.pubkey`.
3. Keep a backup of the private key and its password outside GitHub. Repository secrets cannot
   be read back, and a lost key means no installed app can take another update.
4. Push, then run `make github-secrets-check`: it signs a sample with the two secrets on GitHub
   and verifies it against the public key (see
   [Checking the secrets](development/workflow.md#checking-the-secrets)).

To check a signed file against the key in `tauri.conf.json`:

```bash
node frontend/src-tauri/scripts/verify-updater-signature.mjs frontend/src-tauri/tauri.conf.json <bundle>.sig
```

### Replacing the key

An installed app can only verify bundles signed with the key it was built with, so a new key
ships in two releases:

1. Release a build that carries the new public key but is still signed with the old private
   key. Installed apps can verify it, and it brings them the new key.
2. Only then replace the two secrets with the new private key.

Changing the public key and the secrets at once leaves every installed app unable to verify the
next update; users would have to reinstall by hand.

## Turning checks off

- **In the app:** Settings → Updates → Auto-update, or **Turn off automatic checks** on the
  banner. Settings → Updates → **Check now** still works.
- **For development:** `VITE_ALP_NO_UPDATER=1` before `npm run tauri dev` stops the background
  check. It has no effect on release builds unless set at build time.

```bash
export VITE_ALP_NO_UPDATER=1
npm run tauri dev
```

## Verifying a release

```bash
curl -fsSL https://github.com/devsolux/alp/releases/download/desktop-latest/latest.json | jq .
```

- `version` is the stable version of the newest `desktop-v*` release, with no `-` or `+` part.
- Every `platforms.<target>.url` points at `releases/download/desktop-v<version>/`.
- Each `signature` matches the `.sig` asset of that release.

Then install the previous release on one machine, start it, and confirm that it offers the new
version and relaunches into it. A 404 on the manifest means no stable release has finished yet:
check the `Desktop Build & Release` workflow run.

## The command line

`alp` itself shows a one-line notice after some commands when the repository has a newer
**stable** release tag (`v*`; `desktop-v*` tags are the app's). Pre-releases and dev builds are never offered. `ALP_NO_UPDATE_CHECK=1`, `CI=true` or
`[updates] auto_update = false` in `config.toml` turn the check off.
