# Local Workflow & Releases

ALP is developed local-first. GitHub Actions only builds, signs and publishes releases; every other
check runs on your machine. Two entry points cover the work:

- **`./dev.sh`** for day-to-day work: set up, run, test one thing, preview the docs.
- **`make`** for the full checks, for git and GitHub, and for releases.

`./dev.sh help` and `make help` list everything. Both put rustup's `cargo` first on `PATH`, so the
`rust-toolchain.toml` pin (Rust 1.101.0) applies even when Homebrew's `cargo` is installed.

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
| `check` | `make lint` (Ruff, rustfmt, ShellCheck, versions) and the staged-secret scan |
| `format` | `make format`: formats the Python and Rust sources |
| `test [args]` | No arguments: `make test`. With arguments: `uv run pytest` with them |
| `test-rust [args]` | No arguments: the whole Cargo workspace. With arguments: `cargo test` with them |
| `test-web [args]` | Vitest, arguments passed through |
| `docs` | `mkdocs serve` on port 8001 |
| `clean` | Removes caches, reports and build output; keeps `.venv`, `node_modules` and `target/` |
| `clean-all` | Also removes the virtualenvs, every `node_modules`, every `target/`, `frontend/dist` and the bundled web UI |

`./dev.sh doctor` lists what is required, what a commit needs, what a release needs and what only
some commands need, and looks at the checkout: venv, `alp_rust`, web UI packages, versions, branch,
`origin`, hooks, and no tracked `.env` file. It exits non-zero when something required is missing.

---

## When checks run

| When | What runs |
|---|---|
| While you work | Formatter, linter and tests of the part you changed |
| Commit | The pre-commit hook, a few seconds |
| Push | Nothing |
| Release | `make release-check`, the full set, once, before the tag is created |

`make hooks` (part of `make setup`) installs the pre-commit hook from `.pre-commit-config.yaml`. It
formats and lints the changed Python, Rust and shell files and looks for secrets in the staged
changes. When a workflow changed, it also runs the trigger policy, actionlint and zizmor. It uses no
network and runs no tests. Never skip it with `--no-verify`: a secret that was pushed must be
treated as stolen.

There is no pre-push hook. If an older checkout still has one, `./dev.sh doctor` says how to remove
it.

Read the code of a pull request from someone else first. Then run it only in a container without
secrets, home folder or network, because it would otherwise run directly on your machine.

## Local checks

The full checks take a while and belong to a release. While you work, use the narrow commands:

