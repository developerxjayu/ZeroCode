"""The logo, the composer and the blocks that make up a conversation."""

from __future__ import annotations

from rich.syntax import Syntax
from rich.text import Text
from textual import events
from textual.content import Content
from textual.message import Message
from textual.widgets import Collapsible, Static, TextArea

from .text import reveal, sanitize, shorten

# Original three-row block lettering.
_GLYPHS = {
    "Z": ("▀▀█", "▄▀ ", "▀▀▀"), "E": ("█▀▀", "█▀▀", "▀▀▀"), "R": ("█▀▄", "█▀▄", "▀ ▀"),
    "O": ("█▀█", "█ █", "▀▀▀"), "C": ("█▀▀", "█  ", "▀▀▀"), "D": ("█▀▄", "█ █", "▀▀ "),
}


def logo() -> Text:
    text = Text(justify="center")
    for row in range(3):
        text.append(" ".join(_GLYPHS[c][row] for c in "ZERO") + " ", style="#6b6b6b")
        text.append(" ".join(_GLYPHS[c][row] for c in "CODE"), style="bold #eeeeee")
        if row < 2:
            text.append("\n")
    return text


class Composer(TextArea):
    """Enter sends; Ctrl+J (or Shift+Enter where delivered) adds a line."""

    class Submitted(Message):
        def __init__(self, text: str):
            super().__init__()
            self.text = text

    class Stop(Message):
        pass

    class CycleMode(Message):
        pass

    def __init__(self, **kwargs):
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True,
                         highlight_cursor_line=False, placeholder="Ask anything...", **kwargs)

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("enter", "ctrl+j", "shift+enter", "escape", "tab"):
            event.stop()
            event.prevent_default()
        if key == "enter":
            if self.text.strip():
                self.post_message(self.Submitted(self.text.strip()))
        elif key in ("ctrl+j", "shift+enter"):
            self.insert("\n")
        elif key == "escape":
            self.post_message(self.Stop())
        elif key == "tab":
            self.post_message(self.CycleMode())
        else:
            await super()._on_key(event)


class Chip(Static):
    """A small tappable label."""

    class Pressed(Message):
        def __init__(self, chip_id: str):
            super().__init__()
            self.chip_id = chip_id

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Pressed(self.id))


class UserMessage(Static):
    def __init__(self, text: str):
        super().__init__(sanitize(text), markup=False, classes="user-message")


class Note(Static):
    def __init__(self, text: str, kind: str = "note"):
        super().__init__(sanitize(text), markup=False, classes=f"note note-{kind}")


class ToolBlock(Collapsible):
    """One tool call: a summary line that expands to the output or diff."""

    def __init__(self, title: str):
        self.body = Static("", markup=False, classes="tool-body")
        self.label = title
        super().__init__(self.body, title=self._heading("⋯", title), collapsed=True, classes="tool")

    @staticmethod
    def _heading(mark: str, title: str) -> Content:
        return Content(f"{mark} {shorten(reveal(title), 120)}")

    def finish(self, ok: bool, title: str, output: str, diff: str) -> None:
        stats = ""
        if diff:
            lines = diff.splitlines()
            added = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
            removed = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
            stats = f"  +{added} -{removed}"
        self.title = self._heading("✓" if ok else "✗", title + stats)
        self.set_class(not ok, "tool-failed")
        if diff and ok:
            self.body.update(Syntax(sanitize(diff[:20000]), "diff", theme="ansi_dark",
                                    word_wrap=True, background_color="default"))
        else:
            self.body.update(sanitize(output[:6000]) + ("\n…" if len(output) > 6000 else ""))


def changes_text(changes: list[dict], status: str, steps: int) -> str:
    heading = {"cancelled": "Stopped by you.", "max_steps": f"Stopped at the step limit ({steps})."}
    lines = [heading[status]] if status in heading else []
    if changes:
        lines.append(f"Changed {len(changes)} file{'s' if len(changes) != 1 else ''}:")
        lines += [f"  {c['action']:<8} {c['path']}  +{c['added']} -{c['removed']}" for c in changes]
    return "\n".join(lines)
