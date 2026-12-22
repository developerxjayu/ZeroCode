"""Locations of ZeroCode's private data.

Everything lives under ``~/.zerocode`` (override with ``ZEROCODE_HOME``). On
Termux ``$HOME`` is inside the app's private storage, so other Android apps
cannot read it.
"""

from __future__ import annotations

import os
from pathlib import Path


def data_dir() -> Path:
    override = os.environ.get("ZEROCODE_HOME")
    path = Path(override).expanduser() if override else Path.home() / ".zerocode"
    path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def is_termux() -> bool:
    prefix = os.environ.get("PREFIX", "")
    return "com.termux" in prefix or "TERMUX_VERSION" in os.environ


def within(path: Path, root: Path) -> bool:
    """True when ``path`` is ``root`` or inside it, after resolving symlinks."""
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(root))
        return True
    except ValueError:
        return False
