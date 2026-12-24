#!/usr/bin/env bash
# Starts a finished Mac app once, asks it to quit as macOS and SoluxHub do, and expects a clean
# end. The app gets an empty home folder and a keychain of its own. A sandbox keeps it from
# writing to the real home folder and from reading the real keychains.
#   start-mac.sh APP VERSION
set -euo pipefail

app="$(cd "$1" && pwd -P)"
version="$2"
info="$app/Contents/Info.plist"
main="$app/Contents/MacOS/$(plutil -extract CFBundleExecutable raw "$info")"
program=""
home="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/alp-home.XXXXXX")"
home="$(cd "$home" && pwd -P)"

finish() {
  if [[ -n "$program" ]] && kill -0 "$program" 2>/dev/null; then kill -KILL "$program"; fi
  rm -rf "$home"
}
trap finish EXIT

fail() {
  if [[ -f "$home/output.log" ]]; then tail -40 "$home/output.log"; fi
  echo "::error::$1"
  exit 1
}

[[ "$(plutil -extract CFBundleShortVersionString raw "$info")" == "$version" ]] \
  || fail "The app does not have the version $version"

mkdir -p "$home/Library/Keychains" "$home/Library/Preferences"
in_home() { HOME="$home" CFFIXED_USER_HOME="$home" "$@"; }
[[ -z "$(in_home security list-keychains -d user)" ]] \
  || fail "macOS ignores the temporary home folder; the app was not started"
keychain="$home/Library/Keychains/start-test.keychain-db"
in_home security create-keychain -p start-test "$keychain"
in_home security list-keychains -d user -s "$keychain"
in_home security default-keychain -d user -s "$keychain"
in_home security unlock-keychain -p start-test "$keychain"

# The last rule that matches wins.
cat >"$home/sandbox.sb" <<END
(version 1)
(allow default)
(deny file-write* (subpath "$HOME"))
(deny file-read* (subpath "$HOME/Library/Keychains"))
(allow file-write* (subpath "$home"))
END
# env and sandbox-exec replace themselves, so this is the process of the app.
env HOME="$home" CFFIXED_USER_HOME="$home" \
  sandbox-exec -f "$home/sandbox.sb" "$main" >"$home/output.log" 2>&1 &
program=$!

ask() {
  osascript -l JavaScript -e "ObjC.import('AppKit');
    const app = $.NSRunningApplication.runningApplicationWithProcessIdentifier($program);
    app.isNil() ? 'none' : String(app.$1);"
}
running() { kill -0 "$program" 2>/dev/null; }

for _ in $(seq 60); do
  running || fail "ALP ended while it started"
  [[ "$(ask finishedLaunching)" != true ]] || break
  sleep 1
done
[[ "$(ask finishedLaunching)" == true ]] || fail "ALP did not start within a minute"
# It has to stay, not only to appear.
sleep 5
running || fail "ALP ended right after its start"

ask terminate >/dev/null
for _ in $(seq 20); do
  running || break
  sleep 1
done
if running; then fail "ALP did not quit within 20 seconds"; fi
status=0
wait "$program" || status=$?
[[ $status -eq 0 ]] || fail "ALP ended with $status"
echo "ALP $version started and ended cleanly"
