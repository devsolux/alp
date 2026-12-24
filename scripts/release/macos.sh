#!/usr/bin/env bash
# Signs, notarizes, checks and packs the Mac app. One step of the release workflow each:
#   macos.sh login                  do the certificate and Apple's login work? Keeps nothing
#   macos.sh compare ARCH           stop if the newest release is signed more strongly
#   macos.sh sign APP               sign everything inside the app, then the app
#   macos.sh notarize FILE          send the app or the disk image to Apple, staple the ticket
#   macos.sh check APP              does the signature match the plan?
#   macos.sh pack APP VERSION ARCH FOLDER    the .app.tar.gz and the .dmg
#   macos.sh cleanup                delete the temporary keychain
#
# PLAN is the signing plan of prepare.py: notarized, developer-id or ad-hoc. NOTARY is apple-id
# or api-key when the plan is notarized. A certificate lives only in a temporary keychain.
# Written for the Bash 3.2 of macOS.
set -euo pipefail

TEAM=BJN7MCFNM8
APP_ID=com.devsolux.alp
PROFILE=alp-notary
ENTITLEMENTS="$(dirname "$0")/../../frontend/src-tauri/Entitlements.plist"
WORK="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/alp-signing"
KEYCHAIN="$WORK/signing.keychain-db"

fail() {
  echo "::error::$1"
  exit 1
}

cleanup() {
  if [[ -f "$KEYCHAIN" ]]; then security delete-keychain "$KEYCHAIN"; fi
  rm -rf "$WORK"
}

# The keychain with the certificate, in the search list so that codesign finds the whole chain.
import_certificate() {
  local password certificate identities
  [[ -n "${APPLE_CERTIFICATE:-}" && -n "${APPLE_CERTIFICATE_PASSWORD:-}" ]] \
    || fail "The plan is $PLAN, but this step got no certificate"
  cleanup
  mkdir -m 700 "$WORK"
  password="$(openssl rand -hex 24)"
  certificate="$WORK/certificate.p12"
  (umask 077 && printf '%s' "$APPLE_CERTIFICATE" | base64 --decode >"$certificate") \
    || fail "APPLE_CERTIFICATE is not a .p12 file in base64"
  security create-keychain -p "$password" "$KEYCHAIN"
  security set-keychain-settings -lut 21600 "$KEYCHAIN"
  security unlock-keychain -p "$password" "$KEYCHAIN"
  # security has no other way to take the password without a window.
  security import "$certificate" -k "$KEYCHAIN" -f pkcs12 -P "$APPLE_CERTIFICATE_PASSWORD" \
    -T /usr/bin/codesign >/dev/null \
    || fail "APPLE_CERTIFICATE cannot be opened with APPLE_CERTIFICATE_PASSWORD"
  rm -f "$certificate"
  security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$KEYCHAIN" >/dev/null
  security list-keychains -d user | tr -d '"' | sed 's/^ *//' >"$WORK/search-list"
  local search=("$KEYCHAIN")
  while IFS= read -r line; do search+=("$line"); done <"$WORK/search-list"
  security list-keychains -d user -s "${search[@]}"

  # -v leaves out expired and revoked certificates.
  identities="$(security find-identity -v -p codesigning "$KEYCHAIN" | grep '"Developer ID Application: ' || true)"
  [[ "$(grep -c . <<<"$identities")" == 1 ]] \
    || fail "APPLE_CERTIFICATE must hold exactly one valid Developer ID Application identity"
  [[ "$identities" == *"($TEAM)"* ]] \
    || fail "The certificate is not from team $TEAM, and SoluxHub refuses every other team"
  IDENTITY="$(awk '{print $2}' <<<"$identities")"
}

explain_login() {
  case "$1" in
    *"Invalid credentials"* | *401*)
      echo "::error::Apple refused the login. APPLE_PASSWORD must be an app-specific password from account.apple.com that belongs to APPLE_ID, not the normal password; an API key must still be active."
      ;;
    *"Invalid or inaccessible developer team ID"*)
      echo "::error::APPLE_ID is not a member of the team APPLE_TEAM_ID, which must be $TEAM."
      ;;
    *agreement*)
      echo "::error::Apple's agreement is not accepted. The account holder has to accept it at developer.apple.com/account and in App Store Connect > Business."
      ;;
    *) return 1 ;;
  esac
}

