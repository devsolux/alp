#!/usr/bin/env bash
# Secret scan with gitleaks. Findings are redacted in the output.
#   gitleaks.sh           full git history (working tree outside a git checkout)
#   gitleaks.sh --staged  staged changes only (pre-commit hook)
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

args=(--no-banner --redact -v --config .gitleaks.toml)
if in_git; then
  if [[ "${1:-}" == "--staged" ]]; then
    exec gitleaks git --pre-commit --staged "${args[@]}" .
  fi
  exec gitleaks git "${args[@]}" .
fi

if [[ "${1:-}" == "--staged" ]]; then
  echo "gitleaks: not a git checkout; nothing staged to scan" >&2
  exit 0
fi
echo "gitleaks: not a git checkout; scanning the working tree" >&2
exec gitleaks dir "${args[@]}" .
