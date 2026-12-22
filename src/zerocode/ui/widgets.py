"""The logo, the composer and the blocks that make up a conversation."""

from __future__ import annotations

from rich.syntax import Syntax
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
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

    class EndKey(Message):
        pass

    def __init__(self, **kwargs):
        super().__init__(soft_wrap=True, show_line_numbers=False, compact=True,
                         highlight_cursor_line=False, placeholder="Ask anything...", **kwargs)

    async def _on_key(self, event: events.Key) -> None:
        key = event.key
        if key in ("enter", "ctrl+j", "shift+enter", "escape", "tab"):
            event.stop()
            event.prevent_default()
        if key == "enter":  # the app decides whether there is anything to send
            self.post_message(self.Submitted(self.text.strip()))
        elif key in ("ctrl+j", "shift+enter"):
            self.insert("\n")
        elif key == "escape":
            self.post_message(self.Stop())
        elif key == "tab":
            self.post_message(self.CycleMode())
        else:
            if key == "end":  # still moves the cursor; pressing it twice quits (see the app)
                self.post_message(self.EndKey())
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


class TabBar(Horizontal):
    """Tabs for the sessions of the current project, and a + that starts a new one."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.signature: tuple = ()
        self.mapping: dict[str, str] = {}
        self._count = 0

    def compose(self):
        yield HorizontalScroll(id="tab-list")
        yield Chip("+", id="new-tab", markup=False)

    def show(self, tabs: list[tuple[str, str, bool]]) -> dict[str, str]:
        """Draw (session id, label, active) tabs; returns {widget id: session id}. Unchanged tabs are kept."""
        signature = tuple(tabs)
        if signature == self.signature:
            return self.mapping
        self.signature = signature
        holder = self.query_one("#tab-list")
        holder.remove_children()
        ids, widgets, active = {}, [], None
        for session_id, text, is_active in tabs:
            self._count += 1
            name = f"tab-{self._count}"
            ids[name] = session_id
            tab = Chip(text, id=name, classes="tab active" if is_active else "tab", markup=False)
            widgets.append(tab)
            if is_active:
                active = tab
        holder.mount_all(widgets)
        if active is not None:
            self.call_after_refresh(holder.scroll_to_widget, active)
        self.mapping = ids
        return ids


class UserMessage(Static):
    def __init__(self, text: str, files: list | None = None):
        lines = [text] + [f"📎 {name}" for name in files or []]
        super().__init__(sanitize("\n".join(lines)), markup=False, classes="user-message")


class Flow(Vertical):
    """The conversation, never shorter than the view.

    That keeps a short chat at the top of the screen. While ``turn`` is set it
    also leaves room below so the newest request can sit at the top and the
    reply grows underneath it.
    """

    def __init__(self):
        super().__init__(id="flow")
        self.turn = None

    @property
    def turn_top(self) -> int:
        if self.turn is None or not self.turn.is_attached:
            return 0
        return max(self.turn.virtual_region.y - 1, 0)

    def get_content_height(self, container, viewport, width) -> int:
        natural = super().get_content_height(container, viewport, width)
        view = self.parent.size.height if self.parent else 0
        return max(natural, self.turn_top + view)


MAX_LIVE = 300  # items kept on screen; a very long run would otherwise grow without limit
KEEP_LIVE = 240
MAX_STEPS = 120  # steps kept inside one folded line


class ChatLog(VerticalScroll):
    """Scrolls the conversation; follows new text unless the user scrolls away."""

    def __init__(self):
        self.flow = Flow()
        self.hidden: Note | None = None
        self.hidden_count = 0
        super().__init__(self.flow, id="log")

    async def add(self, widget) -> None:
        await self.flow.mount(widget)
        await self._prune()

    async def _prune(self) -> None:
        """Drop the oldest items from the screen (never from the saved chat) in a long run."""
        children = list(self.flow.children)
        if len(children) <= MAX_LIVE:
            return
        if self.max_scroll_y - self.scroll_y > self.size.height * 2:
            return  # the reader is looking at something older: do not move it
        old = [c for c in children[:len(children) - KEEP_LIVE] if c is not self.flow.turn and c is not self.hidden]
        if not old:
            return
        self.hidden_count += len(old)
        text = f"{self.hidden_count} older items are not shown here. They are still saved in this chat."
        if self.hidden is None:
            self.hidden = Note(text)
            await self.flow.mount(self.hidden, before=0)
        else:
            self.hidden.update(sanitize(text))
        await self.flow.remove_children(old)

    def clear(self) -> None:
        self.flow.turn = None
        self.hidden, self.hidden_count = None, 0
        self.flow.remove_children()

    def start_turn(self, widget) -> None:
        """Slide a newly sent message up to the top of the view."""
        self.flow.turn = widget
        self.anchor()
        self.release_anchor()  # so that the move can be animated

        def measure() -> None:  # the message has a position only once laid out
            self.flow.refresh(layout=True)
            self.set_timer(0.05, slide)

        def slide() -> None:
            self.scroll_to(y=self.flow.turn_top, duration=0.25, release_anchor=False, force=True)
            # Follow the reply from here. A timer, not the animation's callback,
            # which never fires when there is nothing to move.
            self.set_timer(0.35, self.anchor)

        self.call_after_refresh(measure)


class Note(Static):
    def __init__(self, text: str, kind: str = "note"):
        super().__init__(sanitize(text), markup=False, classes=f"note note-{kind}")


class ToolBlock(Collapsible):
    """One tool call: a summary line that expands to the output or diff."""

    def __init__(self, title: str, name: str = ""):
        self.body = Static("", markup=False, classes="tool-body")
        self.label = title
        self.step_kind = STEP_KINDS.get(name, "tool call")
        self.failed = False
        self.group: StepGroup | None = None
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
        self.failed = not ok
        self.set_class(not ok, "tool-failed")
        if diff and ok:
            self.body.update(Syntax(sanitize(diff[:20000]), "diff", theme="ansi_dark",
                                    word_wrap=True, background_color="default"))
        else:
            self.body.update(sanitize(output[:6000]) + ("\n…" if len(output) > 6000 else ""))
        if self.group:
            self.group.summarise()


class Thought(Collapsible):
    """The reasoning a model showed before answering or calling a tool."""

    step_kind = "thought"
    failed = False

    def __init__(self, text: str = ""):
        self.body = Static(text, markup=False, classes="thinking-body")
        super().__init__(self.body, title="Thinking", collapsed=True, classes="thinking")


# Tool name → what it is called in the summary line.
STEP_KINDS = {"shell": "command", "write": "edit", "edit": "edit", "patch": "edit", "read": "read",
              "list": "read", "glob": "search", "grep": "search", "web_search": "web search",
              "web_fetch": "page", "delegate": "subagent", "question": "question", "todo": "plan"}
_ORDER = ("command", "edit", "read", "search", "web search", "page", "subagent", "question", "plan", "tool call",
          "thought")


def summary_text(entries: list) -> tuple[str, int]:
    """("1 command, 2 thoughts", number of failures) for a run of steps."""
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry.step_kind] = counts.get(entry.step_kind, 0) + 1
    parts = []
    for kind in _ORDER:
        number = counts.get(kind)
        if number:
            plural = kind + ("es" if kind.endswith(("ch",)) else "s")
            parts.append(f"{number} {kind if number == 1 else plural}")
    return ", ".join(parts), sum(entry.failed for entry in entries)


class StepHeader(Static, can_focus=True):
    """The "+ 1 command, 2 thoughts" line. Tap it, or focus it and press Enter."""

    BINDINGS = [Binding("enter,space", "toggle", "Show steps", show=False)]

    class Toggle(Message):
        pass

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Toggle())

    def action_toggle(self) -> None:
        self.post_message(self.Toggle())


class StepGroup(Vertical):
    """The work done between two pieces of answer text, folded into one line."""

    def __init__(self, entries: list | None = None):
        self.entries: list = []
        self.dropped = 0  # older steps removed from the screen
        self.dropped_failed = 0
        self.opened = False
        self.header = StepHeader("", markup=False, classes="steps-header")
        for entry in entries or []:
            self._adopt(entry)
        self.body = Vertical(*self.entries, classes="steps-body")
        super().__init__(self.header, self.body, classes="steps")
        self.body.display = False
        self.summarise()

    def _adopt(self, entry) -> None:
        self.entries.append(entry)
        entry.group = self

    async def add(self, entry) -> None:
        self._adopt(entry)
        entry.collapsed = not self.opened
        await self.body.mount(entry)
        while len(self.entries) > MAX_STEPS:
            oldest = self.entries.pop(0)
            self.dropped += 1
            self.dropped_failed += bool(oldest.failed)
            await oldest.remove()
        self.summarise()

    async def discard(self, entry) -> None:
        """Forget a step that a retry is about to redo."""
        if entry in self.entries:
            self.entries.remove(entry)
            await entry.remove()
        if self.entries:
            self.summarise()
        else:
            await self.remove()

    def summarise(self) -> None:
        text, failed = summary_text(self.entries)
        failed += self.dropped_failed
        if self.dropped:
            text += f" · {self.dropped} older not shown"
        line = Text(f"{'−' if self.opened else '+'} {text}")
        if failed:
            line.append(f" · {failed} failed", style="#ed8796")
        self.header.update(line)

    def set_open(self, opened: bool) -> None:
        self.opened = opened
        for entry in self.entries:
            entry.collapsed = not opened
        self.body.display = opened
        self.summarise()

    def on_step_header_toggle(self, message: StepHeader.Toggle) -> None:
        message.stop()
        if not self.opened:
            # Otherwise a view pinned to the bottom scrolls the opened steps away.
            for ancestor in self.ancestors:
                if isinstance(ancestor, ChatLog):
                    ancestor.release_anchor()
        self.set_open(not self.opened)
        if self.opened:
            self.call_after_refresh(self.header.scroll_visible, animate=False, top=True)


def changes_text(changes: list[dict], status: str, steps: int) -> str:
    heading = {"cancelled": "Stopped by you.", "max_steps": f"Stopped at the step limit ({steps})."}
    lines = [heading[status]] if status in heading else []
    if changes:
        lines.append(f"Changed {len(changes)} file{'s' if len(changes) != 1 else ''}:")
        lines += [f"  {c['action']:<8} {c['path']}  +{c['added']} -{c['removed']}" for c in changes]
    return "\n".join(lines)
