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


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def clean_diff(diff: str) -> str:
    """A unified diff without its ``---``, ``+++`` and ``@@`` lines.

    Hunk lengths are counted, so a changed line that merely looks like a header
    (removing ``-- x`` gives ``--- x``) is never dropped. Hunks are separated by
    a ``⋯`` line; file names are kept when the diff covers more than one file.
    """
    lines = diff.split("\n")
    shown: list[str] = []
    files: list[tuple[int, str]] = []
    old = new = index = 0
    while index < len(lines):
        line = lines[index]
        if old > 0 or new > 0:  # inside a hunk: every line is content
            shown.append(line)
            old -= not line.startswith(("+", "\\"))
            new -= not line.startswith(("-", "\\"))
        elif (line.startswith("--- ") and index + 2 < len(lines) and lines[index + 1].startswith("+++ ")
              and _HUNK.match(lines[index + 2])):
            removed, added = line[4:], lines[index + 1][4:]
            name = removed if added == "/dev/null" else added
            files.append((len(shown), name[2:] if name.startswith(("a/", "b/")) else name))
            index += 1
        elif match := _HUNK.match(line):
            old, new = (int(n) if n is not None else 1 for n in match.groups())
            if shown and not (files and files[-1][0] == len(shown)):
                shown.append("⋯")
        else:
            shown.append(line)
        index += 1
    if len(files) > 1:
        for position, name in reversed(files):
            shown.insert(position, f"  {name}")
    return "\n".join(shown)
