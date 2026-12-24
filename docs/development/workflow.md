# Local Workflow & Releases

ALP is developed local-first. Every check that a push or a pull request would start on a hosted
CI service runs on your machine, and GitHub Actions only builds and publishes releases. Two
entry points cover the work:

- **`./dev.sh`** for day-to-day work: set up, run, test one thing, preview the docs.
- **`make`** for the gates (`make ci`, `make security`, `make audit`) and for git, GitHub and
  releases.

`./dev.sh help` and `make help` list everything. Both put rustup's `cargo` first on `PATH`, so the
`rust-toolchain.toml` pin (Rust 1.100.1) applies even when Homebrew's `cargo` is installed.

---

## `./dev.sh`

`./dev.sh` is a thin wrapper around uv, npm, cargo and make. It works with the Bash 3.2 that
macOS ships, refuses to run in CI, never installs a system tool, never uses `sudo`, never reads
a secret, never touches `~/.alp`, and never commits or pushes.

| Command | What it does |
|---|---|
| `doctor` | Checks the tools, their versions and the checkout. Changes nothing. |
| `setup` | `make setup` (Python 3.13 venv and git hooks), `make build` (`alp_rust`), `npm ci` for the web UI |
| `dev` | `alp gui`: the API server and the web UI with hot reload, opened in the browser |
| `server` | `alp serve`: the API server alone, port 8000 unless `--port` |
| `web` | The web UI alone on port 5173; it proxies `/v1`, `/health` and `/api` to port 8000 |
| `desktop` | The desktop app in development mode (`tauri dev`) |
| `build` | Rebuild `alp_rust` into the venv after a Rust change |
| `build-web` | Build the web UI into `src/alp/server/static`, which `alp serve` ships |
| `check` | What a commit needs: `make lint` (Ruff, workflow policy, versions) and the staged-secret scan |
| `format` | `ruff format` |
| `test [args]` | No arguments: `make test`. With arguments: `uv run pytest` with them |
| `test-rust [args]` | No arguments: the whole Cargo workspace. With arguments: `cargo test` with them |
| `test-web [args]` | Vitest, arguments passed through |
| `docs` | `mkdocs serve` on port 8001 |
| `all` | `make check`: `make ci`, then `make security` |
| `clean` | Removes caches, reports and build output; keeps `.venv`, `node_modules` and `target/` |
| `clean-all` | Also removes the virtualenvs, every `node_modules`, every `target/`, `frontend/dist` and the bundled web UI |

`./dev.sh doctor` sorts what it finds into **required** (uv with Python 3.13, rustup with Rust
1.100.1, rustfmt and clippy, Node.js 24+, npm), **for a commit and a push** (pre-commit, gitleaks,
actionlint, zizmor, trivy, and Docker or `BATS_MODE=local` with bats), **for some commands**
(cargo-deny, gh, act) and the **checkout** (venv, `alp_rust`, web UI packages, versions, branch,
`origin`, hooks, and no tracked `.env` file). It exits non-zero when something required is
missing.

---

## Local CI

