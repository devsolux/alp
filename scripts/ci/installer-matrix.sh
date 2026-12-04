#!/usr/bin/env bash
# End-to-end installer test in throwaway Linux containers, as a non-root user.
# Ported from the former installer-integration.yml workflow (Linux matrix).
# Env: INSTALLER_IMAGES (space-separated), PLATFORM (e.g. linux/amd64).
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

read -r -a images <<< "${INSTALLER_IMAGES:-ubuntu:22.04 ubuntu:24.04 fedora:40}"

# Runs inside the container as root; the source tree arrives on stdin.
# shellcheck disable=SC2016  # expanded inside the container
inner='
set -euo pipefail
mkdir -p /opt/alp-src && tar -xf - -C /opt/alp-src
if command -v apt-get >/dev/null; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null && apt-get install -y -qq curl git python3 sudo >/dev/null
else
  dnf install -y -q curl git python3 sudo >/dev/null
fi
useradd -m -s /bin/bash testuser
mv /opt/alp-src /home/testuser/alp-src
install -m 755 /home/testuser/alp-src/tests/install/bash/stubs/ollama-mock /usr/local/bin/ollama
chown -R testuser:testuser /home/testuser
su testuser -c "
  set -euo pipefail
  cd ~/alp-src
  # The installer clones ALP_REPO_URL, so give it a git repository.
  if [ ! -d .git ]; then
    git init -q && git add -A
    git -c user.name=local-ci -c user.email=local-ci@localhost commit -qm snapshot
  fi
  export ALP_REPO_URL=file://\$HOME/alp-src
  bash scripts/install/install.sh --no-bg-orchestrator
  test -d ~/.alp/src
  test -d ~/.alp/.venv
  test -f ~/.alp/config.toml
  test -f ~/.alp/.state/install-state.json
  test -L ~/.local/bin/alp
  ~/.local/bin/alp --version
  ~/.local/bin/alp doctor
  ~/.local/bin/alp-uninstall --yes
  test ! -d ~/.alp
  test ! -L ~/.local/bin/alp
"
echo "installer: OK"
'

failed=()
for image in "${images[@]}"; do
  echo "=== installer: $image ${PLATFORM:+($PLATFORM)}"
  if ! source_tar | docker run -i --rm ${platform_args[@]+"${platform_args[@]}"} "$image" bash -c "$inner"; then
    failed+=("$image")
  fi
done

if ((${#failed[@]})); then
  echo "installer-matrix: failed on ${failed[*]}" >&2
  exit 1
fi
echo "installer-matrix: all images passed"
