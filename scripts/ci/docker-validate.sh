#!/usr/bin/env bash
# Build a runtime image from the source tree and smoke-test it offline.
#   docker-validate.sh <dockerfile> <cpu|gpu>
# Env: IMAGE (tag), PLATFORM (e.g. linux/amd64 to emulate x86_64 on Apple Silicon).
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

usage="usage: docker-validate.sh <dockerfile> <cpu|gpu>"
dockerfile="${1:?$usage}"
kind="${2:?$usage}"
image="${IMAGE:-alp-validation:local}"

echo "docker-validate: building $image from $dockerfile ${PLATFORM:+for $PLATFORM}"
source_tar | docker build ${platform_args[@]+"${platform_args[@]}"} --progress=plain \
  --file "$dockerfile" --tag "$image" -

run=(docker run --rm ${platform_args[@]+"${platform_args[@]}"} --network none)

if [[ "$kind" == cpu ]]; then
  "${run[@]}" "$image" --version
  "${run[@]}" --entrypoint python "$image" -c '
import os
from pathlib import Path
from importlib.resources import files
from importlib.util import find_spec
import alp_rust
from alp.cli._presets import available_presets
assert find_spec("pip") is None, "the server needs no pip"
assert os.getuid() != 0, "runtime must use an unprivileged user"
assert os.access(Path.home(), os.W_OK), "runtime home must be writable"
assert files("alp.server").joinpath("static/index.html").is_file()
assert available_presets(), "starter presets must be bundled"
print("Container runtime smoke checks passed")
'
else
  "${run[@]}" --env NVIDIA_DISABLE_REQUIRE=true "$image" --version
  "${run[@]}" --entrypoint python "$image" -c '
import os, sys
from pathlib import Path
import datasets, lxml.etree, alp_rust
assert (3, 11) <= sys.version_info[:2] < (3, 14)
assert sys.prefix == "/opt/alp/venv"
assert os.getuid() != 0
assert os.access(Path.home(), os.W_OK)
print("GPU image Python/native runtime checks passed without GPU hardware")
'
fi
