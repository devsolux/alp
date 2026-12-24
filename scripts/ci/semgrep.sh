#!/usr/bin/env bash
# Semgrep SAST in the pinned scanner image (multi-arch; native on arm64).
# In a git checkout only findings new relative to origin/main fail, in committed and
# uncommitted work alike; SEMGREP_FULL=1, or no git checkout, scans everything.
#   semgrep.sh <json-report-path>
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

IMAGE="semgrep/semgrep:1.185.0@sha256:67518c174185a2043fdbed16c70631b79209499b3671178e7194379b48295a0d"
TARGETS=(src/alp scripts/security)
report="${1:?usage: semgrep.sh <json-report-path>}"
mkdir -p "$(dirname "$report")"
report_dir="$(cd "$(dirname "$report")" && pwd)"

# src/alp/server/static is the gitignored web UI build (minified JS). A git
# checkout never scans it, since only files git would commit are scanned; outside
# git it would be scanned, and its parse timeouts fail --strict. Its sources live in
# frontend/, outside the scanned paths. --exclude patterns match relative to
# the scan targets, hence the leading **/.
# --timeout: some taint rules need well over the 5 s per-rule default on large
# modules under a full parallel scan, and --strict turns a timeout into a failure.
args=(--config=p/python --config=p/security-audit --error --strict --timeout=300
      --metrics=off --disable-version-check --skip-unknown-extensions
      --exclude='**/server/static'
      --json-output="/report/$(basename "$report")")

if ! in_git; then
  echo "semgrep: full scan"
  exec docker run --rm -v "$ROOT:/src" -v "$report_dir:/report" -w /src \
    "$IMAGE" semgrep scan "${args[@]}" "${TARGETS[@]}"
fi

baseline="${SEMGREP_BASELINE:-}"
if [[ -z "${SEMGREP_FULL:-}" && -z "$baseline" ]] \
   && git rev-parse -q --verify origin/main >/dev/null; then
  baseline=$(git merge-base HEAD origin/main)
fi

# Semgrep reads the changed files from the index, so it sees neither unstaged edits nor
# untracked files, and it resets a clean checkout to the baseline while it scans. It
# therefore never gets the checkout. It gets a throwaway repository instead: one commit
# with the scanned paths as `git add -A` would commit them, on top of one with the
# baseline's. The repository borrows the checkout's objects and travels as a git bundle.
work="$(mktemp -d "${TMPDIR:-/tmp}/alp-semgrep.XXXXXX")"
trap 'rm -rf "$work"' EXIT
scan=(git --git-dir="$work/scan.git")
"${scan[@]}" init -q --bare
objects="$(git rev-parse --git-path objects)"
[[ "$objects" == /* ]] || objects="$ROOT/$objects"
printf '%s\n' "$objects" >"$work/scan.git/objects/info/alternates"
export GIT_AUTHOR_NAME=semgrep GIT_AUTHOR_EMAIL=semgrep@localhost
export GIT_COMMITTER_NAME=semgrep GIT_COMMITTER_EMAIL=semgrep@localhost

# snapshot <tree-ish> <message> [<parent>]: a commit of the scanned paths of <tree-ish>.
# Its callers run it in $(...), where bash turns `set -e` off: each step returns its own
# failure, so a tree that cannot be read stops the scan instead of emptying it.
snapshot() {
  local tree
  rm -f "$work/index"
  "${scan[@]}" ls-tree -r -z "$1" -- "${TARGETS[@]}" .semgrepignore \
    | GIT_INDEX_FILE="$work/index" "${scan[@]}" update-index -z --index-info || return
  tree="$(GIT_INDEX_FILE="$work/index" "${scan[@]}" write-tree)" || return
  # shellcheck disable=SC2086  # <parent> is a commit hash
  "${scan[@]}" commit-tree "$tree" ${3:+-p $3} -m "$2"
}

current="$(scripts/ci/tree-mark.sh tree)"
if [[ -n "$baseline" ]]; then
  echo "semgrep: reporting findings new since $baseline, uncommitted changes included"
  base="$(snapshot "$baseline" "baseline $baseline")"
  head="$(snapshot "$current" "working tree" "$base")"
  args+=(--baseline-commit "$base")
else
  echo "semgrep: full scan"
  head="$(snapshot "$current" "working tree")"
fi
"${scan[@]}" update-ref refs/heads/scan "$head"
"${scan[@]}" symbolic-ref HEAD refs/heads/scan

# shellcheck disable=SC2016  # "$@" belongs to the shell in the container
"${scan[@]}" bundle create -q - HEAD refs/heads/scan \
  | docker run -i --rm -v "$report_dir:/report" "$IMAGE" sh -c \
      'cat >/tmp/scan.bundle && git clone -q /tmp/scan.bundle /src && cd /src && exec semgrep scan "$@"' \
      sh "${args[@]}" "${TARGETS[@]}"
