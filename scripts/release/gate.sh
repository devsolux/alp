#!/usr/bin/env bash
# Ties the tag of a release to the commit that passed every check.
#   gate.sh begin   may this commit become a release? (start of `make release-check`)
#   gate.sh pass    remember that this commit passed   (end of `make release-check`)
#   gate.sh tag     tag this commit, if it passed      (`make release-tag`)
# The result is one line in a file inside the Git folder, so it is never committed:
# "running <commit>" while the checks run, "passed <commit>" afterwards.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

fail() {
  echo "error: $1" >&2
  exit 1
}

python() { uv run --no-project --python 3.13 python "$@"; }

state="$(git rev-parse --git-path release-check)"
commit="$(git rev-parse --verify --quiet HEAD)" || fail "there is no commit yet"

clean() {
  [[ -z "$(git status --porcelain)" ]] || fail "there are uncommitted files; commit them first"
}

# The version of this commit, if it can become a release.
releasable() {
  local branch message version
  branch="$(git symbolic-ref --quiet --short HEAD || echo 'no branch')"
  [[ "$branch" == main ]] || fail "a release is made on main, not on $branch"
  message="$(git log -1 --format=%B)"
  # GitHub starts nothing for a commit with one of these marks, not even for its tag.
  if grep -Eiq '\[(skip ci|ci skip|no ci|skip actions|actions skip)\]|^skip-checks: *true' <<<"$message"; then
    fail "the commit message tells GitHub to skip workflows, and that includes the tag"
  fi
  version="$(python scripts/release/version.py print)" || exit 1
  python scripts/release/prepare.py local "$version" >&2 || exit 1
  echo "$version"
}

case "${1:-}" in
  begin)
    rm -f "$state"
    clean
    version="$(releasable)"
    echo "running $commit" >"$state"
    echo "release-check: ALP $version, commit $commit"
    ;;
  pass)
    clean
    [[ "$(cat "$state" 2>/dev/null)" == "running $commit" ]] || fail "the commit changed during the check; run make release-check again"
    echo "passed $commit" >"$state"
    echo "release-check: commit $commit passed. Next: make release-tag"
    ;;
  tag)
    clean
    [[ "$(cat "$state" 2>/dev/null)" == "passed $commit" ]] || fail "make release-check has not passed for this commit ($commit)"
    version="$(releasable)"
    git tag --annotate "v$version" --message "ALP $version"
    echo "Created the tag v$version. Nothing was pushed. Push main first, then only this tag:"
    echo "  git push origin main"
    echo "  git push origin refs/tags/v$version"
    ;;
  *) fail "usage: gate.sh begin|pass|tag" ;;
esac
