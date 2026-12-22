"""Text from filenames, models and tools may hold lone surrogates that cannot be sent or drawn."""

from __future__ import annotations


def clean(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


def scrub(value):
    """``clean`` applied to every string inside a JSON-like value."""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(item) for item in value]
    return value
