"""Centred popup dialogs: menus, checklists, forms and confirmations."""

from __future__ import annotations

import asyncio
import functools
import time
from contextvars import ContextVar
from dataclasses import dataclass

from rich.table import Table
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option

from .text import sanitize

NARROW = 56  # columns; a phone held upright is narrower


# How many menus are waiting, in the running flow, to show again once what they opened is closed.
_WAITING: ContextVar[int] = ContextVar("menus_waiting", default=0)


def comes_back(menu):
    """For a menu that shows itself again: whatever it opens gets ← (back to it), not ✕.

    Its own popup is wrapped in ``own()``, which counts only the menus behind it.
    """
    @functools.wraps(menu)
    async def wrapper(*args, **kwargs):
        token = _WAITING.set(_WAITING.get() + 1)
        try:
            return await menu(*args, **kwargs)
        finally:
            _WAITING.reset(token)

    return wrapper


def own(popup):
    """The popup of the menu now running: it goes back only if a menu is waiting behind that one."""
    popup.back = _WAITING.get() > 1
    return popup


def with_back(popup):
    """For a popup opened over another popup or the editor, outside a menu flow."""
    popup.back = True
    return popup


def hint_for(text: str, close: str) -> str:
    """A footer says what esc does there: ``back``, or ``close`` when the popup shows ✕."""
    return text.replace("esc back", "esc close") if close == "✕" else text


def for_touch(text: str, close: str = "✕") -> str:
    """A footer on a phone-width screen: without keyboard hints, and the button where it said esc."""
    for old, new in (("↑↓ move · enter select · esc back", ""), ("↑↓ move · enter select · ", ""),
                     ("ctrl+q quit", ""), ("tab switches Build / Ask", ""), ("· esc back", ""),
                     ("enter or tap", "tap"), ("enter cycles", "tap cycles"), ("enter open", "tap to open"),
                     ("esc denies", f"{close} denies"), ("esc skips", f"{close} skips"),
                     ("esc up", f"{close} goes up")):
        text = text.replace(old, new)
    return text.strip(" ·")


@dataclass
class Item:
    key: str
    label: str
    hint: str = ""
    section: str = ""
    help: str = ""
    disabled: bool = False
    checked: bool | None = None  # None: not a checkbox


class SafeDismiss:
    """Textual's dismiss() pops the top screen, even when this one is underneath.

    A popup that finishes while covered (say, by a permission question) waits
    until it is on top again.
    """

    _pending: tuple | None = None

    def dismiss(self, result=None):
        if self.app.screen is not self:
            self._pending = (result,)
            return None
        return super().dismiss(result)

    def on_screen_resume(self) -> None:
        if self._pending is not None:
            (result,), self._pending = self._pending, None

            def close() -> None:  # must not return dismiss()'s awaitable
                self.dismiss(result)

            self.call_after_refresh(close)


