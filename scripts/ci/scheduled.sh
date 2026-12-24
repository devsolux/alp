#!/usr/bin/env bash
# Weekly local audit, run by launchd (deploy/launchd/com.devsolux.alp.ci-audit.plist) after
# `make launchd-install`. It also fetches the clone statistics, which GitHub keeps for two
# weeks. Override the targets with ALP_SCHEDULED_TARGETS="audit".
set -uo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT" || exit 1

# launchd starts jobs with a minimal PATH.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.cargo/bin:$HOME/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

log_dir="$HOME/Library/Logs/alp-ci"
mkdir -p "$log_dir"
log="$log_dir/$(date +%Y-%m-%d_%H%M%S).log"
read -r -a targets <<< "${ALP_SCHEDULED_TARGETS:-audit clone-stats}"

{
  echo "=== $(date) scheduled local audit: ${targets[*]}"
  status=0
  for target in "${targets[@]}"; do
    echo "--- make $target"
    make --no-print-directory "$target" || { status=$?; echo "!!! make $target failed ($status)"; }
  done
  echo "=== finished with status $status"
} >> "$log" 2>&1

if grep -q '^!!! make' "$log"; then
  osascript -e "display notification \"Scheduled audit found problems. See $log\" with title \"ALP local CI\"" || true
  exit 1
fi
