#!/usr/bin/env bash
# Checks the Apple notarization login (A_ID, A_PASS, A_TEAM) with a read-only
# `notarytool history` call. It submits nothing, yet takes the same auth path as
# notarization, so a wrong password, a wrong team or a pending agreement shows up
# in seconds with its cause named, not at the end of a long build.
#
# Used by desktop.yml before a notarized build and by release-secrets.yml.
set -uo pipefail

missing=""
[ -z "${A_ID:-}" ] && missing="$missing APPLE_ID"
[ -z "${A_PASS:-}" ] && missing="$missing APPLE_PASSWORD"
[ -z "${A_TEAM:-}" ] && missing="$missing APPLE_TEAM_ID"
if [ -n "$missing" ]; then
  echo "::error::Notarization needs APPLE_ID, APPLE_PASSWORD and APPLE_TEAM_ID; missing:$missing"
  exit 1
fi

# Retry only to absorb transient network faults. Credential and account errors
# are deterministic, so the first definitive answer ends the check.
attempt=1
while [ "$attempt" -le 3 ]; do
  # Capture a failure in a conditional so it reaches the diagnostics below even
  # when the caller runs bash with -e.
  if out=$(xcrun notarytool history \
    --apple-id "$A_ID" \
    --team-id "$A_TEAM" \
    --password "$A_PASS" \
    --output-format json 2>&1); then
    rc=0
  else
    rc=$?
  fi

  if [ $rc -eq 0 ]; then
    echo "Apple notarization preflight OK — credentials valid, team reachable, agreements in effect."
    exit 0
  fi

  case "$out" in
    *"Invalid credentials"*|*"401"*)
      echo "::error::Apple notarization preflight failed: invalid credentials (HTTP 401)."
      echo "::error::APPLE_PASSWORD must be an app-specific password from appleid.apple.com,"
      echo "::error::generated while signed in as the SAME Apple ID as APPLE_ID. A regular"
      echo "::error::Apple ID password will not work, and a password minted under a different"
      echo "::error::Apple ID authenticates as that other account."
      exit 1
      ;;
    *"Invalid or inaccessible developer team ID"*)
      echo "::error::Apple notarization preflight failed: APPLE_ID is not a member of team APPLE_TEAM_ID (HTTP 403)."
      echo "::error::The Team ID must match the signing certificate. Read it from the cert's"
      echo "::error::subject, where it appears as: Developer ID Application: NAME (TEAMID)."
      echo "::error::If you belong to several teams, confirm APPLE_ID is a member of this one."
      exit 1
      ;;
    *"required agreement"*|*"agreement"*)
      echo "::error::Apple notarization preflight failed: the team has no in-effect agreement (HTTP 403)."
      echo "::error::Apple reissues the Developer Program License Agreement periodically and"
      echo "::error::notarization is refused until it is accepted. ONLY THE ACCOUNT HOLDER can"
      echo "::error::accept it — team Admins cannot. Sign in to the account that owns this team:"
      echo "::error::  1. https://developer.apple.com/account -> review any pending agreement"
      echo "::error::  2. App Store Connect -> Business -> accept anything pending there too"
      echo "::error::Certificates stay valid while this is outstanding, so signing still works."
      exit 1
      ;;
  esac

  echo "Preflight attempt ${attempt}/3 failed with a non-credential error."
  echo "$out" | tail -5
  attempt=$((attempt + 1))
  [ "$attempt" -le 3 ] && sleep 10
done

echo "::error::Apple notarization preflight failed after 3 attempts. Last output:"
echo "$out" | tail -20
exit 1
