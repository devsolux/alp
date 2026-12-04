#!/usr/bin/env bash
# Remembers the source tree that last passed `make ci`, so the pre-push hook does not run the
# same checks again for a commit whose tree already passed them. `make github-push` runs the
# checks right before it commits, and the push that follows would otherwise repeat them.
#
#   tree-mark.sh tree          the hash of the working tree as `git add -A` would commit it
#   tree-mark.sh mark <hash>   record <hash> as passed, if the working tree still has it
#   tree-mark.sh pre-push      the pre-push hook: make ci, unless the pushed tree passed
#
# The mark lives in the git directory, never in the working tree. Outside a git checkout
# `tree` prints nothing and `mark` records nothing.
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

mark_file() { git rev-parse --git-path alp-ci-passed; }

# Stages everything into a throwaway index (a copy of the real one, so unchanged files are
# not hashed again) and writes it as a tree object. The real index is never touched.
worktree_hash() {
  local index real status=0
  index="$(mktemp "${TMPDIR:-/tmp}/alp-ci-index.XXXXXX")"
  real="$(git rev-parse --git-path index)"
  if [[ -f "$real" ]]; then cp "$real" "$index"; else rm -f "$index"; fi
  GIT_INDEX_FILE="$index" git add -A >/dev/null 2>&1 && GIT_INDEX_FILE="$index" git write-tree || status=$?
  rm -f "$index"
  return "$status"
}

case "${1:-}" in
  tree)
    in_git || exit 0
    worktree_hash
    ;;
  mark)
    in_git || exit 0
    [[ -n "${2:-}" ]] || exit 0
    if [[ "$(worktree_hash)" == "$2" ]]; then
      printf '%s\n' "$2" >"$(mark_file)"
    else
      echo "tree-mark: files changed while make ci ran; the next push runs it again" >&2
    fi
    ;;
  pre-push)
    # pre-commit names the commit being pushed in PRE_COMMIT_TO_REF.
    passed="$(cat "$(mark_file)" 2>/dev/null || true)"
    pushed="$(git rev-parse --verify --quiet "${PRE_COMMIT_TO_REF:-HEAD}^{tree}" 2>/dev/null || true)"
    if [[ -n "$passed" && "$passed" == "$pushed" ]]; then
      echo "make ci already passed for this tree ($passed); not running it again."
      exit 0
    fi
    exec make --no-print-directory ci
    ;;
  *)
    echo "usage: $0 tree | mark <hash> | pre-push" >&2
    exit 2
    ;;
esac