| Command | What it runs |
|---|---|
| `uv run pytest tests/core/test_config.py -q` | One Python test file (with `LANGUAGE=en`) |
| `make lint` | Ruff, rustfmt, ShellCheck, and `make versions` |
| `make test` / `make test-py314` | The Python suite on 3.13 with a 60% coverage gate / on 3.14. Both leave out the `live`, `cloud` and `hub` markers |
| `make rust` | Clippy with `-D warnings` and the tests, for the workspace and `examples/cross_device_travel` |
| `make desktop-check` | Clippy with `-D warnings` and the tests of the Tauri crate |
| `make frontend` | `npm ci`, Vitest, `tsc --noEmit` and the production build |
| `make docs` | The MkDocs build in strict mode: a warning, a broken link or anchor, or a page missing from the nav fails it |
| `make docs-wiki` | Export `docs/`, the README and the changelog for GitHub Wiki. See [publishing the wiki](contributing.md#github-wiki) |
| `make bash-test` | The installer's bats tests, in an Ubuntu container (`BATS_MODE=local` uses your bats) |
| `make desktop-linux` | The Tauri crate on Linux, in a container |
| `make installer-matrix` | `install.sh` from start to end in Ubuntu 22.04, Ubuntu 24.04 and Fedora 40 containers |
| `make images` | Builds the four container images and starts each one once |

The full set, only for a release or when you want exactly this:

| Command | What it runs |
|---|---|
| `make ci` | All of the above except the wiki export. The container checks run at the same time as the others and write to `.ci-reports/ci-containers.log` |
| `make security` | gitleaks over the history, Trivy on the sources and the CPU image, the trigger policy, actionlint, zizmor, Bandit, and Semgrep, uncommitted work included |
| `make audit` | Advisories for `uv.lock`, both `Cargo.lock` files and `package-lock.json`, and for the pinned actions. Also fails when GitHub does not offer the Python of `release.yml` for every runner. Outdated versions are reported and do not fail it |
| `make release-check` | All three, then version, changelog and the tests of the release scripts. See [Releases](release.md) |

A finding makes a command fail, and so does a missing tool. An accepted finding needs a reason and
a date in `.github/security/advisory-exceptions.json` ([policy](https://github.com/devsolux/alp/blob/main/.github/security/README.md)).
A real secret is never accepted: revoke it.

`make launchd-install` schedules `make audit clone-stats` every Monday through launchd on your own
machine, with logs in `~/Library/Logs/alp-ci/`. Nothing is scheduled unless you run it.

## Tools

| Tool | Needed for | Install on macOS |
|---|---|---|
| uv | Everything in Python | `brew install uv` |
| rustup with Rust 1.101.0 | `make lint`, `make rust`, `make desktop-check` | `brew install rustup`, then `rustup toolchain install` in the checkout |
| Node.js 24 or newer with npm 11.21.3 | `make frontend` | `brew install node` |
| gitleaks | The commit hook, `make security` | `brew install gitleaks` |
| ShellCheck | `make lint`, `make workflows` | `brew install shellcheck` |
| actionlint, zizmor | The commit hook when a workflow changed, `make security` | `brew install actionlint zizmor` |
| Trivy | `make security` | `brew install trivy` |
| Docker, running | The container checks of `make ci`, Semgrep and the image scan of `make security` | [Docker Desktop](https://docs.docker.com/desktop/) |
| cargo-deny 0.22.3 | `make audit` | `cargo install cargo-deny --version 0.22.3 --locked` |
| gh | The `github-*` targets | `brew install gh` |
| act | `make act` | `brew install act` |

pre-commit, Ruff, Bandit and pytest come with the Python environment. The containers run natively on
arm64. Only the ROCm image is built for `linux/amd64`, because ROCm exists for nothing else, so it
is emulated and slow.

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
3. `hooks`: installs the pre-commit hook.
4. `github-initial-commit`: `git add -A` and `chore: initial commit`, only when there is no
   history. The pre-commit hook runs, and env files or keys stop the commit.
5. `github-repo-create`: `gh repo create devsolux/alp --public --source=. --remote=origin
   --push`. When `devsolux/alp` already exists on GitHub, it stops and says so instead; it never
   pushes into a repository it did not create.
6. `github-verify`: lists remotes and branches and fails if a branch besides `main` exists.

The repository is **public**. GitHub Pages (the documentation and `install.sh`) and the release
downloads only work in a public repository. `GITHUB_VISIBILITY=private` creates a private one instead.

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
2. stages everything, refuses (and unstages) if an env file, `*.pem`, `*.p12`, `*.p8`, `*.key`,
   `*.keystore` or `*.jks` was staged, and commits. The pre-commit hook runs;
3. pushes `main`. A rejected push is integrated with a fast-forward or a normal merge and pushed
   again. It is never forced.

It starts none of the full checks.

`make github-pull` brings `origin/main` in with a fast-forward, or a normal merge when both
sides have new commits. It refuses on a dirty worktree and never rebases or resets.

| Variable | Default | Meaning |
|---|---|---|
| `GITHUB_ORG` / `GITHUB_REPO` | `devsolux` / `alp` | The GitHub repository |
| `GITHUB_VISIBILITY` | `public` | `public`, `private` or `internal` for `github-repo-create` |
| `GIT_REMOTE_SSH` | `git@github.com:devsolux/alp.git` | The remote for `github-remote-ssh` |
| `GITHUB_COMMIT_MSG` | empty | The commit message for `github-push` |

Contributors without write access fork the repository, branch in their fork and open a pull
request; the `github-*` targets are for the `devsolux/alp` checkout.

---

## Versions and releases

The version has one source, `frontend/src-tauri/tauri.conf.json`. Every other file that repeats it
must agree, and `make versions` (part of `make lint`) names the ones that do not.
`make set-version VERSION=1.2.3` writes a new version into all of them. The Python version comes
from git tags through hatch-vcs:

| Where you are | `alp --version` |
|---|---|
| The commit tagged `v1.0.0` | `1.0.0` |
| A later commit, or a repository without a release tag yet | `1.0.1.devN+g<commit>` |
| A copy without git history (Docker build stages) | The fallback in `pyproject.toml` |

ALP is not published to PyPI: the `alp` name there belongs to another project. The installer clones
the repository.

[Releases](release.md) describes how a release is made, signed, withdrawn and tried without
publishing it.

---

## Troubleshooting

| Message | What to do |
|---|---|
| `main is the only branch; refusing on '<branch>'` | Bring the work to `main` with a fast-forward or a merge |
| `.git/index.lock exists` | Another git command is running, or one was interrupted. Remove the file only if none is running |
| `there are changes to commit` | Pass `GITHUB_COMMIT_MSG='<type>: <what changed>'` |
| `refusing to commit files that hold secrets` | Remove the file or add it to `.gitignore`; it was unstaged |
| `missing tools: …` | Install them, see [Tools](#tools). A check is never skipped |
| `make release-check has not passed for this commit` | Run it on this commit; `make release-tag` accepts no other |
| `git hooks are not installed` (doctor) | `make hooks` |
| `devsolux/alp already exists on GitHub` | See [An existing repository](#an-existing-repository) |
| `holds history this checkout lacks` (`github-public`) | Remove the listed branches and tags on GitHub, or move them to another repository |
