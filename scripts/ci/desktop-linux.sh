#!/usr/bin/env bash
# Clippy and the tests of the Tauri desktop crate on Linux, in a container of this Mac's own
# architecture. The code for Linux and its dependencies never compile on macOS.
# Two volumes keep the downloaded crates and the build output between runs. The tests end
# processes and need an init process that collects them (--init).
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

IMAGE=alp-ci-desktop-linux
docker build --quiet --file scripts/ci/desktop-linux.Dockerfile --tag "$IMAGE" . >/dev/null

source_tar | docker run -i --init --rm \
  -v alp-ci-desktop-cargo:/home/builder/.cargo \
  -v alp-ci-desktop-target:/home/builder/target \
  "$IMAGE" bash -euo pipefail -c '
mkdir src && tar -xf - -C src && cd src
# Tauri checks at compile time that the web UI exists. The page itself does not matter here.
mkdir -p frontend/dist && echo "<html><body></body></html>" > frontend/dist/index.html
cd frontend/src-tauri
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
'
