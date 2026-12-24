#!/usr/bin/env bash
# Builds the AppImage from the compiled desktop app, on Ubuntu 24.04 (glibc 2.39).
#   linux.sh tools ARCH                      put the pinned AppImage tools where Tauri looks
#   linux.sh bundle ARCH CONFIG OUTPUT       bundle with Tauri, add the fallbacks, pack
# ARCH is x86_64 or aarch64, CONFIG the output of tauri_config.py. No part needs FUSE.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/tauri"
RUNTIME_VERSION=20251108
export APPIMAGE_EXTRACT_AND_RUN=1

runtime() { echo "$CACHE/runtime-$1-$RUNTIME_VERSION"; }
packer() { echo "$CACHE/linuxdeploy-plugin-appimage-$1/linuxdeploy-plugin-appimage.AppImage"; }

fetch() {
  local url="$1" sha256="$2" file="$3"
  mkdir -p "$(dirname "$file")"
  curl --fail --silent --show-error --location --retry 3 --output "$file.part" "$url"
  echo "$sha256  $file.part" | sha256sum --check --quiet
  chmod +x "$file.part"
  mv "$file.part" "$file"
}

# Tauri takes these files from its cache and downloads, without a checksum, only what is
# missing there. The packer would fetch the newest runtime; it gets this one instead.
tools() {
  local arch="$1" apprun deploy plugin static
  local tauri=https://github.com/tauri-apps/binary-releases/releases/download
  case "$arch" in
    x86_64)
      apprun=f30140a43a0a59e46db21bdefdf749b9e9f2c6946e92afabbacf98b8ae73fb4f
      deploy=36a2d7e274d12e1050d0e9ecfe11d339ed54720b2bec464c286d53f8b07f5c62
      plugin=992d502a248e14ab185448ddf6f6e7d25558cb84d4623c354c3af350c25fccb3
      static=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
      ;;
    aarch64)
      apprun=072f17c0895a85c490282fe5395c5007e5fc75da727e553b3b8fb680feb11578
      deploy=556ab80baa98e600aa80f0dcedfb70bca0e1ce7e9f147fb345be3fcc3e91b2b1
      plugin=83c292149274965a865dcd44c135cfca8ba28c6b7de3eb628d4b8b5f248af17c
      static=00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444
      ;;
    *) echo "::error::unknown architecture $arch"; exit 1 ;;
  esac
  fetch "$tauri/apprun-old/AppRun-$arch" "$apprun" "$CACHE/AppRun-$arch"
  fetch "$tauri/linuxdeploy-07333c6/linuxdeploy-$arch.AppImage" "$deploy" \
    "$CACHE/linuxdeploy-07333c6-$arch/linuxdeploy-07333c6-$arch.AppImage"
  fetch "https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/1-alpha-20250213-1/linuxdeploy-plugin-appimage-$arch.AppImage" \
    "$plugin" "$(packer "$arch")"
  fetch "https://github.com/AppImage/type2-runtime/releases/download/$RUNTIME_VERSION/runtime-$arch" \
    "$static" "$(runtime "$arch")"
}

# What the program loads from the build system: "name path" for every library outside the
# folder, once.
outside() {
  local appdir="$1" file head
  find "$appdir" -type f -print0 | while IFS= read -r -d '' file; do
    IFS= read -r -N 4 head <"$file" 2>/dev/null || true
    [[ "$head" == $'\x7fELF' ]] || continue
    LD_LIBRARY_PATH="$appdir/usr/lib" ldd "$file" 2>/dev/null || true
  done | awk -v appdir="$appdir/" '$2 == "=>" && $3 ~ /^\// && index($3, appdir) != 1 {print $1, $3}' | sort -u
}

# linuxdeploy leaves out libraries that most desktops have, because the graphics driver of the
# system may need its own, newer copy of them. A system without them could not start the app.
# So each one goes into a folder of its own, and AppRun uses it only where the system has none.
# GTK also needs the MIME database to recognise its own icons, and ends without one.
add_fallbacks() {
  local appdir="$1" name path
  # Never inside: glibc and the graphics driver. libGL, libEGL and the like are not the driver:
  # they belong to libglvnd, which finds the driver of the system.
  local system='^(ld-linux.*|lib(c|m|dl|rt|pthread|resolv|util|anl|mvec|nss_[a-z]+|gbm|drm_[a-z]+|glapi|(EGL|GLX)_[a-z]+))\.so'
  while read -r name path; do
    [[ ! "$name" =~ $system ]] || continue
    install -D -m 644 "$(readlink -f "$path")" "$appdir/usr/fallback/$name/$name"
    echo "added for systems without it: $name"
  done < <(
    outside "$appdir"
    # libepoxy opens it while the app runs, so no program names it.
    echo "libGLESv2.so.2 /usr/lib/$(uname -m)-linux-gnu/libGLESv2.so.2"
  )
  install -D -m 644 /usr/share/mime/mime.cache "$appdir/usr/fallback-data/mime/mime.cache"
  cat >"$appdir/apprun-hooks/fallbacks.sh" <<'END'
# Written by scripts/release/linux.sh. usr/fallback has one folder for each library that comes
# from the system where the system has it. The value never stays empty, because an empty part
# of LD_LIBRARY_PATH means the current folder.
LD_LIBRARY_PATH="${LD_LIBRARY_PATH:-$this_dir/usr/lib}"
arch="$(uname -m)"
for fallback in "$this_dir"/usr/fallback/*; do
  for folder in /usr/lib64 /lib64 "/usr/lib/$arch-linux-gnu" "/lib/$arch-linux-gnu"; do
    if [ -e "$folder/${fallback##*/}" ]; then continue 2; fi
  done
  LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$fallback"
done
# The last place, so that the MIME database of the system wins.
XDG_DATA_DIRS="${XDG_DATA_DIRS:-/usr/local/share:/usr/share}:$this_dir/usr/fallback-data"
export LD_LIBRARY_PATH XDG_DATA_DIRS
unset arch fallback folder
END
  # AppRun names every hook it sources, the last one right before it starts the program.
  sed -i 's|^exec |source "$this_dir"/apprun-hooks/"fallbacks.sh"\n\nexec |' "$appdir/AppRun"
  grep -q fallbacks.sh "$appdir/AppRun"
}

bundle() {
  local arch="$1" config="$2" output="$3" triple="$1-unknown-linux-gnu" folder
  LDAI_RUNTIME_FILE="$(runtime "$arch")"
  export LDAI_RUNTIME_FILE
  (cd "$ROOT/frontend" && npx tauri bundle --bundles appimage --target "$triple" --config "$config")
  folder="$ROOT/frontend/src-tauri/target/$triple/release/bundle/appimage"
  add_fallbacks "$folder/ALP.AppDir"
  mkdir -p "$(dirname "$output")"
  LDAI_OUTPUT="$output" "$(packer "$arch")" --appdir "$folder/ALP.AppDir"
  chmod +x "$output"
}

command="${1:-}"
[[ $# -eq 0 ]] || shift
case "$command" in
  tools) tools "$1" ;;
  bundle) bundle "$1" "$(realpath "$2")" "$(realpath -m "$3")" ;;
  *)
    sed -n '2,6p' "$0" >&2
    exit 2
    ;;
esac
