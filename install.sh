#!/usr/bin/env bash
# Install ZeroCode inside Termux (also works on ordinary Linux).
#   bash install.sh               normal install
#   bash install.sh --with-ddgs   Termux: also build the DuckDuckGo search library
set -eu
cd "$(dirname "$0")"

with_ddgs=0
for arg in "$@"; do
    case "$arg" in
        --with-ddgs) with_ddgs=1 ;;
        *) echo "Unknown option: $arg" >&2; exit 2 ;;
    esac
done

if [ -n "${TERMUX_VERSION:-}" ] || case "${PREFIX:-}" in *com.termux*) true ;; *) false ;; esac; then
    echo "Installing Termux packages..."
    pkg install -y python git
    pip install .
    if [ "$with_ddgs" = 1 ]; then
        # The library has a part written in Rust with no Android build, so it is
        # compiled here. This downloads a toolchain and takes a while.
        echo "Building the DuckDuckGo search library..."
        ANDROID_API_LEVEL="${ANDROID_API_LEVEL:-$(getprop ro.build.version.sdk 2>/dev/null || true)}"
        export ANDROID_API_LEVEL="${ANDROID_API_LEVEL:-24}"
        if pkg install -y rust binutils python-lxml && pip install 'ddgs>=9'; then
            echo "DuckDuckGo library installed."
        else
            echo "The library could not be built. The built-in DuckDuckGo search is used instead."
        fi
    fi
else
    # Elsewhere, keep the system Python untouched.
    python3 -m venv "$HOME/.local/share/zerocode-venv"
    "$HOME/.local/share/zerocode-venv/bin/pip" install '.[search]' ||
        "$HOME/.local/share/zerocode-venv/bin/pip" install .
    mkdir -p "$HOME/.local/bin"
    ln -sf "$HOME/.local/share/zerocode-venv/bin/zerocode" "$HOME/.local/bin/zerocode"
    echo "Make sure $HOME/.local/bin is on your PATH."
fi
echo
echo "Done. Run: zerocode    (or: zerocode ~/Projects/my-app)"
