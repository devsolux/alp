# Shared helpers for the local CI scripts. Source, don't execute.
# shellcheck shell=bash

# Other shells have no BASH_SOURCE. ROOT would then be a folder outside the repository, and
# source_tar would pack that.
: "${BASH_SOURCE[0]:?lib.sh needs bash}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export ROOT

in_git() {
  git -C "$ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1
}

# The hash of the working tree as `git add -A` would commit it. Stages everything into a
# throwaway index (a copy of the real one, so unchanged files are not hashed again) and
# writes it as a tree object. The real index is never touched.
worktree_hash() {
  local index real status=0
  index="$(mktemp "${TMPDIR:-/tmp}/alp-index.XXXXXX")"
  real="$(git rev-parse --git-path index)"
  if [[ -f "$real" ]]; then cp "$real" "$index"; else rm -f "$index"; fi
  GIT_INDEX_FILE="$index" git add -A >/dev/null 2>&1 && GIT_INDEX_FILE="$index" git write-tree || status=$?
  rm -f "$index"
  return "$status"
}

# Write a tar of the source tree to stdout. In a git checkout this is what
# `git add -A` would commit, new files included; outside git it is the working
# tree minus build outputs.
source_tar() {
  if in_git; then
    git -C "$ROOT" archive --format=tar "$(cd "$ROOT" && worktree_hash)"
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