# Stores the login in the temporary keychain, where notarytool reads it. Apple checks it here.
store_login() {
  local pause output status key
  for pause in 10 30 0; do
    status=0
    if [[ "$NOTARY" == apple-id ]]; then
      [[ "$APPLE_TEAM_ID" == "$TEAM" ]] || fail "APPLE_TEAM_ID is not $TEAM"
      # Without --password, notarytool reads it from its input.
      output="$(printf '%s\n' "$APPLE_PASSWORD" | xcrun notarytool store-credentials "$PROFILE" \
        --apple-id "$APPLE_ID" --team-id "$APPLE_TEAM_ID" --keychain "$KEYCHAIN" 2>&1)" || status=$?
    else
      key="$WORK/api-key.p8"
      (umask 077 && printf '%s\n' "$APPLE_API_PRIVATE_KEY" >"$key")
      output="$(xcrun notarytool store-credentials "$PROFILE" --key "$key" \
        --key-id "$APPLE_API_KEY" --issuer "$APPLE_API_ISSUER" --keychain "$KEYCHAIN" 2>&1)" || status=$?
      rm -f "$key"
    fi
    if [[ $status -eq 0 ]]; then
      echo "Apple accepted the login"
      return
    fi
    if explain_login "$output"; then exit 1; fi
    echo "$output" | tail -5
    if [[ $pause -gt 0 ]]; then
      echo "Next try in $pause seconds"
      sleep "$pause"
    fi
  done
  fail "Apple's notary service did not accept the login"
}

prepare_keychain() {
  if [[ "$PLAN" == ad-hoc ]]; then
    IDENTITY=-
    return
  fi
  import_certificate
  if [[ "$PLAN" == notarized ]]; then store_login; fi
}

# Hardened runtime and timestamp belong to a Developer ID. With an ad-hoc signature the runtime
# could keep the app from starting. More options for codesign, the entitlements, follow the
# identifier. Only the hardened runtime asks for them, so an ad-hoc signature leaves them out.
sign_one() {
  local file="$1" identifier="$2"
  shift 2
  if [[ "$PLAN" == ad-hoc ]]; then
    codesign --force --sign - --identifier "$identifier" "$file"
  else
    codesign --force --sign "$IDENTITY" --keychain "$KEYCHAIN" --options runtime --timestamp \
      --identifier "$identifier" "$@" "$file"
  fi
}

# From the inside out: every program and library, then the app, which covers its main program.
# Only the main program gets an entitlement, the microphone for dictation: under the hardened
# runtime macOS refuses it without asking the user. No other program is proven to need one.
sign() {
  local app="$1" main file name
  main="$app/Contents/MacOS/$(plutil -extract CFBundleExecutable raw "$app/Contents/Info.plist")"
  prepare_keychain
  while IFS= read -r -d '' file; do
    [[ "$file" != "$main" ]] || continue
    if file --brief "$file" | grep '^Mach-O' >/dev/null; then
      name="$(basename "$file")"
      sign_one "$file" "$APP_ID.${name%.dylib}"
    fi
  done < <(find "$app/Contents" -type f -print0)
  sign_one "$app" "$APP_ID" --entitlements "$ENTITLEMENTS"
}

notarize() {
  local file="$1" upload="$1" answer id
  [[ "$PLAN" == notarized ]] || return 0
  if [[ -d "$file" ]]; then
    upload="$WORK/notarize.zip"
    ditto -c -k --keepParent "$file" "$upload"
  fi
  # A refusal ends with 0, a broken connection does not; both leave an answer to look at.
  answer="$(xcrun notarytool submit "$upload" --keychain-profile "$PROFILE" --keychain "$KEYCHAIN" \
    --wait --timeout 40m --output-format json)" || true
  echo "$answer"
  if [[ "$(plutil -extract status raw - <<<"$answer" 2>/dev/null)" != Accepted ]]; then
    if id="$(plutil -extract id raw - <<<"$answer" 2>/dev/null)"; then
      xcrun notarytool log "$id" --keychain-profile "$PROFILE" --keychain "$KEYCHAIN" || true
    fi
    fail "Apple did not notarize $(basename "$file")"
  fi
  xcrun stapler staple "$file"
}

need() {
  grep -Eq "$1" <<<"$DETAILS" || fail "$NAME: $2"
}

# Looks at the finished file, not at what the signing step reported.
check() {
  local app="$1" file main entitlements
  NAME="$(basename "$app")"
  codesign --verify --deep --strict --verbose=2 "$app"
  main="$app/Contents/MacOS/$(plutil -extract CFBundleExecutable raw "$app/Contents/Info.plist")"
  while IFS= read -r -d '' file; do
    file --brief "$file" | grep '^Mach-O' >/dev/null || continue
    NAME="$(basename "$file")"
    DETAILS="$(codesign --display --verbose=2 "$file" 2>&1)"
    if [[ "$file" == "$main" ]]; then
      need "^Identifier=${APP_ID//./\\.}\$" "the identifier is not $APP_ID"
    else
      need "^Identifier=${APP_ID//./\\.}\\..+" "a program inside the app needs its own identifier"
    fi
    if [[ "$PLAN" == ad-hoc ]]; then
      need '^Signature=adhoc$' 'the plan is an ad-hoc signature'
    else
      need '^Authority=Developer ID Application: ' 'not signed with a Developer ID'
      need "^TeamIdentifier=$TEAM\$" "not signed by team $TEAM"
      need '^CodeDirectory .*flags=0x[0-9a-f]+\([^)]*runtime' 'the hardened runtime is off'
      need '^Timestamp=' 'the signature has no timestamp'
    fi
    entitlements="$(codesign --display --entitlements - --xml "$file" 2>/dev/null | tr -d '[:space:]')"
    if [[ "$file" == "$main" && "$PLAN" != ad-hoc ]]; then
      [[ "$entitlements" == *"<dict><key>com.apple.security.device.audio-input</key><true/></dict></plist>" ]] \
        || fail "$NAME: the microphone must be its only entitlement"
    else
      [[ -z "$entitlements" ]] || fail "$NAME: it must have no entitlement"
    fi
  done < <(find "$app/Contents" -type f -print0)
  if [[ "$PLAN" == notarized ]]; then
    xcrun stapler validate "$app"
    spctl --assess --type execute --verbose=4 "$app"
  fi
  echo "$(basename "$app"): the signature is $PLAN, as planned"
}

