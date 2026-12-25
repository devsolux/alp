#!/usr/bin/env bash
# Starts a finished AppImage in containers of current distributions, looks for its window, asks
# it to end and expects a clean exit.
#   start-linux.sh APPIMAGE
# The containers get the graphics driver, fonts and D-Bus of their distribution, which every
# desktop has, and nothing else: no GTK, no WebKit, no FUSE. On Debian the driver comes without
# libGL, libEGL and libGLESv2, so the copies in the AppImage are used there. The display is in another
# container, so its libraries do not hide one that is missing in the AppImage.
set -euo pipefail

appimage="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
NAME="alp-start-$$"

DEBIAN="debian:13@sha256:db311a288aef4e4e0a3c2c1de9a948150774c7a16ac449fc117c899faff8902c"
FEDORA="fedora:45@sha256:a7d72ba2745b100a3351087472e5ee7b2450af7cf331e7673007e3817612839c"
ALMA="almalinux:10@sha256:ccf217024b3d5e268cc208d1edb384a1edee6359370cf6ea1ecbc42254e57375"

APT='apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends'
DNF='dnf install -y -q --setopt=install_weak_deps=False'
MESA_DEB='libegl-mesa0 libgbm1 libgl1-mesa-dri libglx-mesa0 fonts-dejavu-core dbus-daemon'
# util-linux has su, which the Fedora and AlmaLinux images leave out.
MESA_RPM='mesa-dri-drivers mesa-libEGL mesa-libGL mesa-libgbm dejavu-sans-fonts dbus-daemon util-linux'

logs="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/alp-start.XXXXXX")"
finish() {
  docker rm --force "$NAME-display" "$NAME-debian" "$NAME-fedora" "$NAME-almalinux" >/dev/null 2>&1 || true
  docker volume rm "$NAME" >/dev/null 2>&1 || true
  rm -rf "$logs"
}
trap finish EXIT

# One virtual display for each distribution, so that their windows do not mix. The display
# container writes the window whose class is the application ID into the folder that all
# containers share.
# shellcheck disable=SC2016  # expanded inside the container
display='
chmod 1777 /tmp/.X11-unix
for d in 1 2 3; do Xvfb ":$d" -ac -screen 0 1280x800x24 & done
while sleep 1; do
  for d in 1 2 3; do
    xwininfo -display ":$d" -root -tree >"/tmp/.X11-unix/window$d.all" 2>/dev/null || continue
    if grep -F "(\"com.devsolux.alp\" " "/tmp/.X11-unix/window$d.all" >"/tmp/window$d"; then
      cp "/tmp/window$d" "/tmp/.X11-unix/window$d"
    fi
  done
done
'

# Runs inside each distribution, as root; the app runs as an ordinary user.
# shellcheck disable=SC2016  # expanded inside the container
inside='
set -euo pipefail
# Waits up to $1 seconds until a file exists that is not empty.
wait_for() {
  for _ in $(seq "$1"); do
    if [ -s "$2" ] || [ -S "$2" ]; then return 0; fi
    if [ "$2" != "$status" ] && [ -s "$status" ]; then return 1; fi
    sleep 1
  done
  return 1
}
# The program is named after the application ID; Linux keeps 15 characters of a name here.
app() {
  for process in /proc/[0-9]*; do
    if [ "$(cat "$process/comm" 2>/dev/null)" = com.devsolux.al ]; then echo "${process#/proc/}"; return; fi
  done
}
# Whether process $1 has a handler of its own for SIGTERM (15), so that it can end cleanly.
handles_term() {
  local handled
  handled="$(sed -n "s/^SigCgt:[[:space:]]*//p" "/proc/$1/status")"
  (((0x${handled:-0} >> 14) & 1))
}
status=/home/tester/status
window="/tmp/.X11-unix/window${DISPLAY#:}"
useradd --create-home tester
wait_for 600 "/tmp/.X11-unix/X${DISPLAY#:}" || { echo "there is no display"; exit 1; }
cat >/tmp/start.sh <<"END"
cd "$HOME"
code=0
dbus-run-session -- /ALP.AppImage --appimage-extract-and-run || code=$?
echo "$code" >"$HOME/status"
END
su tester -c "DISPLAY=$DISPLAY bash /tmp/start.sh" &
if ! wait_for 600 "$window"; then
  echo "no window with the application ID; exit code of ALP: $(cat "$status" 2>/dev/null || echo still running)"
  echo "all windows:"
  cat "$window.all" 2>/dev/null || true
  exit 1
fi
for _ in $(seq 60); do
  process="$(app)"
  [ -n "$process" ] || { echo "ALP ended right after its start"; exit 1; }
  if handles_term "$process"; then break; fi
  sleep 1
done
sleep 5
kill -TERM "$process" || { echo "ALP ended right after its start"; exit 1; }
wait_for 60 "$status" || { echo "ALP did not end within 60 seconds"; exit 1; }
[ "$(cat "$status")" = 0 ] || { echo "ALP ended with $(cat "$status")"; exit 1; }
echo "started and ended cleanly; window:$(head -n 1 "$window")"
'

try() {
  local distribution="$1" image="$2" install="$3" display="$4"
  if docker run --rm --init --name "$NAME-$distribution" --volume "$NAME:/tmp/.X11-unix" \
    --volume "$appimage:/ALP.AppImage:ro" --env "DISPLAY=:$display" "$image" bash -c \
    "{ $install; } >/tmp/install.log 2>&1 || { cat /tmp/install.log; exit 1; }; $inside" \
    >"$logs/$distribution" 2>&1; then
    echo "$distribution: $(tail -n 1 "$logs/$distribution")"
  else
    tail -40 "$logs/$distribution"
    echo "::error::the AppImage does not start and end cleanly on $distribution"
    return 1
  fi
}

chmod +x "$appimage"
docker volume create "$NAME" >/dev/null
docker run --detach --init --name "$NAME-display" --volume "$NAME:/tmp/.X11-unix" "$DEBIAN" \
  bash -c "$APT xvfb x11-utils && $display" >/dev/null

try debian "$DEBIAN" "$APT $MESA_DEB" 1 & debian=$!
try fedora "$FEDORA" "$DNF $MESA_RPM" 2 & fedora=$!
try almalinux "$ALMA" "$DNF $MESA_RPM" 3 & almalinux=$!
status=0
wait $debian || status=1
wait $fedora || status=1
wait $almalinux || status=1
exit $status
