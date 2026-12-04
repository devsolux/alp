#!/usr/bin/env bash
# Semgrep SAST in the pinned scanner image (multi-arch; native on arm64).
# In a git checkout only findings new relative to origin/main fail, matching
# the old PR gate; SEMGREP_FULL=1, or no git checkout, scans everything.
#   semgrep.sh <json-report-path>
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

IMAGE="semgrep/semgrep:1.185.0@sha256:67518c174185a2043fdbed16c70631b79209499b3671178e7194379b48295a0d"
report="${1:?usage: semgrep.sh <json-report-path>}"
report_rel="${report#"$ROOT"/}"

# src/alp/server/static is the gitignored web UI build (minified JS). A git
# checkout never scans it, since semgrep lists files with git; outside git it
# would be scanned, and its parse timeouts fail --strict. Its sources live in
# frontend/, outside the scanned paths. --exclude patterns match relative to
# the scan targets, hence the leading **/.
# --timeout: some taint rules need well over the 5 s per-rule default on large
# modules under a full parallel scan, and --strict turns a timeout into a failure.
args=(--config=p/python --config=p/security-audit --error --strict --timeout=300
      --metrics=off --disable-version-check --skip-unknown-extensions
      --exclude='**/server/static'
      --json-output="$report_rel")

baseline="${SEMGREP_BASELINE:-}"
if [[ -z "${SEMGREP_FULL:-}" && -z "$baseline" ]] && in_git \
   && git rev-parse -q --verify origin/main >/dev/null; then
  baseline=$(git merge-base HEAD origin/main)
fi
if [[ -n "$baseline" ]]; then
  echo "semgrep: reporting findings new since $baseline"
  args+=(--baseline-commit "$baseline")
else
  echo "semgrep: full scan"
fi

exec docker run --rm -v "$ROOT:/src" -w /src \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/src \
  "$IMAGE" semgrep scan "${args[@]}" src/alp scripts/security