# Both files hold the same finished app; nothing inside it changes any more.
pack() {
  local app="$1" version="$2" arch="$3" folder="$4" name image stage try
  name="$folder/ALP-$version-macos-$arch"
  mkdir -p "$folder"
  # Without COPYFILE_DISABLE tar adds hidden ._ files, which SoluxHub refuses.
  COPYFILE_DISABLE=1 tar -czf "$name.app.tar.gz" -C "$(dirname "$app")" "$(basename "$app")"

  image="$name.dmg"
  stage="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/alp-dmg.XXXXXX")"
  ditto "$app" "$stage/$(basename "$app")"
  ln -s /Applications "$stage/Applications"
  # hdiutil sometimes finds its own volume busy.
  for try in 1 2 3 4; do
    if hdiutil create -quiet -volname ALP -srcfolder "$stage" -fs HFS+ -format UDZO -ov "$image"; then break; fi
    [[ $try -lt 4 ]] || fail "hdiutil could not create $(basename "$image")"
    sleep $((try * 5))
  done
  rm -rf "$stage"
  if [[ "$PLAN" == ad-hoc ]]; then
    codesign --force --sign - --identifier "$APP_ID.dmg" "$image"
  else
    [[ -n "${IDENTITY:-}" ]] || IDENTITY="$(security find-identity -v -p codesigning "$KEYCHAIN" | awk '/"Developer ID Application: /{print $2}')"
    codesign --force --sign "$IDENTITY" --keychain "$KEYCHAIN" --timestamp --identifier "$APP_ID.dmg" "$image"
  fi
  notarize "$image"
  codesign --verify --strict --verbose=2 "$image"
  if [[ "$PLAN" == notarized ]]; then
    xcrun stapler validate "$image"
    spctl --assess --type open --context context:primary-signature --verbose=4 "$image"
  fi
}

strength() {
  case "$1" in notarized) echo 3 ;; developer-id) echo 2 ;; ad-hoc) echo 1 ;; *) echo 0 ;; esac
}

# How the app of an earlier release is signed.
measure() {
  local app="$1" details
  codesign --verify --deep --strict "$app" 2>/dev/null || { echo none; return; }
  details="$(codesign --display --verbose=2 "$app" 2>&1)"
  if ! grep -q '^Authority=Developer ID Application: ' <<<"$details"; then
    echo ad-hoc
  elif xcrun stapler validate "$app" >/dev/null 2>&1; then
    echo notarized
  else
    echo developer-id
  fi
}

compare() {
  local arch="$1" previous tag file folder app before
  previous="$(python3 "$(dirname "$0")/releases.py" mac-app "$arch")"
  if [[ -z "$previous" ]]; then
    echo "No stable release has a Mac app for $arch; there is nothing to compare"
    return
  fi
  read -r tag file <<<"$previous"
  folder="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/alp-previous.XXXXXX")"
  gh release download "$tag" --repo "$GITHUB_REPOSITORY" --pattern "$file" --dir "$folder"
  if [[ "$file" == *.dmg ]]; then
    hdiutil attach -quiet -nobrowse -readonly -mountpoint "$folder/image" "$folder/$file"
    app="$(find "$folder/image" -maxdepth 1 -name '*.app' | head -n 1)"
    before="$(measure "$app")"
    hdiutil detach -quiet "$folder/image"
  else
    tar -xzf "$folder/$file" -C "$folder"
    app="$(find "$folder" -maxdepth 1 -name '*.app' | head -n 1)"
    before="$(measure "$app")"
  fi
  rm -rf "$folder"
  echo "$tag is signed: $before. This release: $PLAN"
  [[ "$(strength "$PLAN")" -ge "$(strength "$before")" ]] \
    || fail "This release would be signed more weakly ($PLAN) than $tag ($before), and SoluxHub would refuse it as an update"
}

command="${1:-}"
[[ $# -eq 0 ]] || shift
case "$command" in
  login)
    prepare_keychain
    cleanup
    ;;
  compare) compare "$1" ;;
  sign) sign "$1" ;;
  notarize) notarize "$1" ;;
  check) check "$1" ;;
  pack) pack "$1" "$2" "$3" "$4" ;;
  cleanup) cleanup ;;
  *)
    sed -n '2,10p' "$0" >&2
    exit 2
    ;;
esac
