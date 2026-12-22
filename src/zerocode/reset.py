"""Hard reset: put ZeroCode back to how it was when first installed."""

from __future__ import annotations

import logging
from pathlib import Path

from .paths import data_dir
from .providers import Registry
from .tools import github

# Only files ZeroCode itself keeps. The data folder can be set by the user
# (ZEROCODE_HOME), so its contents are never removed wholesale.
FILES = ("models-catalog*", "logs/zerocode.log*", "tmp/pick-*")


def hard_reset(registry: Registry) -> None:
    """Erase settings, chats, project list, providers and keys.

    Project folders and the files in them are not touched.
    """
    directory = data_dir()
    registry.store.reset()
    registry.secrets.clear()
    for handler in logging.getLogger("zerocode").handlers:
        handler.close()  # it reopens with the next record
    for pattern in FILES:
        for path in directory.glob(pattern):
            if path.is_file() or path.is_symlink():
                path.unlink(missing_ok=True)
    github.clean_login_folder(directory)
    # A global AGENTS.md is the user's own file; it is only ZeroCode's to delete in the default folder.
    if directory == Path.home() / ".zerocode":
        (directory / "AGENTS.md").unlink(missing_ok=True)
    registry.catalog.forget()
