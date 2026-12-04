#!/usr/bin/env bash
# Create the next rolling dev tag (vX.Y.(Z+1).devN) at HEAD, the version
# autotag.yml used to cut on every push to main. With PUSH=1 the tag is pushed,
# which starts the tag-triggered release workflows (PyPI, desktop, docs).
# Keep the version logic in sync with .github/workflows/autotag.yml.
set -euo pipefail
# shellcheck source=scripts/ci/lib.sh
source "$(dirname "$0")/lib.sh"
cd "$ROOT"

in_git || { echo "dev-tag: not a git checkout" >&2; exit 1; }
if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
  echo "dev-tag: working tree has uncommitted changes; commit or stash first" >&2
  exit 1
fi

git fetch --quiet --tags origin
LATEST_RELEASE=$(git tag --list 'v[0-9]*' --merged HEAD \
  | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -1 || true)
if [[ -z "$LATEST_RELEASE" ]]; then
  echo "dev-tag: no release tag (vX.Y.Z) reachable from HEAD" >&2
  exit 1
fi
BASE="${LATEST_RELEASE#v}"
IFS=. read -r MAJOR MINOR PATCH <<< "$BASE"
PATCH="${PATCH%%[!0-9]*}"
TAG="v${MAJOR}.${MINOR}.$((PATCH + 1)).dev$(git rev-list --count HEAD)"
HEAD_SHA=$(git rev-parse HEAD)

if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  existing=$(git rev-parse "$TAG^{commit}")
  if [[ "$existing" != "$HEAD_SHA" ]]; then
    echo "dev-tag: $TAG already exists at $existing, but HEAD is $HEAD_SHA" >&2
    exit 1
  fi
  echo "dev-tag: $TAG already points at HEAD"
else
  git tag "$TAG"
  echo "dev-tag: created $TAG at $HEAD_SHA (base $LATEST_RELEASE, branch $(git branch --show-current))"
fi

if [[ "${PUSH:-}" == 1 ]]; then
  git push origin "refs/tags/$TAG"
  echo "dev-tag: pushed $TAG; release workflows are starting on GitHub"
else
  echo "dev-tag: not pushed. Run: git push origin $TAG   (or: make dev-tag PUSH=1)"
fi
