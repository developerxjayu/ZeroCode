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
import time
from pathlib import Path

_PATTERNS = [
    re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|gsk_[A-Za-z0-9]{16,}|nvapi-[A-Za-z0-9_\-]{16,}|tvly-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AIza[A-Za-z0-9_\-]{30,})"),
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[A-Za-z0-9_\-\.]{8,}"),
]


class Secrets:
    """API keys by provider. A provider may hold several, used one at a time."""

    def __init__(self, directory: Path, clock=time.monotonic):
        self.path = directory / "credentials.json"
        self.clock = clock
        self._keys: dict[str, list[str]] = {}
        self._active: dict[str, str] = {}
        self._cooling: dict[tuple[str, str], float] = {}  # (provider, key) -> usable again at
        self.warning: str | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text("utf-8"))
            for provider_id, value in data.items():
                values = value if isinstance(value, list) else [value]
                found = [str(v) for v in values if v]
                if found:
                    self._keys[str(provider_id)] = found
            os.chmod(self.path, 0o600)
        except (OSError, ValueError, AttributeError):
            backup = self.path.with_suffix(".corrupt")
            try:
                os.replace(self.path, backup)
            except OSError:
                pass
            self.warning = "The credentials file was unreadable. Please enter your API keys again."

    def _save(self) -> None:
        # A single key is stored as plain text, as earlier versions did.
        data = {k: v[0] if len(v) == 1 else v for k, v in self._keys.items()}
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".cred-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def keys(self, provider_id: str) -> list[str]:
        return list(self._keys.get(provider_id, []))

    def cooling(self, provider_id: str, key: str) -> float:
        """Seconds before a key that hit a limit is preferred again (0 = now)."""
        return max(self._cooling.get((provider_id, key), 0) - self.clock(), 0)

    def get(self, provider_id: str) -> str:
        """The key to use now: the current one unless it is resting after a limit."""
        keys = self._keys.get(provider_id)
        if not keys:
            return ""
        active = self._active.get(provider_id)
        if active not in keys:
            active = keys[0]
        if self.cooling(provider_id, active):
            active = min(keys, key=lambda k: self.cooling(provider_id, k))
        self._active[provider_id] = active
        return active

    def rotate(self, provider_id: str, failed: str, cooldown: float) -> str | None:
        """Rest ``failed`` and return another usable key, or None if there is none."""
        keys = self._keys.get(provider_id, [])
        if failed not in keys:
            return None
        self._cooling[(provider_id, failed)] = self.clock() + max(cooldown, 1)
        active = self._active.get(provider_id)
        if active != failed and active in keys and not self.cooling(provider_id, active):
            return active  # a parallel request already moved on
        start = keys.index(failed) + 1
        for key in keys[start:] + keys[:start]:
            if not self.cooling(provider_id, key):
                self._active[provider_id] = key
                return key
        return None

    def use(self, provider_id: str, key: str) -> None:
        if key in self._keys.get(provider_id, []):
            self._active[provider_id] = key
            self._cooling.pop((provider_id, key), None)

    def set(self, provider_id: str, key: str) -> None:
        """Replace every key of a provider with this one."""
        self._keys[provider_id] = [key.strip()]
        self._forget_state(provider_id)
        self._save()

    def replace_first(self, provider_id: str, key: str) -> None:
        """Change the main key and keep any extra ones."""
        key = key.strip()
        rest = [k for k in self._keys.get(provider_id, [])[1:] if k != key]
        self._keys[provider_id] = [key] + rest
        self._forget_state(provider_id)
        self._save()

    def add(self, provider_id: str, key: str) -> bool:
        key = key.strip()
        keys = self._keys.setdefault(provider_id, [])
        if not key or key in keys:
            return False
        keys.append(key)
        self._save()
        return True

    def remove(self, provider_id: str, key: str) -> None:
        keys = self._keys.get(provider_id, [])
        if key in keys:
            keys.remove(key)
            if not keys:
                del self._keys[provider_id]
            self._cooling.pop((provider_id, key), None)
            self._save()

    def _forget_state(self, provider_id: str) -> None:
        self._active.pop(provider_id, None)
        for pair in [p for p in self._cooling if p[0] == provider_id]:
            del self._cooling[pair]

    def delete(self, provider_id: str) -> None:
        self._forget_state(provider_id)
        if self._keys.pop(provider_id, None) is not None:
            self._save()

    def clear(self) -> None:
        """Forget every key and delete the files that held them."""
        self._keys, self._active, self._cooling = {}, {}, {}
        leftovers = [self.path, self.path.with_suffix(".corrupt"), *self.path.parent.glob(".cred-*")]
        for path in leftovers:
            path.unlink(missing_ok=True)

    def redact_saved(self, text: str) -> str:
        """Hide the saved keys themselves (nothing that merely looks like a key)."""
        for key in sorted((k for keys in self._keys.values() for k in keys), key=len, reverse=True):
            if len(key) >= 6:
                text = text.replace(key, "[redacted]")
        return text

    def redact(self, text: str) -> str:
        if not text:
            return text
        text = self.redact_saved(text)
        text = _PATTERNS[0].sub("[redacted]", text)
        return _PATTERNS[1].sub(r"\1[redacted]", text)


def mask(key: str) -> str:
    """A safe display form of a key: only the last four characters."""
    return f"••••{key[-4:]}" if len(key) >= 8 else ("••••" if key else "not set")
