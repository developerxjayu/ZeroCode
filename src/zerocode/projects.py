"""Project creation, safe deletion, and the file operations behind the UI."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from pathlib import Path

from .paths import data_dir, within
from .storage import Project, Store

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
MAX_EDIT_BYTES = 1_000_000


class ProjectError(ValueError):
    pass


def validate_name(name: str) -> str:
    name = name.strip()
    if not NAME_RE.match(name) or name.endswith((".", " ")):
        raise ProjectError(
            "Use 1-64 letters, digits, spaces, dots, dashes or underscores, starting with a letter or digit.")
    return name


def create_project(store: Store, workspace: str, name: str, description: str = "") -> Project:
    name = validate_name(name)
    if any(p.name.lower() == name.lower() for p in store.projects()):
        raise ProjectError(f"A project named “{name}” already exists.")
    root = Path(workspace).expanduser()
    target = root / name
    if within(target, data_dir()):
        raise ProjectError("The workspace cannot be inside ZeroCode's private data folder.")
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise ProjectError(f"{target} already exists and is not a folder.")
    try:
        adopted = target.exists() and any(target.iterdir())
        target.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ProjectError(f"Could not create {target}: {error.strerror}") from error
    return store.add_project(name, description.strip(), str(target.resolve()), adopted)


def deletable_reason(store: Store, project: Project, workspace: str) -> str | None:
    """Why a project's files must not be removed, or None when removal is safe."""
    path = Path(project.path)
    root = Path(workspace).expanduser()
    if not path.exists():
        return "The folder no longer exists."
    if path.is_symlink():
        return "The project folder is a symlink."
    if project.adopted:
        return "The folder already had files before it became a project."
    real = Path(os.path.realpath(path))
    if real.parent != Path(os.path.realpath(root)):
        return "The folder is not directly inside the workspace."
    if within(Path.home(), real) or within(data_dir(), real):
        return "The folder contains your home or ZeroCode's data."
    for other in store.projects():
        if other.id != project.id and within(Path(other.path), real):
            return f"The folder also contains project “{other.name}”."
    return None


def delete_project(store: Store, project: Project, workspace: str, delete_files: bool) -> None:
    if delete_files:
        reason = deletable_reason(store, project, workspace)
        if reason:
            raise ProjectError(f"Files were not deleted. {reason}")
        shutil.rmtree(project.path)
    store.delete_project(project.id)


def resolve_inside(root: Path, relative: str | Path) -> Path:
    """Resolve a path and require it to stay inside ``root``."""
    target = Path(root) / relative
    if not within(target, root) or within(target, data_dir()):
        raise ProjectError("That path is outside the project.")
    return target


def list_dir(root: Path, relative: str = "") -> list[tuple[str, bool]]:
    """Entries of a project folder as (name, is_dir), folders first."""
    folder = resolve_inside(root, relative)
    private = data_dir()
    try:
        entries = [(e.name, e.is_dir()) for e in os.scandir(folder)
                   if e.name != ".git" and not within(Path(e.path), private)]
    except OSError as error:
        raise ProjectError(f"Cannot open folder: {error.strerror}") from error
    return sorted(entries, key=lambda item: (not item[1], item[0].lower()))


def read_text(path: Path, limit: int = MAX_EDIT_BYTES) -> str:
    try:
        if not path.is_file():
            raise ProjectError("File not found." if not path.exists() else "Not a regular file.")
        if path.stat().st_size > limit:
            raise ProjectError(f"File is larger than {limit // 1000} KB.")
        raw = path.read_bytes()
    except PermissionError:
        raise ProjectError("Access to the file was denied.") from None
    except OSError as error:
        raise ProjectError(f"Cannot read file: {error.strerror}") from error
    if b"\x00" in raw:
        raise ProjectError("This is a binary file.")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ProjectError("The file is not UTF-8 text.") from None


def write_text(path: Path, content: str) -> None:
    """Atomic write that keeps the existing file mode and follows symlinks."""
    target = Path(os.path.realpath(path))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.is_dir():
            raise ProjectError("That path is a folder.")
        if target.exists():
            mode = target.stat().st_mode & 0o7777
        else:
            mask = os.umask(0)
            os.umask(mask)
            mode = 0o666 & ~mask
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".zc-")
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(content)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
    except PermissionError:
        raise ProjectError("Access to the file was denied.") from None
    except OSError as error:
        raise ProjectError(f"Cannot write file: {error.strerror}") from error
