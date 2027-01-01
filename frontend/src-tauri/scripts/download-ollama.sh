#!/usr/bin/env bash
#
# Download the Ollama binary for the target platform and place it
# in the Tauri binaries/ directory so it can be bundled as an
# externalBin sidecar.
#
# Usage:
#   ./download-ollama.sh                  # auto-detect current platform
#   ./download-ollama.sh aarch64-apple-darwin
#   ./download-ollama.sh x86_64-unknown-linux-gnu
#   ./download-ollama.sh aarch64-pc-windows-msvc
#
# Ollama distributes platform binaries as archives (.tgz / .tar.zst).
# This script downloads, extracts the `ollama` CLI binary, renames it
# to the Tauri target-triple convention, and places it under
# frontend/src-tauri/binaries/.

set -euo pipefail

BINARIES_DIR="$(cd "$(dirname "$0")/../binaries" 2>/dev/null && pwd || echo "$(dirname "$0")/../binaries")"
mkdir -p "$BINARIES_DIR"

# Determine target triple
if [ "${1:-}" != "" ]; then
    TARGET="$1"
else
    ARCH="$(uname -m)"
    OS="$(uname -s)"
    case "$OS" in
        Darwin)
            case "$ARCH" in
                arm64)  TARGET="aarch64-apple-darwin" ;;
                x86_64) TARGET="x86_64-apple-darwin" ;;
                *)      echo "Unsupported arch: $ARCH"; exit 1 ;;
            esac
            ;;
        Linux)
            case "$ARCH" in
                x86_64)  TARGET="x86_64-unknown-linux-gnu" ;;
                aarch64) TARGET="aarch64-unknown-linux-gnu" ;;
                *)       echo "Unsupported arch: $ARCH"; exit 1 ;;
            esac
            ;;
        MINGW*|MSYS*|CYGWIN*|Windows_NT)
            # Git Bash can report x86_64 when running under emulation on ARM.
            case "${PROCESSOR_ARCHITEW6432:-${PROCESSOR_ARCHITECTURE:-$ARCH}}" in
                ARM64|arm64|aarch64) TARGET="aarch64-pc-windows-msvc" ;;
                AMD64|amd64|x86_64) TARGET="x86_64-pc-windows-msvc" ;;
                *) echo "Unsupported Windows arch: $ARCH"; exit 1 ;;
            esac
            ;;
        *)
            echo "Unsupported OS: $OS"; exit 1 ;;
    esac
fi

echo "Target triple: $TARGET"

# Tauri externalBin naming: <name>-<target-triple>[.exe]
SUFFIX=""
case "$TARGET" in
    *windows*) SUFFIX=".exe" ;;
esac
OUT_FILE="$BINARIES_DIR/ollama-${TARGET}${SUFFIX}"
RUNTIME_DIR="$BINARIES_DIR/ollama-runtime-${TARGET}"

# ARM64 inference also needs the archive's DLLs and lib/ollama runners.
if [ -f "$OUT_FILE" ] && { [ "$TARGET" != "aarch64-pc-windows-msvc" ] || [ -d "$RUNTIME_DIR/lib/ollama" ]; }; then
    echo "Already exists: $OUT_FILE"
    echo "Delete it first to re-download."
    exit 0
fi

# Pinned release and the SHA-256 of each asset. Bump them together, with the
# digests from the release's sha256sum.txt.
OLLAMA_VERSION="0.40.26"
RELEASE_URL="https://github.com/ollama/ollama/releases/download/v${OLLAMA_VERSION}"

# Map target triple to Ollama release asset

case "$TARGET" in
    *apple-darwin)
        ASSET_URL="${RELEASE_URL}/ollama-darwin.tgz"
        ASSET_SHA256="9398294c675959cbe0e01aa87682dc01efd36a38d307eaa7ce1ba4bae040ab3c"
        ARCHIVE_TYPE="tgz"
        ;;
    x86_64-unknown-linux-gnu)
        ASSET_URL="${RELEASE_URL}/ollama-linux-amd64.tar.zst"
        ASSET_SHA256="af4d3fd9162092b20626fcf1c28903d45fffe4b32a58a10343121467122a802d"
        ARCHIVE_TYPE="zst"
        ;;
    aarch64-unknown-linux-gnu)
        ASSET_URL="${RELEASE_URL}/ollama-linux-arm64.tar.zst"
        ASSET_SHA256="9be76f2e6c315b9d60b4a4bdcf6620e91bb742ab238f0daffb71a4c8e110aaaa"
        ARCHIVE_TYPE="zst"
        ;;
    x86_64-pc-windows-msvc)
        ASSET_URL="${RELEASE_URL}/ollama-windows-amd64.zip"
        ASSET_SHA256="29af00634c3e9122d0c48bc4973b96b5a1fd62ce359b0a25043c36c522bfc891"
        ARCHIVE_TYPE="zip"
        ;;
    aarch64-pc-windows-msvc)
        ASSET_URL="${RELEASE_URL}/ollama-windows-arm64.zip"
        ASSET_SHA256="fe1fd4d173883f2f4cc2dee2b33df05412afdc7ca4635690a3048aaa67687984"
        ARCHIVE_TYPE="zip"
        ;;
    *)
        echo "No Ollama binary mapping for target: $TARGET"
        exit 1
        ;;
