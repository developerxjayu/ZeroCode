"""Command-line entry point."""

from __future__ import annotations

import argparse
import logging
import platform
import shutil
import sqlite3
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .paths import data_dir, is_termux
from .secrets import Secrets
from .storage import Store, StorageError


class RedactingFormatter(logging.Formatter):
    def __init__(self, secrets: Secrets):
        super().__init__("%(asctime)s %(levelname)s %(message)s")
        self.secrets = secrets

    def format(self, record: logging.LogRecord) -> str:
        return self.secrets.redact(super().format(record))


def setup_logging(directory: Path, secrets: Secrets) -> None:
    folder = directory / "logs"
    folder.mkdir(exist_ok=True)
    handler = RotatingFileHandler(folder / "zerocode.log", maxBytes=500_000, backupCount=2,
                                  encoding="utf-8")
    handler.setFormatter(RedactingFormatter(secrets))
    logger = logging.getLogger("zerocode")
    logger.handlers = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False


def doctor() -> int:
    """Print what matters when something does not work on a phone."""
    import textual

    size = shutil.get_terminal_size()
    print(f"ZeroCode {__version__}")
    print(f"Python {platform.python_version()} on {platform.system()} {platform.machine()}")
    print(f"Termux: {'yes' if is_termux() else 'no'}")
    print(f"Terminal: {size.columns}x{size.lines}")
    print(f"Textual {textual.__version__}, SQLite {sqlite3.sqlite_version}")
    print(f"Data folder: {data_dir()}")
    from .tools import web
    print(f"DuckDuckGo search: {'ddgs library' if web.library() else 'built-in (ddgs not installed)'}")
    for tool in ("bash", "git", "rg"):
        print(f"{tool}: {shutil.which(tool) or 'not found'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zerocode", description="A coding agent for your terminal.")
    parser.add_argument("directory", nargs="?", help="project folder (default: current folder)")
    parser.add_argument("--no-mouse", action="store_true", help="disable touch/mouse reporting")
    parser.add_argument("--doctor", action="store_true", help="print diagnostic information")
    parser.add_argument("--version", action="version", version=f"zerocode {__version__}")
    args = parser.parse_args(argv)
    if args.doctor:
        return doctor()
    workdir = Path(args.directory or ".").expanduser()
    if not workdir.is_dir():
        print(f"zerocode: not a folder: {workdir}", file=sys.stderr)
        return 2

    from .ui.app import ZeroCodeApp

    try:
        directory = data_dir()
        secrets = Secrets(directory)
        setup_logging(directory, secrets)
        store = Store(directory)
        mouse = store.load_settings().mouse and not args.no_mouse
        app = ZeroCodeApp(workdir, store=store, secrets=secrets)
    except (StorageError, OSError) as error:
        print(f"zerocode: {error}", file=sys.stderr)
        return 1
    app.run(mouse=mouse)
    return app.return_code or 0


if __name__ == "__main__":
    sys.exit(main())
