#!/usr/bin/env bash
# Install ZeroCode inside Termux (also works on ordinary Linux).
set -eu
cd "$(dirname "$0")"

if [ -n "${TERMUX_VERSION:-}" ] || case "${PREFIX:-}" in *com.termux*) true ;; *) false ;; esac; then
    echo "Installing Termux packages..."
    pkg install -y python git
    pip install .
else
    # Elsewhere, keep the system Python untouched.
    python3 -m venv "$HOME/.local/share/zerocode-venv"
    "$HOME/.local/share/zerocode-venv/bin/pip" install .
    mkdir -p "$HOME/.local/bin"
    ln -sf "$HOME/.local/share/zerocode-venv/bin/zerocode" "$HOME/.local/bin/zerocode"
    echo "Make sure $HOME/.local/bin is on your PATH."
fi
echo
echo "Done. Run: zerocode    (or: zerocode ~/Projects/my-app)"