class Popup(SafeDismiss, ModalScreen):
    BINDINGS = [Binding("escape", "cancel", "Back", priority=True)]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.back = _WAITING.get() > 0  # closing it shows a popup again rather than the chat

    @property
    def close_mark(self) -> str:
        return "←" if self.back else "✕"

    def action_cancel(self) -> None:
        self.dismiss(None)

    def header(self, title: str) -> Horizontal:
        close = Static(self.close_mark, classes="popup-esc")
        return Horizontal(Static(sanitize(title), classes="popup-title", markup=False), close,
                          classes="popup-head")

    def fit_height(self, scroller, others) -> None:
        """Give the scrolling part exactly the room left in the box.

        "1fr" inside a box that sizes itself to its content overshoots on a short
        screen (a phone held sideways), which hid the last rows and the footer.
        """
        if not self.is_attached or not self.size.height:
            return
        used = 2  # the box's own padding
        for widget in others:
            if widget.display:
                used += widget.outer_size.height + widget.styles.margin.height
        scroller.styles.max_height = max(self.size.height * 92 // 100 - used, 3)

    def refit(self) -> None:
        """Override: call fit_height for this popup's scrolling part."""

    def on_resize(self, event) -> None:
        self.call_after_refresh(self.refit)

    def on_click(self, event) -> None:
        # Tapping ← / ✕ or outside the box closes this popup, for touch users.
        widget = event.widget
        if widget is self or (widget is not None and widget.has_class("popup-esc")):
            event.stop()
            self.action_cancel()


class Menu(Popup):
    """A searchable list. Dismisses with the chosen item's key, or None."""

    BINDINGS = [
        Binding("up", "move(-1)", show=False, priority=True),
        Binding("down", "move(1)", show=False, priority=True),
        Binding("pageup", "move(-8)", show=False, priority=True),
        Binding("pagedown", "move(8)", show=False, priority=True),
    ]

    def __init__(self, title: str, items: list[Item], selected: str | None = None,
                 body=None, search: bool = True, footer: str = "", guard: float = 0.0,
                 button: tuple[str, str] | None = None):
        super().__init__()
        self.button = button  # (label, key): a wide white button under the list
        self.title_text = title
        self.items = items
        self.selected = selected
        self.body = body
        self.search = search
        self.footer = footer
        self.guard = guard  # ignore Enter briefly, so typing can't answer by accident
        self._opened = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box"):
            yield self.header(self.title_text)
            if self.body is not None:
                with VerticalScroll(classes="popup-body"):
                    yield Static(self.body, markup=False)
            if self.search:
                yield Input(placeholder="Search", classes="popup-search")
            yield OptionList(classes="popup-list")
            if self.button:
                yield Button(self.button[0], id="menu-button", classes="connect-button", compact=True)
            yield Static(self.footer, classes="popup-help", markup=False)

    @on(Button.Pressed, "#menu-button")
    def _button(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(self.button[1])

    def on_mount(self) -> None:
        self._opened = time.monotonic()
        narrow = self.app.size.width < NARROW
        self.footer = (for_touch if narrow else hint_for)(self.footer, self.close_mark)
        self._show_help(self.footer)
        self.fill(self.selected)
        self.query_one(Input if self.search else OptionList).focus()
        self.call_after_refresh(self.refit)

    def refit(self) -> None:
        if not self.is_attached or not self.size.height:
            return
        fixed = [self.query_one(".popup-head"), self.query_one(".popup-help")]
        if self.search:
            fixed.append(self.query_one(".popup-search"))
        if self.button:
            fixed.append(self.query_one("#menu-button"))
        listing = self.query_one(OptionList)
        if self.body is None:
            self.fit_height(listing, fixed)
            return
        # A long question must not push the options off the screen: the options keep at least
        # a few rows and the text above them scrolls in what is left.
        body = self.query_one(".popup-body")
        used = 2 + sum(w.outer_size.height + w.styles.margin.height for w in fixed if w.display)
        room = self.size.height * 92 // 100 - used - body.styles.margin.height
        cap = max(min(12, room - 3), 2)
        body.styles.max_height = cap
        shown = min(body.children[0].outer_size.height, cap)
        listing.styles.max_height = max(room - shown, 2)

    def _prompt(self, item: Item):
        label = Text(sanitize(item.label), overflow="ellipsis", no_wrap=True)
        if item.checked is not None:
            label = Text.assemble("☑ " if item.checked else "☐ ", label, overflow="ellipsis", no_wrap=True)
        if not item.hint:
            return label
        row = Table.grid(expand=True, padding=(0, 1))
        row.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        row.add_column(justify="right", no_wrap=True, overflow="ellipsis", max_width=30)
        row.add_row(label, Text(sanitize(item.hint)))
        return row

    def fill(self, highlight: str | None = None) -> None:
        options = self.query_one(OptionList)
        needle = self.query_one(Input).value.lower().split() if self.search else []
        options.clear_options()
        rows, section = [], None
        for item in self.items:
            haystack = f"{item.label} {item.hint} {item.section}".lower()
            if not all(word in haystack for word in needle):
                continue
            if item.section != section:
                section = item.section
                if section:
                    rows.append(Option(Text(section, style="bold #7aa2f7"), disabled=True))
            rows.append(Option(self._prompt(item), id=item.key, disabled=item.disabled))
        if not rows:
            rows.append(Option(Text("No matches", style="dim"), disabled=True))
        options.add_options(rows)
        target = None
        for index, option in enumerate(rows):
            if option.disabled:
                continue
            if target is None:
                target = index
            if option.id == highlight:
                target = index
                break
        options.highlighted = target

    def current(self) -> str | None:
        options = self.query_one(OptionList)
        if options.highlighted is None:
            return None
        option = options.get_option_at_index(options.highlighted)
        return None if option.disabled else option.id

    def action_move(self, step: int) -> None:
        if abs(step) > 1 and self.body is not None:  # page keys read the text above
            body = self.query_one(".popup-body", VerticalScroll)
            body.scroll_relative(y=step, animate=False)
            return
        options = self.query_one(OptionList)
        enabled = [i for i in range(options.option_count) if not options.get_option_at_index(i).disabled]
        if not enabled:
            return
        if options.highlighted not in enabled:
            options.highlighted = enabled[0]
            return
        position = enabled.index(options.highlighted) + step
        if abs(step) == 1:
            position %= len(enabled)
        options.highlighted = enabled[max(0, min(position, len(enabled) - 1))]
        if options.highlighted == enabled[0]:
            options.scroll_to(y=0, animate=False)  # keep the section heading visible

    def choose(self, key: str) -> None:
        self.dismiss(key)

    def _submit(self, key: str | None) -> None:
        if key is not None and time.monotonic() - self._opened >= self.guard:
            self.choose(key)

    @on(Input.Changed)
    def _filter(self) -> None:
        self.fill(self.current())

    @on(Input.Submitted)
    def _enter(self) -> None:
        self._submit(self.current())

    @on(OptionList.OptionSelected)
    def _selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._submit(event.option.id)

    @on(OptionList.OptionHighlighted)
    def _highlighted(self, event: OptionList.OptionHighlighted) -> None:
        item = next((i for i in self.items if i.key == event.option.id), None)
        self._show_help(item.help if item and item.help else self.footer)
        self.call_after_refresh(self.refit)

    def _show_help(self, text: str) -> None:
        line = self.query_one(".popup-help", Static)
        line.update(text)
        line.display = bool(text)


class LoginPopup(Popup):
    """Shows GitHub's one-time code with buttons to open the browser and copy the code.

    ``opener`` and ``copier`` are coroutine functions returning a short status line.
    It is dismissed by whoever runs the login (with the outcome), or by Esc (None).
    """

    def __init__(self, opener, copier):
        super().__init__()
        self.opener, self.copier = opener, copier
        self.code = ""
        self._shown: tuple | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box"):
            yield self.header("Connect GitHub")
            yield Static("Starting the login…", id="login-status", classes="popup-help", markup=False)
            with Horizontal(id="login-code-row"):
                yield Button("❐", id="copy", compact=True, disabled=True)  # copy the code
                yield Static("", id="login-code", markup=False)
            yield Static("", id="login-url", classes="popup-help", markup=False)
            with Horizontal(classes="login-buttons"):
                yield Button("Open browser", id="open", classes="connect-button", compact=True, disabled=True)
                yield Button("Cancel", id="cancel", compact=True)

    def on_mount(self) -> None:
        self.set_class(self.size.height < 20, "tight")  # a phone held sideways
        if self._shown:  # the code arrived before this screen was ready
            self.set_code(*self._shown)

    def on_resize(self, event) -> None:
        self.set_class(event.size.height < 20, "tight")

    def set_code(self, code: str, url: str, note: str = "") -> None:
        self.code, self._shown = code, (code, url, note)
        if not self.is_attached or not self.query("#login-status"):
            return
        self.query_one("#login-status", Static).update(
            "Copy this code, open GitHub in your browser, paste it there and approve. "
            "This screen closes by itself when you are done." + (f"\n{note}" if note else ""))
        self.query_one("#login-code", Static).update(code)
        self.query_one("#login-url", Static).update(url)
        for name in ("#open", "#copy"):
            self.query_one(name, Button).disabled = False
        self.query_one("#open", Button).focus()

    def say(self, text: str) -> None:
        if self.is_attached:
            self.query_one("#login-status", Static).update(text)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "cancel":
            self.dismiss(None)
            return
        job = self.opener if event.button.id == "open" else self.copier

        async def run() -> None:
            self.say(await job(self.code))

        self.run_worker(run(), exit_on_error=False)


class Checklist(Menu):
    """A menu whose checkbox rows toggle in place; other rows dismiss."""

    def __init__(self, title: str, items: list[Item], on_toggle, **kwargs):
        super().__init__(title, items, **kwargs)
        self.toggle_callback = on_toggle

    def choose(self, key: str) -> None:
        item = next((i for i in self.items if i.key == key), None)
        if item is None or item.checked is None:
            self.dismiss(key)
            return
        item.checked = not item.checked
        self.toggle_callback(key, item.checked)
        options = self.query_one(OptionList)
        offset = options.scroll_offset.y
        self.fill(key)
        options.scroll_to(y=offset, animate=False)


@dataclass
class Field:
    key: str
    label: str
    value: str = ""
    placeholder: str = ""
    password: bool = False
    options: tuple = ()  # a drop-down when given


class Form(Popup):
    """Labelled inputs. Dismisses with {key: value} or None."""

    def __init__(self, title: str, fields: list[Field], help_text: str = "", validate=None,
                 submit: str = "Save"):
        super().__init__()
        self.title_text = title
        self.fields = fields
        self.help_text = help_text
        self.validate = validate
        self.submit_label = submit

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box"):
            yield self.header(self.title_text)
            with VerticalScroll(classes="form-fields"):
                if self.help_text:
                    yield Static(self.help_text, classes="popup-help", markup=False)
                for field in self.fields:
                    yield Static(field.label, classes="form-label", markup=False)
                    if field.options:
                        yield Select([(o, o) for o in field.options], value=field.value,
                                     allow_blank=False, id=f"f-{field.key}", compact=True)
                    else:
                        yield Input(field.value, placeholder=field.placeholder, password=field.password,
                                    id=f"f-{field.key}", select_on_focus=False)
            yield Static("", classes="form-error", markup=False)
            with Horizontal(classes="form-buttons"):
                yield Button(self.submit_label, id="save", compact=True, variant="primary")
                yield Button("Cancel", id="cancel", compact=True)

    def on_mount(self) -> None:
        self.query_one(f"#f-{self.fields[0].key}").focus()
        self.call_after_refresh(self.refit)

    def refit(self) -> None:
        self.fit_height(self.query_one(".form-fields"), [
            self.query_one(".popup-head"), self.query_one(".form-error"), self.query_one(".form-buttons")])

    def values(self) -> dict:
        return {f.key: str(self.query_one(f"#f-{f.key}").value) for f in self.fields}

    def save(self) -> None:
        values = self.values()
        error = self.validate(values) if self.validate else None
        if error:
            self.query_one(".form-error", Static).update(error)
            self.call_after_refresh(self.refit)
        else:
            self.dismiss(values)

    @on(Input.Submitted)
    def _next(self, event: Input.Submitted) -> None:
        inputs = list(self.query(Input))
        index = inputs.index(event.input)
        if index + 1 < len(inputs):
            inputs[index + 1].focus()
        else:
            self.save()

    @on(Button.Pressed)
    def _button(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self.save()
        else:
            self.dismiss(None)


class TextEdit(Popup):
    """Several lines of text. Dismisses with the text (possibly empty) or None."""

    BINDINGS = [Binding("ctrl+s", "save", "Save", priority=True)]

    def __init__(self, title: str, text: str = "", help_text: str = "", limit: int = 8000):
        super().__init__()
        self.title_text = title
        self.original = text
        self.help_text = help_text
        self.limit = limit

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box"):
            yield self.header(self.title_text)
            if self.help_text:
                yield Static(self.help_text, classes="popup-help", markup=False)
            yield TextArea(self.original, id="text-edit", soft_wrap=True, show_line_numbers=False,
                           tab_behavior="focus")
            yield Static("", classes="form-error", markup=False)
            with Horizontal(classes="form-buttons"):
                yield Button("Save", id="save", compact=True, variant="primary")
                yield Button("Cancel", id="cancel", compact=True)

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()
        self.call_after_refresh(self.refit)

    def refit(self) -> None:
        others = [self.query_one(".popup-head"), self.query_one(".form-error"),
                  self.query_one(".form-buttons")]
        if self.help_text:
            others.append(self.query_one(".popup-help"))
        self.fit_height(self.query_one(TextArea), others)

    @property
    def dirty(self) -> bool:
        return self.query_one(TextArea).text != self.original

    def action_save(self) -> None:
        text = self.query_one(TextArea).text
        if len(text) > self.limit:
            self.query_one(".form-error", Static).update(
                f"{len(text)} characters: the limit is {self.limit}. Shorten it.")
            self.call_after_refresh(self.refit)
            return
        self.dismiss(text)

    def action_cancel(self) -> None:
        if not self.dirty:
            self.dismiss(None)
            return
        self.app.run_worker(self._confirm(), exit_on_error=False)

    async def _confirm(self) -> None:
        choice = await self.app.push_screen_wait(with_back(Menu(
            "Unsaved changes", [Item("keep", "Keep editing"), Item("save", "Save"),
                                Item("discard", "Discard changes")], search=False)))
        if choice == "save":
            self.action_save()
        elif choice == "discard":
            self.dismiss(None)

    @on(Button.Pressed)
    def _button(self, event: Button.Pressed) -> None:
        if event.button.id == "save":
            self.action_save()
        else:
            self.action_cancel()


class Busy(Popup):
    """Shown while a network call runs. Esc cancels it."""

    def __init__(self, message: str, work, title: str = "Please wait"):
        super().__init__()
        self.title_text = title
        self.message = message
        self.work = work
        self.job: asyncio.Task | None = None

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box"):
            yield self.header(self.title_text)
            yield Static(self.message, classes="popup-help", markup=False)

    def on_mount(self) -> None:
        self.job = asyncio.create_task(self.work)
        self.job.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        if task.cancelled() or not self.is_attached:
            return
        error = task.exception()
        self.dismiss((error is None, task.result() if error is None else error))

    def action_cancel(self) -> None:
        if self.job:
            self.job.cancel()
        self.dismiss(None)
