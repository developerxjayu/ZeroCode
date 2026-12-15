"""The public models.dev catalogue: what each model can do.

Provider model lists mostly give bare IDs, so thinking levels and context sizes
come from here. Only a plain GET is made; no API key or project data is sent.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx

URL = "https://models.dev/api.json"
# Our provider kinds and the catalogue's names for them.
SECTIONS = {"gemini": "google", "openrouter": "openrouter", "nvidia": "nvidia", "groq": "groq"}
MAX_AGE = 24 * 3600
MAX_BYTES = 40_000_000


def _trim(data: dict) -> dict:
    """Keep only what is used, so the cache stays small on a phone."""
    result = {}
    for section in SECTIONS.values():
        models = (data.get(section) or {}).get("models")
        if not isinstance(models, dict):
            continue
        result[section] = {
            model_id: {k: entry[k] for k in ("reasoning", "reasoning_options", "limit", "modalities") if k in entry}
            for model_id, entry in models.items() if isinstance(entry, dict)
        }
    return result


class Catalog:
    def __init__(self, directory: Path, transport: httpx.AsyncBaseTransport | None = None):
        self.path = directory / "models-catalog-v2.json"  # v2 added modalities
        self.transport = transport
        self._data: dict | None = None
        self._stamp = 0.0

    def _read_cache(self) -> None:
        try:
            data = json.loads(self.path.read_text("utf-8"))
            self._data, self._stamp = data, self.path.stat().st_mtime
        except (OSError, ValueError):
            pass

    async def _download(self) -> dict:
        async with httpx.AsyncClient(timeout=20, transport=self.transport, follow_redirects=True) as http:
            async with http.stream("GET", URL) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise ValueError("catalogue is unexpectedly large")
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError("unexpected catalogue format")
        return _trim(data)

    def forget(self) -> None:
        self._data, self._stamp = None, 0.0

    async def load(self) -> dict:
        """The catalogue, refreshed daily. An old or empty one is used when offline."""
        if self._data is None:
            self._read_cache()
        if self._data and time.time() - self._stamp < MAX_AGE:
            return self._data
        try:
            data = await self._download()
        except (httpx.HTTPError, ValueError, AttributeError):
            return self._data or {}
        if not data:
            return self._data or {}
        self._data, self._stamp = data, time.time()
        try:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data), "utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass
        return data

    async def lookup(self, kind: str, model_id: str) -> dict | None:
        section = SECTIONS.get(kind)
        if not section:
            return None
        return (await self.load()).get(section, {}).get(model_id)