| Command | What it runs |
|---|---|
| `make lint` | Ruff lint and format check, the release-only workflow policy (actionlint, zizmor), `make versions` |
| `make test` | The Python suite on 3.13, without the `live`, `cloud` and `hub` markers, with a 60% coverage gate |
| `make rust` | Clippy with `-D warnings` and the tests, for the workspace and `examples/cross_device_travel` |
| `make frontend` | `npm ci`, Vitest, `tsc --noEmit` and the production build |
| `make bash-test` | The installer's bats tests, in an Ubuntu container (`BATS_MODE=local` uses your bats) |
| `make docs` | The MkDocs build in strict mode: a warning, a broken link or anchor, or a page missing from the nav fails it. The Pages deploy builds the same way |
| `make docs-wiki` | Export `docs/`, the README and the changelog for GitHub Wiki. See [publishing the wiki](contributing.md#github-wiki). |
| `make ci` | All of the above |
| `make security` | gitleaks over the history, trivy, Bandit, and Semgrep on everything new since `origin/main`, committed or not |
| `make audit` | Advisories for `uv.lock`, both `Cargo.lock` files and `package-lock.json` |
| `make check` | `make ci`, then `make security` |
| `make ci-full` | `make ci` plus the desktop crate, Python 3.14, the Docker image and the installer matrix |
| `make desktop-check` | The Tauri crate: type-check and `cargo test` |

`make ci` takes several minutes; run it in the background while you work. `make
launchd-install` schedules `make audit security clone-stats` every Monday through launchd,
with logs in `~/Library/Logs/alp-ci/`.

### Git hooks

`make hooks` (part of `make setup`) installs both hook types from `.pre-commit-config.yaml`:

- **pre-commit:** Ruff (lint with autofix, format), gitleaks on the staged changes, and the
  workflow policy when `.github/` changes.
- **pre-push:** `make ci` and trivy.

`make ci` records the tree it checked in the git directory (`scripts/ci/tree-mark.sh`). When
the pushed commit has exactly that tree, the pre-push hook says so and skips its own `make ci`.
That is the normal case after `make github-push`, which runs the checks right before it
commits. Any other push runs `make ci` in full. The hooks are never skipped by the make targets;
to skip one by hand, `SKIP=make-ci git push`.

---

## Git and GitHub

The repository is [`devsolux/alp`](https://github.com/devsolux/alp). **`main` is the only
branch**, here and on GitHub. The targets never force-push, never rewrite history, never skip a
hook, and refuse to run on any branch but `main`. They need git and, for the `github-*` targets,
the [GitHub CLI](https://cli.github.com) signed in once with `make github-auth`.

### A new repository

```bash
make github-auth        # once per machine
make github-bootstrap
```

`make github-bootstrap` runs these steps in order and stops at the first failure:

1. `git-init`: `git init -b main`, unless the repository exists.
2. `git-main`: makes sure the branch is `main` (renames only a repository without commits).
3. `hooks`: installs the pre-commit and pre-push hooks.
4. `github-initial-commit`: `git add -A` and `chore: initial commit`, only when there is no
   history. The pre-commit hook runs, and env files or keys stop the commit.
5. `github-repo-create`: `gh repo create devsolux/alp --public --source=. --remote=origin
   --push`. The pre-push hook runs `make ci` before the first push. When `devsolux/alp` already
   exists on GitHub, it stops and says so instead; it never pushes into a repository it did not
   create.
6. `github-verify`: lists remotes and branches and fails if a branch besides `main` exists.

The repository is **public**. GitHub Pages (the documentation and `install.sh`), the release
downloads the installers use and the desktop app's update channel only work in a public
repository. `GITHUB_VISIBILITY=private` creates a private one instead.

### An existing repository

When `devsolux/alp` already exists on GitHub:

- **It holds this project.** Add it with `make github-remote-ssh`, then `make github-push`.
  If it is private, `make github-public` makes it public.
- **It holds something else**, such as an older project. Rename or archive it on GitHub first
  (`gh repo rename`, or the repository settings), then run `make github-bootstrap`.

`make github-public` refuses while GitHub holds anything that is not this checkout's history:
a branch other than `main`, a tag this checkout lacks (and so its release), or a `main` this
checkout does not contain. It lists what it found. Making a repository public cannot be undone
in practice: forks and clones keep what was published.

### Everyday flow

```bash
make github-push GITHUB_COMMIT_MSG='feat(cli): add alp tunnel status'
make github-pull
make github-verify
```

`make github-push`:

1. refuses without a subject when there is something to commit, and checks it: Conventional
   Commits (`feat`, `fix`, `docs`, `style`, `refactor`, `perf`, `test`, `build`, `ci`, `chore`,
   `revert`, an optional scope, an optional `!`), at most 72 characters;
2. runs `make check` (`make ci`, then `make security`) and stops if it fails, before anything is
   committed;
3. stages everything, refuses (and unstages) if an env file, `*.pem`, `*.p12`, `*.p8`, `*.key`,
   `*.keystore` or `*.jks` was staged, and commits with `Checks passed: make ci, make security`
   in the body;
4. pushes `main`. A rejected push is integrated with a fast-forward or a normal merge, checked
   again and pushed again. It is never forced.

`make github-pull` brings `origin/main` in with a fast-forward, or a normal merge when both
sides have new commits. It refuses on a dirty worktree and never rebases or resets.

| Variable | Default | Meaning |
|---|---|---|
| `GITHUB_ORG` / `GITHUB_REPO` | `devsolux` / `alp` | The GitHub repository |
| `GITHUB_VISIBILITY` | `public` | `public`, `private` or `internal` for `github-repo-create` |
| `GIT_REMOTE_SSH` | `git@github.com:devsolux/alp.git` | The remote for `github-remote-ssh` |
| `GITHUB_COMMIT_MSG` | empty | The commit message for `github-push` |
| `CHECKS` | `make ci && make security` | What `check` and `github-push` run |

Contributors without write access fork the repository, branch in their fork and open a pull
request; the `github-*` targets are for the `devsolux/alp` checkout.

---

## Versions and releases

The release line is **1.0.0**. The Python version comes from git tags through hatch-vcs;
these manifests carry it by hand and must agree:

- `fallback_version` in `pyproject.toml`
- `[workspace.package] version` in `rust/Cargo.toml`
- `version` in `frontend/src-tauri/Cargo.toml`
- `version` in `frontend/package.json`
- `version` in `frontend/src-tauri/tauri.conf.json`
- `extra.version.default` in `mkdocs.yml`, the `v<version>` badge on the docs site

`make versions` (part of `make lint`, so of `make ci`) fails when they drift apart.

| Where you are | `alp --version` |
|---|---|
| The commit tagged `v1.0.0` | `1.0.0` |
| A later commit, or a repository without a release tag yet | `1.0.1.devN+g<commit>` |
| A copy without git history (Docker build stages) | `1.0.0`, the fallback |

### Release workflows

| Tag | Workflows | Result |
|---|---|---|
| `v1.0.0` | `docs.yml`, `desktop.yml` | The docs and `install.sh` on GitHub Pages, and the stable desktop app as the GitHub release `v1.0.0` |
| `v1.0.1.devN` | the same | A dev build: the docs site, and the desktop app in the `desktop-edge` pre-release (`make dev-tag`, `PUSH=1` to push) |

The docs site deploys only from these tags, so it describes the release. To publish a docs fix
before the next release, run the workflow on the pushed `main` (the `github-pages` environment
accepts `main` and `v*` tags):

```bash
gh workflow run docs.yml --repo devsolux/alp --ref main
```

ALP is not published to PyPI: the `alp` name there belongs to another project. The installer
clones the repository, so a `v*` tag is the release.

The desktop app looks for no updates itself. SoluxHub installs and updates the Mac app from the
release of a plain `vX.Y.Z` tag, out of `ALP-<version>-macos-universal.app.tar.gz`. It accepts the
package only with a Sigstore bundle from that very tag. On Windows and Linux people download the
next version.

Edge builds are for testers and cannot pass for a release: they sit in a pre-release, carry a
version such as `1.0.1-45`, get none of the version-less download names, and their Sigstore
bundles name the dev tag or branch. Running `desktop.yml` by hand always makes an edge build, so
it refuses a `vX.Y.Z` tag. To repeat a failed release, rerun the run its tag started:
`gh run rerun <id> --failed`.

### Cutting a release

1. Push the release commit: `make github-push GITHUB_COMMIT_MSG='chore: release 1.0.0'`.
2. Check the release secrets: `make github-secrets-check` starts `release-secrets.yml`. See
   [Checking the secrets](#checking-the-secrets).
3. Work through the [release checklist](release-checklist.md).
4. `make github-release` tags the pushed `main` as `v1.0.0` and pushes the tag. `desktop.yml`
   checks that the tag matches every manifest, builds and verifies each platform, signs every
   file and only then publishes the release. A published release is never changed.

The target refuses unless the worktree is clean and `main` equals `origin/main`, and it neither
moves nor replaces an existing tag. The next release raises the version in every manifest first;
`make versions` confirms they agree.

### Desktop signing

The repository secrets decide how `desktop.yml` signs the Mac app. It takes the first line that
applies, and the run's summary names it:

| Secrets that are set | The Mac app |
|---|---|
| Apple ID and certificate | Signed with the Developer ID, notarized by Apple and stapled |
| Certificate alone | Signed with the Developer ID, not notarized |
| No certificate | Signed without a name (ad hoc). An Apple ID alone signs nothing, so the run warns that it goes unused |

Whatever the case, the `sign` job signs every published file and `SHA256SUMS` with
[Sigstore cosign](https://docs.sigstore.dev), using the workflow's GitHub OIDC identity, and puts a
`<file>.sigstore.json` bundle next to each one.

| Secret | Used for |
|---|---|
| `APPLE_ID`, `APPLE_PASSWORD`, `APPLE_TEAM_ID` | Notarization: the Apple ID, an app-specific password for it, and the team. All three or none |
| `APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD` | Base64 `.p12` of the Developer ID Application certificate, and its password. Both or none |
| `WINDOWS_CERTIFICATE` | Base64 `.pfx` of an Authenticode code-signing certificate for the `.exe` and `.msi` installers |
| `WINDOWS_CERTIFICATE_PASSWORD` | The `.pfx` password |

Half a set of Apple secrets stops the run before it builds anything, and so does a wrong Apple
login (a read-only `notarytool` call). A certificate that does not work fails the build; the app
never falls back to a signature without a name. After the build the workflow verifies what it
signed: `codesign`, the team, the hardened runtime, the timestamp, `stapler` and `spctl` on macOS,
`Get-AuthenticodeSignature` (with a timestamp) on Windows, and `cosign verify-blob` on every
bundle. [Downloads](../downloads.md#verify-a-download) shows how users check a bundle.

### Checking the secrets

Repository secrets cannot be read back. After changing one, check it:

```bash
make github-secrets-check
```

It starts `release-secrets.yml` on the pushed `main`, which builds and publishes nothing. It
fails on half a set of Apple secrets, and when `APPLE_ID`, `APPLE_PASSWORD` and `APPLE_TEAM_ID`
cannot log in to Apple's notary service (a read-only `notarytool history` call). It says so when a
whole set is missing. It cannot tell whether the certificate itself works; only a build shows that.

Follow it with `gh run watch --repo devsolux/alp`. It runs the same
`scripts/ci/apple-notary-preflight.sh` that `desktop.yml` runs before a notarized build, so its
errors name the cause the same way: a regular password instead of an app-specific one, a team
the Apple ID does not belong to, or an agreement the account holder has not accepted.

---

## Troubleshooting

| Message | What to do |
|---|---|
| `main is the only branch; refusing on '<branch>'` | Bring the work to `main` with a fast-forward or a merge |
| `.git/index.lock exists` | Another git command is running, or one was interrupted. Remove the file only if none is running |
| `there are changes to commit` | Pass `GITHUB_COMMIT_MSG='<type>: <what changed>'` |
| `refusing to commit files that hold secrets` | Remove the file or add it to `.gitignore`; it was unstaged |
| `the checks failed; nothing was committed or pushed` | Fix what `make ci` or `make security` reported and run the target again |
| `files changed while make ci ran` | Something wrote into the tree during the run, so the next push runs `make ci` again |
| `git hooks are not installed` (doctor) | `make hooks` |
| `devsolux/alp already exists on GitHub` | See [An existing repository](#an-existing-repository) |
| `holds history this checkout lacks` (`github-public`) | Remove the listed branches and tags on GitHub, or move them to another repository |
