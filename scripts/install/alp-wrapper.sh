#!/usr/bin/env bash
# alp-wrapper.sh — symlinked to ~/.local/bin/alp.
# Activates the managed venv and execs the real alp CLI.

ALP_HOME="${ALP_HOME:-$HOME/.alp}"
VENV="$ALP_HOME/.venv"

if [[ ! -d "$VENV" ]]; then
    echo "alp: venv not found at $VENV" >&2
    echo "Re-run the installer: curl -fsSL https://devsolux.github.io/alp/install.sh | bash" >&2
    exit 1
fi

exec "$VENV/bin/alp" "$@"
