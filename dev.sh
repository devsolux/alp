#!/usr/bin/env bash
# ALP · local development helper. For a developer's machine only: no workflow, hook or release
# step calls this file, and it refuses to run in CI. Every command is a thin wrapper around uv,
# npm, cargo or a Makefile target (AGENTS.md lists them); nothing here is a second source of
# truth. Works with the Bash 3.2 that macOS ships.
#
# It never installs a system tool, never uses sudo, never reads or prints a secret, never
# touches your data in ~/.alp, and never commits or pushes (that is `make github-push`).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$ROOT"

usage() {
  cat <<'EOF'
ALP · local development

Usage: ./dev.sh <command> [arguments for the underlying command]

  doctor         Check the tools, their versions and this checkout. Changes nothing.
  setup          Install the Python deps (3.13 venv), build alp_rust, install the web UI
                 packages from the lockfile, and install the git hooks.
  dev            API server and web UI with hot reload, opened in the browser (alp gui).
  server         The API server alone (alp serve; port 8000 unless --port).
  web            The web UI alone (vite, http://localhost:5173; proxies /v1 to :8000).
  desktop        The desktop app (tauri dev).
  build          Rebuild the alp_rust extension into the venv after a Rust change.
  build-web      Build the web UI into src/alp/server/static, which alp serve ships.
  check          Format and lint of everything (make lint), and staged secrets.
  format         Format the Python and Rust sources.
  test [args]    Python tests. No arguments: the full suite with the coverage gate
                 (make test). With arguments: pytest with them, for example
                 ./dev.sh test tests/core/test_config.py -q
  test-rust      Rust tests. No arguments: the whole workspace. With arguments: cargo test
                 with them, for example ./dev.sh test-rust -p alp-core
  test-web       Web UI tests (vitest; arguments pass through).
  docs           Live preview of the documentation (mkdocs serve, http://127.0.0.1:8001).
  clean          Remove caches, reports and build output. Keeps .venv, node_modules, target/.
  clean-all      clean, and everything installed or built: the virtualenvs, every
                 node_modules, every target/, frontend/dist and the bundled web UI.
                 ./dev.sh setup installs again.
  help           Show this text.

Git and GitHub (init, commit, push), the full checks and the release are Makefile targets:
make help. The full checks run once before a release, not for a commit or a push.
EOF
}

info() { printf '\n==> %s\n' "$*"; }
fail() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}
have() { command -v "$1" >/dev/null 2>&1; }
need() { have "$1" || fail "$1 is not installed. $2"; }

[ -z "${CI:-}" ] || fail "dev.sh is for local development; CI runs the make targets directly."

# rustup's cargo proxies first, as in the Makefile, so the rust-toolchain.toml pin applies.
# Homebrew's standalone cargo ignores the pin.
for dir in /opt/homebrew/opt/rustup/bin "$HOME/.cargo/bin"; do
  if [ -x "$dir/cargo" ]; then
    PATH="$dir:$PATH"
    export PATH
    break
  fi
done
# English tool messages: some tests assert on git's. Python 3.13 unless the caller picks one.
export LANGUAGE=en
export UV_PYTHON="${UV_PYTHON:-3.13}"

COMMAND="${1:-help}"
[ "$#" -eq 0 ] || shift

# Success when version $1 is at least version $2 (numeric fields, as many as $2 has).
at_least() {
  local IFS=.
  local have_parts want_parts i h w
  read -r -a have_parts <<<"${1#v}"
  read -r -a want_parts <<<"${2#v}"
  for i in "${!want_parts[@]}"; do
    h="${have_parts[$i]:-0}"
    w="${want_parts[$i]}"
    h="${h%%[!0-9]*}"
    w="${w%%[!0-9]*}"
    [ "${h:-0}" -gt "${w:-0}" ] && return 0
    [ "${h:-0}" -lt "${w:-0}" ] && return 1
  done
  return 0
}

# A field of frontend/package.json, read with node so that no second parser is needed.
package_field() {
  node -e 'const p = require("./frontend/package.json"); const v = process.argv[1].split(".").reduce((o, k) => (o ?? {})[k], p); process.stdout.write(String(v ?? ""));' "$1"
}

doctor() {
  local problems=0 got want installed component tracked
  ok() { printf '  ok       %s\n' "$*"; }
  bad() {
    printf '  PROBLEM  %s\n' "$*"
    problems=$((problems + 1))
  }
  note() { printf '  note     %s\n' "$*"; }

  info "Required"
  if have git; then ok "git $(git --version | awk '{ print $3 }')"; else bad "git"; fi
  if have uv; then
    ok "$(uv --version)"
    if got="$(uv python find "$UV_PYTHON" 2>/dev/null)"; then
      ok "Python $UV_PYTHON ($got)"
    else
      bad "Python $UV_PYTHON is not available to uv (uv python install $UV_PYTHON)"
    fi
  else
    bad "uv (https://docs.astral.sh/uv/)"
  fi
  want="$(sed -n 's/^channel = "\(.*\)"$/\1/p' rust-toolchain.toml)"
  if have rustup; then
    if grep -q "^$want-" <<<"$(rustup toolchain list 2>/dev/null)"; then
      ok "Rust $want (rust-toolchain.toml)"
      installed="$(rustup component list --installed --toolchain "$want" 2>/dev/null || true)"
      for component in rustfmt clippy; do
        if grep -q "^$component" <<<"$installed"; then
          ok "$component"
        else
          bad "$component for Rust $want (rustup component add $component --toolchain $want)"
        fi
      done
    else
      bad "Rust $want is not installed (rustup toolchain install $want --component rustfmt clippy)"
    fi
  elif have cargo; then
    bad "cargo without rustup ignores rust-toolchain.toml (brew install rustup, or https://rustup.rs)"
  else
    bad "rustup with Rust $want (brew install rustup, or https://rustup.rs)"
  fi
  if have node; then
    got="$(node --version)"
    want="$(package_field engines.node)"
    want="${want#>=}"
    if at_least "$got" "$want"; then ok "node $got"; else bad "node $got; frontend/package.json asks for >= $want"; fi
    if have npm; then
      got="$(npm --version)"
      want="$(package_field packageManager)"
      want="${want#npm@}"
      if [ "$got" = "$want" ]; then
        ok "npm $got"
      elif at_least "$got" "$want"; then
        note "npm $got; frontend/package.json pins $want (npm install --global npm@$want)"
      else
        bad "npm $got; frontend/package.json pins $want (npm install --global npm@$want)"
      fi
    else
      bad "npm (it comes with node)"
    fi
  else
    bad "node 24 or newer (https://nodejs.org)"
  fi

  # GitHub runs release workflows only: every check runs here (AGENTS.md).
  info "For a commit (the pre-commit hook)"
  if [ -x .venv/bin/pre-commit ] || have pre-commit; then ok "pre-commit"; else bad "pre-commit (./dev.sh setup installs it into .venv)"; fi
  if have gitleaks; then ok "gitleaks $(gitleaks version 2>/dev/null)"; else bad "gitleaks, the pre-commit hook scans staged changes (brew install gitleaks)"; fi
  if have shellcheck; then ok "shellcheck"; else bad "shellcheck, the hook and make lint check the shell scripts (brew install shellcheck)"; fi
  if have actionlint; then ok "actionlint"; else bad "actionlint, for a changed workflow (brew install actionlint)"; fi
  if have zizmor; then ok "zizmor"; else bad "zizmor, for a changed workflow (brew install zizmor)"; fi

  info "For a release (make release-check: ci, security, audit)"
  if have trivy; then ok "trivy $(trivy --version 2>/dev/null | sed -n 's/^Version: //p')"; else bad "trivy, for make security (brew install trivy)"; fi
  if [ "${BATS_MODE:-docker}" = local ]; then
    if have bats; then ok "bats (BATS_MODE=local)"; else bad "bats, for BATS_MODE=local (brew install bats-core)"; fi
  elif have docker && docker info >/dev/null 2>&1; then
    ok "docker is running"
  else
    bad "docker is missing or not running: make ci tests the installer, the images and the desktop crate for Linux in containers"
  fi
  want="$(sed -n 's/^CARGO_DENY_VERSION *:= *//p' Makefile)"
  if have cargo-deny; then
    got="$(cargo deny --version 2>/dev/null | awk '{ print $2 }')"
    if [ "$got" = "$want" ]; then ok "cargo-deny $got"; else note "cargo-deny $got; make audit is reviewed with $want"; fi
  else
    bad "cargo-deny, for make audit (cargo install cargo-deny --version $want --locked)"
  fi

  info "For some commands"
  if have gh; then ok "gh"; else note "gh is missing: needed for the make github-* targets (brew install gh)"; fi
  if have act; then ok "act"; else note "act is missing: needed for make act (brew install act)"; fi

  info "Checkout"
  if [ -d .venv ]; then ok ".venv exists"; else bad ".venv is missing (./dev.sh setup)"; fi
  if [ -x .venv/bin/python ]; then
    if .venv/bin/python -c 'import alp_rust' >/dev/null 2>&1; then ok "alp_rust is built"; else note "alp_rust is not built (./dev.sh build)"; fi
  fi
  if [ -d frontend/node_modules ]; then ok "web UI packages are installed"; else bad "web UI packages are not installed (./dev.sh setup)"; fi
  if have uv; then
    if got="$(make --no-print-directory -s versions 2>&1)"; then ok "$got"; else bad "$got"; fi
  fi
  if git rev-parse --git-dir >/dev/null 2>&1; then
    got="$(git symbolic-ref --quiet --short HEAD 2>/dev/null || echo 'detached HEAD')"
    if [ "$got" = main ]; then ok "on main"; else note "on '$got'; make github-push only commits and pushes main"; fi
    if got="$(git remote get-url origin 2>/dev/null)"; then
      ok "origin is $got"
    else
      note "no origin remote (make github-repo-create, or make github-remote-ssh)"
    fi
    if grep -q pre-commit "$(git rev-parse --git-path hooks/pre-commit)" 2>/dev/null; then
      ok "the pre-commit hook is installed"
    else
      bad "the pre-commit hook is not installed (make hooks)"
    fi
    if grep -q pre-commit "$(git rev-parse --git-path hooks/pre-push)" 2>/dev/null; then
      bad "an old pre-push hook is installed (uv run --extra dev pre-commit uninstall --hook-type pre-push)"
    fi
    tracked="$(git ls-files -- '.env' '.env.*' '**/.env' '**/.env.*' ':!:.env.example' ':!:**/.env.example')"
    if [ -n "$tracked" ]; then bad "env files are tracked by git and must never be committed: $tracked"; else ok "no env file is tracked"; fi
  else
    note "not a git repository yet (make github-bootstrap creates it and the GitHub repository)"
  fi

  echo
  if [ "$problems" -gt 0 ]; then fail "$problems problem(s) found."; fi
  echo "Everything needed is in place."
}

# The Python commands need the venv; the web commands need the installed packages.
ready_python() {
  need uv "See https://docs.astral.sh/uv/."
  [ -d .venv ] || fail "The Python environment is missing. Run: ./dev.sh setup"
}
ready_web() {
  need node "Install Node.js 24 or newer."
  need npm "It comes with Node.js."
  [ -d frontend/node_modules ] || fail "The web UI packages are not installed. Run: ./dev.sh setup"
}

setup() {
  need uv "See https://docs.astral.sh/uv/."
  need node "Install Node.js 24 or newer."
  need npm "It comes with Node.js."
  info "Python dependencies and git hooks"
  make --no-print-directory setup
  info "alp_rust"
  make --no-print-directory build
  info "Web UI packages"
  (cd frontend && npm ci)
  echo
  echo "Done. ./dev.sh doctor checks the rest, ./dev.sh dev starts the app."
}

# Build and test output, and the caches the tools write. Fixed paths below the repository
# root, nothing computed.
remove_output() {
  rm -rf -- \
    "$ROOT/.ci-reports" \
    "$ROOT/.pytest_cache" \
    "$ROOT/.ruff_cache" \
    "$ROOT/.hypothesis" \
    "$ROOT/.coverage" \
    "$ROOT/htmlcov" \
    "$ROOT/site" \
    "$ROOT/dist" \
    "$ROOT/frontend/coverage" \
    "$ROOT/frontend/tsconfig.tsbuildinfo"
  find "$ROOT/src" "$ROOT/tests" "$ROOT/scripts" "$ROOT/docs" "$ROOT/examples" -type d -name __pycache__ -prune -exec rm -rf -- {} +
}

clean() {
  remove_output
  echo "Removed caches, reports and build output. .venv, node_modules and target/ are untouched (./dev.sh clean-all removes them)."
}

# clean, then everything an install or a build put into the repository. Never .env files,
# never ~/.alp.
clean_all() {
  remove_output
  rm -rf -- \
    "$ROOT/.venv" \
    "$ROOT/.venv-py314" \
    "$ROOT/rust/target" \
    "$ROOT/frontend/src-tauri/target" \
    "$ROOT/frontend/src-tauri/gen/schemas" \
    "$ROOT/examples/cross_device_travel/target" \
    "$ROOT/frontend/dist" \
    "$ROOT/src/alp/server/static"
  # node_modules of the web UI and of the bundled Node helpers, found below the root.
  find "$ROOT" -path "$ROOT/.git" -prune -o -type d -name node_modules -prune -exec rm -rf -- {} +
  echo "Removed the virtualenvs, node_modules, target/ and the built web UI. Run ./dev.sh setup to install again."
}

case "$COMMAND" in
  help | -h | --help) usage ;;
  doctor) doctor ;;
  setup) setup ;;
  dev) ready_python && ready_web && uv run alp gui "$@" ;;
  server) ready_python && uv run alp serve "$@" ;;
  web) ready_web && cd frontend && npm run dev -- "$@" ;;
  desktop) ready_web && cd frontend && npm run tauri -- dev "$@" ;;
  build) ready_python && make --no-print-directory build ;;
  build-web) ready_web && cd frontend && npm run build ;;
  check)
    ready_python
    make --no-print-directory lint
    scripts/ci/gitleaks.sh --staged
    ;;
  format) ready_python && make --no-print-directory format ;;
  test)
    ready_python
    if [ "$#" -eq 0 ]; then make --no-print-directory test; else uv run pytest "$@"; fi
    ;;
  test-rust)
    need cargo "Install rustup: https://rustup.rs"
    cd rust
    if [ "$#" -eq 0 ]; then cargo test --workspace; else cargo test "$@"; fi
    ;;
  test-web) ready_web && cd frontend && npx vitest run "$@" ;;
  docs) need uv "See https://docs.astral.sh/uv/." && uv run --extra docs mkdocs serve -a 127.0.0.1:8001 "$@" ;;
  clean) clean ;;
  clean-all) clean_all ;;
  *)
    usage >&2
    fail "Unknown command: $COMMAND"
    ;;
esac
