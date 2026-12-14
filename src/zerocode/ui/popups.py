"""Centred popup dialogs: menus, checklists, forms and confirmations."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

from rich.table import Table
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Select, Static
from textual.widgets.option_list import Option

from .text import sanitize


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

    def action_cancel(self) -> None:
        self.dismiss(None)

    def header(self, title: str) -> Horizontal:
        close = Static("esc", classes="popup-esc")
        return Horizontal(Static(sanitize(title), classes="popup-title", markup=False), close,
                          classes="popup-head")

    def on_click(self, event) -> None:
        # Tapping "esc" or outside the box goes back, for touch users.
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
                 body=None, search: bool = True, footer: str = "", guard: float = 0.0):
        super().__init__()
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
            yield Static(self.footer, classes="popup-help", markup=False)

    def on_mount(self) -> None:
        self._opened = time.monotonic()
        self.fill(self.selected)
        self.query_one(Input if self.search else OptionList).focus()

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
        self.query_one(".popup-help", Static).update(item.help if item and item.help else self.footer)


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

    def values(self) -> dict:
        return {f.key: str(self.query_one(f"#f-{f.key}").value) for f in self.fields}

    def save(self) -> None:
        values = self.values()
        error = self.validate(values) if self.validate else None
        if error:
            self.query_one(".form-error", Static).update(error)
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
