# Shared helpers for the local CI scripts. Source, don't execute.
# shellcheck shell=bash

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export ROOT

in_git() {
  git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

# Write a tar of the source tree to stdout. In a git checkout this is the
# tracked tree including uncommitted edits to tracked files (what CI built
# from `git archive`); outside git it is the working tree minus build outputs.
source_tar() {
  if in_git; then
    local rev
    rev=$(git -C "$ROOT" stash create 2>/dev/null || true)
    git -C "$ROOT" archive --format=tar "${rev:-HEAD}"
  else
    COPYFILE_DISABLE=1 tar -C "$ROOT" \
      --exclude='./.venv*' \
      --exclude='./frontend/node_modules' \
      --exclude='./frontend/dist' \
      --exclude='./rust/target' \
      --exclude='./frontend/src-tauri/target' \
      --exclude='./examples/*/target' \
      --exclude='./site' \
      --exclude='./.ci-reports' \
      --exclude='__pycache__' \
      --exclude='.pytest_cache' \
      --exclude='.ruff_cache' \
      --exclude='.DS_Store' \
      -cf - .
  fi
}

# `docker run` arguments for an optional PLATFORM (e.g. linux/amd64). Expand as
# ${platform_args[@]+"${platform_args[@]}"}: macOS bash 3.2 treats an empty
# array as unbound under `set -u`.
# shellcheck disable=SC2034  # used by the scripts that source this file
if [[ -n "${PLATFORM:-}" ]]; then
  platform_args=(--platform "$PLATFORM")
else
  platform_args=()
fi
