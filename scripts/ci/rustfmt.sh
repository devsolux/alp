#!/usr/bin/env bash
# Pre-commit hook: formats the given Rust files with the toolchain of rust-toolchain.toml.
# rustup's proxy comes first, because Homebrew's rustfmt ignores that file.
set -euo pipefail

for dir in /opt/homebrew/opt/rustup/bin "$HOME/.cargo/bin"; do
  if [[ -x "$dir/rustfmt" ]]; then
    PATH="$dir:$PATH"
    break
  fi
done
exec rustfmt --edition 2024 "$@"
