#!/usr/bin/env bash
# Prints every shell script of the working tree, separated by NUL bytes: what git tracks or
# would add, by extension or by the first line.
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

git ls-files --cached --others --exclude-standard | sort -u | while IFS= read -r file; do
  [[ -f "$file" ]] || continue
  case "$file" in
    *.sh) printf '%s\0' "$file" ;;
    *.*) ;;
    *)
      line="" && IFS= read -r line <"$file" 2>/dev/null || true
      if [[ "$line" =~ ^\#!.*[/\ ](ba)?sh$ ]]; then printf '%s\0' "$file"; fi
      ;;
  esac
done