esac

OLLAMA_TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$OLLAMA_TMP_DIR"' EXIT

echo "Downloading: $ASSET_URL"
ARCHIVE_FILE="$OLLAMA_TMP_DIR/ollama-archive"
curl -fSL --progress-bar "$ASSET_URL" -o "$ARCHIVE_FILE"

# macOS ships shasum, Linux and Git Bash ship sha256sum.
if command -v sha256sum &>/dev/null; then
    ACTUAL_SHA256="$(sha256sum < "$ARCHIVE_FILE")"
else
    ACTUAL_SHA256="$(shasum -a 256 < "$ARCHIVE_FILE")"
fi
ACTUAL_SHA256="${ACTUAL_SHA256%% *}"
if [ "$ACTUAL_SHA256" != "$ASSET_SHA256" ]; then
    echo "Checksum mismatch for $ASSET_URL" >&2
    echo "  expected $ASSET_SHA256" >&2
    echo "  got      $ACTUAL_SHA256" >&2
    exit 1
fi

echo "Extracting..."
case "$ARCHIVE_TYPE" in
    tgz)
        tar xzf "$ARCHIVE_FILE" -C "$OLLAMA_TMP_DIR"
        ;;
    zst)
        if command -v zstd &>/dev/null; then
            zstd -d "$ARCHIVE_FILE" -o "$OLLAMA_TMP_DIR/ollama.tar" --quiet
            tar xf "$OLLAMA_TMP_DIR/ollama.tar" -C "$OLLAMA_TMP_DIR"
        else
            echo "zstd not found. Install with: brew install zstd (macOS) or apt install zstd (Linux)"
            exit 1
        fi
        ;;
    zip)
        # Git Bash has no unzip, and its tar cannot read ZIP files.
        if command -v python &>/dev/null; then
            python -m zipfile -e "$ARCHIVE_FILE" "$OLLAMA_TMP_DIR"
        else
            echo "python not found. Install Python 3.13 or newer"
            exit 1
        fi
        ;;
esac

# Find the ollama binary in the extracted contents
OLLAMA_BIN=""
for candidate in "$OLLAMA_TMP_DIR/bin/ollama" "$OLLAMA_TMP_DIR/ollama" "$OLLAMA_TMP_DIR/ollama.exe"; do
    if [ -f "$candidate" ]; then
        OLLAMA_BIN="$candidate"
        break
    fi
done

if [ -z "$OLLAMA_BIN" ]; then
    echo "Could not find ollama binary in archive. Contents:"
    find "$OLLAMA_TMP_DIR" -type f | head -20
    exit 1
fi

# Ollama's darwin binary holds both architectures. The app is built for one, and so is
# everything inside it.
case "$TARGET" in
    aarch64-apple-darwin) lipo "$OLLAMA_BIN" -thin arm64 -output "$OLLAMA_BIN" ;;
    x86_64-apple-darwin) lipo "$OLLAMA_BIN" -thin x86_64 -output "$OLLAMA_BIN" ;;
esac

if [ "$TARGET" = "aarch64-pc-windows-msvc" ]; then
    if [ ! -d "$OLLAMA_TMP_DIR/lib/ollama" ]; then
        echo "Windows Ollama archive is missing its lib/ollama inference runtime"
        exit 1
    fi
    # Preserve the release layout beside the renamed sidecar. The release
    # config maps this directory beside the installed ollama.exe.
    rm -rf "$RUNTIME_DIR"
    mkdir -p "$RUNTIME_DIR"
    for resource in "$OLLAMA_TMP_DIR"/*; do
        case "$(basename "$resource")" in
            ollama.exe|ollama-archive) continue ;;
        esac
        cp -R "$resource" "$RUNTIME_DIR/"
    done
fi

cp "$OLLAMA_BIN" "$OUT_FILE"
chmod +x "$OUT_FILE"

echo "Saved to: $OUT_FILE"
ls -lh "$OUT_FILE"
echo "Done."
