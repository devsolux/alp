#!/usr/bin/env bash
set -euo pipefail

# Bump the desktop app version across its 3 config files. The other manifests must name the
# same version; `make versions` lists the ones that do not yet.
# Usage: ./scripts/bump-desktop-version.sh <semver>
# Example: ./scripts/bump-desktop-version.sh 1.0.1

if [ $# -ne 1 ]; then
  echo "Usage: $0 <version>"
  echo "Example: $0 1.0.1"
  exit 1
fi

VERSION="$1"

# Validate semver (major.minor.patch, optional pre-release)
if ! echo "$VERSION" | grep -qE '^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.]+)?$'; then
  echo "Error: '$VERSION' is not a valid semver (expected X.Y.Z or X.Y.Z-pre)"
  exit 1
fi

FRONTEND_DIR="$(cd "$(dirname "$0")/../frontend" && pwd)"

# 1. package.json
node -e "
  const fs = require('fs');
  const path = '${FRONTEND_DIR}/package.json';
  const pkg = JSON.parse(fs.readFileSync(path, 'utf8'));
  pkg.version = '${VERSION}';
  fs.writeFileSync(path, JSON.stringify(pkg, null, 2) + '\n');
"
echo "Updated frontend/package.json -> ${VERSION}"

# 2. tauri.conf.json
node -e "
  const fs = require('fs');
  const path = '${FRONTEND_DIR}/src-tauri/tauri.conf.json';
  const conf = JSON.parse(fs.readFileSync(path, 'utf8'));
  conf.version = '${VERSION}';
  fs.writeFileSync(path, JSON.stringify(conf, null, 2) + '\n');
"
echo "Updated frontend/src-tauri/tauri.conf.json -> ${VERSION}"

# 3. Cargo.toml
sed -i.bak "s/^version = \".*\"/version = \"${VERSION}\"/" "${FRONTEND_DIR}/src-tauri/Cargo.toml"
rm -f "${FRONTEND_DIR}/src-tauri/Cargo.toml.bak"
echo "Updated frontend/src-tauri/Cargo.toml -> ${VERSION}"

echo ""
echo "Version bumped to ${VERSION} in all 3 files."
echo ""
echo "Next steps:"
echo "  make versions         # names the manifests that still need ${VERSION}"
echo "  make github-push GITHUB_COMMIT_MSG='chore: raise the version to ${VERSION}'"
echo "  make github-release   # tags v${VERSION}: docs site and stable desktop release"
