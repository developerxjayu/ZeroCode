"""SQLite persistence with schema versioning and corruption recovery."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings

# Append new migrations; never edit an applied one.
MIGRATIONS = [
    """
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE providers (
        id TEXT PRIMARY KEY, data TEXT NOT NULL, position INTEGER NOT NULL);
    CREATE TABLE projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL,
        path TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
        adopted INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE sessions (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, project_id TEXT, workdir TEXT NOT NULL,
        mode TEXT NOT NULL, provider_id TEXT, model_id TEXT, thinking TEXT, level TEXT,
        meta TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
    CREATE TABLE messages (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL);
    CREATE INDEX idx_messages_session ON messages(session_id, seq);
    """,
    "ALTER TABLE projects ADD COLUMN instructions TEXT NOT NULL DEFAULT '';",
]


class StorageError(RuntimeError):
    pass


class _Damaged(sqlite3.DatabaseError):
    """The integrity check failed."""


def _is_corrupt(error: sqlite3.Error) -> bool:
    # "locked" or "disk full" are also DatabaseErrors, but the data is fine.
    code = getattr(error, "sqlite_errorcode", None)
    return isinstance(error, _Damaged) or (code is not None and code & 0xFF in (11, 26))  # CORRUPT, NOTADB


@dataclass
class Project:
    id: str
    name: str
    description: str
    path: str
    created: float
    updated: float
    adopted: int = 0  # the folder existed before the project was added
    instructions: str = ""  # custom instructions the user wrote for this project


@dataclass
class Session:
    id: str
    title: str
    project_id: str | None
    workdir: str
    mode: str
    provider_id: str | None = None
    model_id: str | None = None
    thinking: str | None = None
    level: str | None = None
    meta: dict = field(default_factory=dict)
    created: float = 0.0
    updated: float = 0.0


@dataclass
class Message:
    seq: int
    kind: str  # user | assistant | tool | summary | notice
    data: dict
    created: float = 0.0


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Store:
    def __init__(self, directory: Path):
        self.path = directory / "zerocode.db"
        self.warning: str | None = None
        self._lock = threading.RLock()
        try:
            self._db = self._open()
        except sqlite3.Error as error:
            if not _is_corrupt(error):
                raise StorageError(f"Cannot open storage at {self.path}: {error}. "
                                   "Your data was left untouched.") from error
            self._db = self._recover()

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise _Damaged("integrity check failed")
            self._migrate(db)
            os.chmod(self.path, 0o600)
        except BaseException:
            db.close()
            raise
        return db

    def _migrate(self, db: sqlite3.Connection) -> None:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise StorageError(
                "This database was created by a newer ZeroCode. Update ZeroCode to open it.")
        for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
            db.executescript(f"BEGIN;{script}PRAGMA user_version={number};COMMIT;")

    def _recover(self) -> sqlite3.Connection:
        """Set the damaged database aside and start a fresh one."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = self.path.with_name(f"zerocode.db.corrupt-{stamp}")
        try:
            os.replace(self.path, backup)
            for suffix in ("-wal", "-shm"):  # kept: they may hold the latest chats
                if Path(f"{self.path}{suffix}").exists():
                    os.replace(f"{self.path}{suffix}", f"{backup}{suffix}")
            db = self._open()
        except (OSError, sqlite3.DatabaseError) as error:
            raise StorageError(f"Cannot open storage at {self.path}: {error}") from error
        self.warning = f"The database was damaged. It was moved to {backup.name} and a new one created."
        return db

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def reset(self) -> None:
        """Delete the database, including set-aside damaged copies, and start empty."""
        with self._lock:
            self._db.close()
            try:
                for path in self.path.parent.glob(f"{self.path.name}*"):
                    path.unlink(missing_ok=True)
            except OSError as error:
                raise StorageError(f"Could not delete the database: {error}") from error
            finally:
                self._db = self._open()

    def _execute(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            try:
                with self._db:
                    return self._db.execute(sql, params).fetchall()
            except sqlite3.Error as error:
                raise StorageError(f"Storage error: {error}") from error

    # -- key/value and settings ------------------------------------------
    def get(self, key: str, default: Any = None) -> Any:
        rows = self._execute("SELECT value FROM kv WHERE key=?", (key,))
        if not rows:
            return default
        try:
            return json.loads(rows[0]["value"])
        except ValueError:
            return default

    def set(self, key: str, value: Any) -> None:
        self._execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))

    def load_settings(self) -> Settings:
        return Settings.from_dict(self.get("settings"))

    def save_settings(self, settings: Settings) -> None:
        self.set("settings", settings.to_dict())

    # -- providers (non-secret data only) --------------------------------
    def provider_rows(self) -> list[dict]:
        return [json.loads(r["data"]) for r in self._execute("SELECT data FROM providers ORDER BY position")]

    def save_provider_row(self, data: dict) -> None:
        self._execute(
            "INSERT INTO providers VALUES (?,?,(SELECT COALESCE(MAX(position),0)+1 FROM providers)) "
            "ON CONFLICT(id) DO UPDATE SET data=excluded.data",
            (data["id"], json.dumps(data)))

    def delete_provider_row(self, provider_id: str) -> None:
        self._execute("DELETE FROM providers WHERE id=?", (provider_id,))
        self._execute("UPDATE sessions SET provider_id=NULL, model_id=NULL WHERE provider_id=?", (provider_id,))

    # -- projects ----------------------------------------------------------
    def add_project(self, name: str, description: str, path: str, adopted: bool = False) -> Project:
        now = time.time()
        project = Project(new_id(), name, description, path, now, now, int(adopted))
        self._execute("INSERT INTO projects (id, name, description, path, created, updated, adopted) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (project.id, name, description, path, now, now, int(adopted)))
        return project

    def set_project_instructions(self, project_id: str, text: str) -> None:
        self._execute("UPDATE projects SET instructions=? WHERE id=?", (text, project_id))

    def projects(self) -> list[Project]:
        return [Project(**dict(r)) for r in self._execute("SELECT * FROM projects ORDER BY updated DESC")]

    def project(self, project_id: str | None) -> Project | None:
        rows = self._execute("SELECT * FROM projects WHERE id=?", (project_id,))
        return Project(**dict(rows[0])) if rows else None

    def delete_project(self, project_id: str) -> None:
        """Forget a project and its sessions. Files are handled by projects.py."""
        self._execute("DELETE FROM sessions WHERE project_id=?", (project_id,))
        self._execute("DELETE FROM projects WHERE id=?", (project_id,))

    # -- sessions ----------------------------------------------------------
    def create_session(self, workdir: str, mode: str, project_id: str | None = None,
                       title: str = "New chat") -> Session:
        now = time.time()
        session = Session(new_id(), title, project_id, workdir, mode, created=now, updated=now)
        self.save_session(session)
        return session

    def save_session(self, s: Session) -> None:
        s.updated = time.time()
        self._execute(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "title=excluded.title, project_id=excluded.project_id, workdir=excluded.workdir, "
            "mode=excluded.mode, provider_id=excluded.provider_id, model_id=excluded.model_id, "
            "thinking=excluded.thinking, level=excluded.level, meta=excluded.meta, updated=excluded.updated",
            (s.id, s.title, s.project_id, s.workdir, s.mode, s.provider_id, s.model_id,
             s.thinking, s.level, json.dumps(s.meta), s.created, s.updated))
        if s.project_id:
            self._execute("UPDATE projects SET updated=? WHERE id=?", (s.updated, s.project_id))

    def _session(self, row: sqlite3.Row) -> Session:
        data = dict(row)
        data["meta"] = json.loads(data["meta"])
        return Session(**data)

    def session(self, session_id: str) -> Session | None:
        rows = self._execute("SELECT * FROM sessions WHERE id=?", (session_id,))
        return self._session(rows[0]) if rows else None

    def sessions(self, project_id: str | None = None) -> list[Session]:
        if project_id is None:
            rows = self._execute("SELECT * FROM sessions ORDER BY updated DESC")
        else:
            rows = self._execute("SELECT * FROM sessions WHERE project_id=? ORDER BY updated DESC", (project_id,))
        return [self._session(r) for r in rows]

    def delete_session(self, session_id: str) -> None:
        self._execute("DELETE FROM sessions WHERE id=?", (session_id,))

    # -- messages ------------------------------------------------------------
    def add_message(self, session_id: str, kind: str, data: dict) -> Message:
        with self._lock:
            try:
                with self._db:
                    cursor = self._db.execute(
                        "INSERT INTO messages (session_id, kind, data, created) VALUES (?,?,?,?)",
                        (session_id, kind, json.dumps(data), time.time()))
            except sqlite3.Error as error:
                raise StorageError(f"Could not save the message: {error}") from error
        return Message(cursor.lastrowid, kind, data)

    def messages(self, session_id: str) -> list[Message]:
        rows = self._execute("SELECT seq, kind, data, created FROM messages WHERE session_id=? ORDER BY seq",
                             (session_id,))
        return [Message(r["seq"], r["kind"], json.loads(r["data"]), r["created"]) for r in rows]
