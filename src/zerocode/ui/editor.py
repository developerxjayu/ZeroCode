"""The built-in full-file editor."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Button, Static, TextArea

from ..projects import ProjectError, read_text, write_text
from .popups import Item, Menu, SafeDismiss, with_back
from .text import sanitize

_TOKEN_NAMES = (
    ("Comment", "comment"), ("Keyword", "keyword"), ("Literal.String", "string"),
    ("Literal.Number", "number"), ("Name.Function", "function"), ("Name.Class", "class"),
    ("Name.Builtin", "type"), ("Name.Decorator", "function"), ("Name.Tag", "tag"),
    ("Name.Attribute", "property"), ("Operator", "operator"),
    ("Generic.Heading", "heading"), ("Generic.Subheading", "heading"),
)
MAX_HIGHLIGHT = 100_000


class CodeArea(TextArea):
    """TextArea highlighted with Pygments, which needs no compiled grammars."""

    lexer = None

    def _build_highlight_map(self) -> None:
        self._line_cache.clear()
        self._highlights = defaultdict(list)
        if self.lexer is None or len(self.text) > MAX_HIGHLIGHT:
            return
        row, column = 0, 0  # column counts UTF-8 bytes, as TextArea expects
        source = self.text.replace("\r\n", "\n")
        for token, value in self.lexer.get_tokens(source):
            kind = str(token).removeprefix("Token.")
            name = next((n for prefix, n in _TOKEN_NAMES if kind.startswith(prefix)), None)
            for index, piece in enumerate(value.split("\n")):
                if index:
                    row, column = row + 1, 0
                width = len(piece.encode("utf-8"))
                if name and width:
                    self._highlights[row].append((column, column + width, name))
                column += width


def lexer_for(path: Path):
    from pygments.lexers import get_lexer_for_filename
    from pygments.util import ClassNotFound

    try:
        return get_lexer_for_filename(path.name, stripnl=False, ensurenl=False)
    except ClassNotFound:
        return None


def check_editable(content: str) -> None:
    """Refuse files the text area would silently change when saving."""
    plain = content.replace("\r\n", "\n")
    if any(c in plain for c in "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029") or (
            "\r\n" in content and content.count("\r\n") != content.count("\n")):
        raise ProjectError("This file mixes line endings or uses unusual line separators that the "
                           "editor would change. Ask the agent to edit it instead.")


class EditorScreen(SafeDismiss, Screen):
    BINDINGS = [
        Binding("ctrl+s", "save", "Save", priority=True),
        Binding("escape", "close", "Close", priority=True),
    ]

    def __init__(self, path: Path, display: str):
        super().__init__()
        self.path = path
        self.display_name = display
        self.original = read_text(path)
        check_editable(self.original)
        self.stamp = path.stat().st_mtime_ns

    def compose(self) -> ComposeResult:
        with Horizontal(id="editor-head"):
            yield Static(sanitize(self.display_name), id="editor-name", markup=False)
        area = CodeArea("", id="editor", show_line_numbers=True, soft_wrap=True,
                        tab_behavior="indent", theme="vscode_dark")
        area.lexer = lexer_for(self.path)
        yield area
        with Horizontal(id="editor-bar"):
            yield Button("Save", id="save", compact=True, variant="primary")
            yield Button("Close", id="close", compact=True)
            yield Static("ctrl+s · esc", id="editor-hint")

    def on_mount(self) -> None:
        area = self.query_one(CodeArea)
        area.load_text(self.original)
        self.original = area.text
        area.focus()

    @property
    def dirty(self) -> bool:
        return self.query_one(CodeArea).text != self.original

    @on(TextArea.Changed)
    def _changed(self) -> None:
        mark = "● " if self.dirty else ""
        self.query_one("#editor-name", Static).update(mark + sanitize(self.display_name))

    @on(Button.Pressed, "#save")
    def _save_button(self) -> None:
        self.action_save()

    @on(Button.Pressed, "#close")
    def _close_button(self) -> None:
        self.action_close()

    def action_save(self) -> None:
        self.app.run_worker(self._save(), exclusive=False)

    async def _save(self) -> bool:
        if self.path.exists() and self.path.stat().st_mtime_ns != self.stamp:
            choice = await self.app.push_screen_wait(with_back(Menu(
                "File changed on disk", [Item("no", "Keep the file on disk"), Item("yes", "Overwrite it")],
                search=False)))
            if choice != "yes":
                return False
        text = self.query_one(CodeArea).text
        try:
            write_text(self.path, text)
        except ProjectError as error:
            self.app.notify(str(error), severity="error", markup=False)
            return False
        self.original = text
        self.stamp = self.path.stat().st_mtime_ns
        self._changed()
        self.app.notify("Saved", markup=False)
        return True

    def action_close(self) -> None:
        if not self.dirty:
            self.dismiss(None)
            return
        self.app.run_worker(self._confirm_close())

    async def _confirm_close(self) -> None:
        choice = await self.app.push_screen_wait(with_back(Menu(
            "Unsaved changes",
            [Item("keep", "Keep editing"), Item("save", "Save and close"), Item("discard", "Discard changes")],
            search=False)))
        if choice == "discard" or (choice == "save" and await self._save()):
            self.dismiss(None)
