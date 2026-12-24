#!/usr/bin/env bash
# Installer bats tests. Default runs them in an Ubuntu container, matching the
# Linux runner they were written for; BATS_MODE=local uses the host's bats.
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

if [[ "${BATS_MODE:-docker}" == local ]]; then
  ALP_TEST_PYTHON="${ALP_TEST_PYTHON:-$(command -v python3)}" exec bats tests/install/bash/
fi

# install.sh refuses to run as root, so the tests run as an unprivileged
# user, like the GitHub runner user they were written for.
source_tar | docker run -i --rm ${platform_args[@]+"${platform_args[@]}"} ubuntu:24.04 bash -c '
set -euo pipefail
mkdir -p /tmp/alp && tar -xf - -C /tmp/alp
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq >/dev/null && apt-get install -y -qq --no-install-recommends bats python3 git >/dev/null
useradd -m -s /bin/bash tester && chown -R tester:tester /tmp/alp
su tester -c "cd /tmp/alp && ALP_TEST_PYTHON=/usr/bin/python3 bats tests/install/bash/"
'
