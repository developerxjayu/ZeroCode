"""API key storage and redaction.

Keys are kept in their own file (mode 600), apart from the settings database,
and every string that reaches a log, the screen or a model passes through
:meth:`Secrets.redact`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

_PATTERNS = [
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_\-]{16,}|tvly-[A-Za-z0-9_\-]{16,}|AIza[A-Za-z0-9_\-]{30,})"),
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9_\-\.]{8,}"),
]


class Secrets:
    def __init__(self, directory: Path):
        self.path = directory / "credentials.json"
        self._keys: dict[str, str] = {}
        self.warning: str | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self._keys = {str(k): str(v) for k, v in data.items()}
            os.chmod(self.path, 0o600)
        except (OSError, ValueError, AttributeError):
            backup = self.path.with_suffix(".corrupt")
            try:
                os.replace(self.path, backup)
            except OSError:
                pass
            self.warning = "The credentials file was unreadable. Please enter your API keys again."

    def _save(self) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".cred-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._keys, handle)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def get(self, provider_id: str) -> str:
        return self._keys.get(provider_id, "")

    def set(self, provider_id: str, key: str) -> None:
        self._keys[provider_id] = key.strip()
        self._save()

    def delete(self, provider_id: str) -> None:
        if self._keys.pop(provider_id, None) is not None:
            self._save()

    def redact(self, text: str) -> str:
        if not text:
            return text
        for key in self._keys.values():
            if len(key) >= 6:
                text = text.replace(key, "[redacted]")
        text = _PATTERNS[0].sub("[redacted]", text)
        return _PATTERNS[1].sub(r"\1[redacted]", text)


def mask(key: str) -> str:
    """A safe display form of a key: only the last four characters."""
    return f"••••{key[-4:]}" if len(key) >= 8 else ("••••" if key else "not set")
