"""Making untrusted text safe to draw."""

from __future__ import annotations

import re
import unicodedata

from ..unicode import clean

# Escape sequences never span lines here, so they cannot swallow other text.
_ESCAPES = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b\n]*(\x07|\x1b\\)|[@-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def sanitize(text: str) -> str:
    """Strip escape sequences and control characters from model or tool output."""
    return _CONTROL.sub("", _ESCAPES.sub("", clean(text or ""))).expandtabs(4)


def reveal(text: str) -> str:
    """For approvals: remove nothing, and make every invisible character visible."""
    def show(char: str) -> str:
        if char == "\n":
            return char
        if char == "\t":
            return "    "
        if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp"):
            return char.encode("unicode_escape").decode("ascii")
        return char

    return "".join(map(show, (text or "").replace("\r\n", "\n")))


def shorten(text: str, width: int) -> str:
    text = " ".join(sanitize(text).split())
    return text if len(text) <= width else text[:max(width - 1, 1)] + "…"


def count(number: int) -> str:
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    return f"{number / 1000:.1f}k" if number >= 1000 else str(number)
