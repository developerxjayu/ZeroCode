"""The logo, the composer and the blocks that make up a conversation.

The conversation is kept light: what a folded block contains is held as plain
data and turned into widgets only while the block is open. Textual lays out
every widget on screen again whenever anything changes size, so widgets nobody
can see made typing, scrolling and streaming slow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from rich.syntax import Syntax
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.content import Content
from textual.message import Message
from textual.widgets import Collapsible, Markdown, Static, TextArea
from textual.widgets._markdown import MarkdownFence  # textual is pinned below 9

from .text import clean_diff, count, reveal, sanitize, shorten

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


def put(widget: Static, text: str, layout: bool = True) -> None:
    """Update a label only when its text changed; an update makes the screen lay out again."""
    if getattr(widget, "_shown_text", None) != text:
        widget._shown_text = text
        widget.update(text, layout=layout)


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


class CopyChip(Static):
    """A tappable "Copy"; the text is read when it is tapped."""

    class Copy(Message):
        def __init__(self, text: str):
            super().__init__()
            self.text = text

    def __init__(self, source: Callable[[], str], **kwargs):
        super().__init__("⧉ Copy", markup=False, **kwargs)
        self.source = source

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Copy(self.source()))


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


class CodeFence(MarkdownFence):
    """A code block with its own Copy."""

    def compose(self):
        yield CopyChip(lambda: self.code, classes="fence-copy")
        yield from super().compose()


class AnswerText(Markdown):
    """What the model wrote."""

    BLOCKS = {**Markdown.BLOCKS, "fence": CodeFence, "code_block": CodeFence}

    def __init__(self, text: str = ""):
        super().__init__(text, classes="assistant", open_links=False)


class Flow(Vertical):
    """The conversation, never shorter than the view.

    That keeps a short chat at the top of the screen. While ``turn`` is set it
    also leaves room below so the newest request can sit at the top and the
    reply grows underneath it.
    """

    def __init__(self):
        super().__init__(id="flow")
        self.turn = None
        self.natural = 0  # height of the text itself, without the room kept under a new request

    @property
    def turn_top(self) -> int:
        if self.turn is None or not self.turn.is_attached:
            return 0
        return max(self.turn.virtual_region.y - 1, 0)

    def get_content_height(self, container, viewport, width) -> int:
        natural = super().get_content_height(container, viewport, width)
        if natural != self.natural:
            self.natural = natural
            if isinstance(self.parent, ChatLog):
                self.parent.post_message(ChatLog.Moved())  # it may now reach below the view
        view = self.parent.size.height if self.parent else 0
        return max(natural, self.turn_top + view)


MAX_LIVE = 300  # items kept on screen; a very long run would otherwise grow without limit
KEEP_LIVE = 240
MAX_STEPS = 120  # steps kept inside one folded line
MAX_WORK = 150  # items drawn inside one open "Worked for" block


class ChatLog(VerticalScroll):
    """Scrolls the conversation; follows new text unless the user scrolls away."""

    class Moved(Message):
        """The view or the content changed size: "↓ Latest" may need showing or hiding."""

    def __init__(self):
        self.flow = Flow()
        self.hidden: Note | None = None
        self.hidden_count = 0
        self.sliding = False  # a new request is on its way to the top
        super().__init__(self.flow, id="log")

    @property
    def following(self) -> bool:
        return self.is_anchored and not self._anchor_released

    @property
    def behind(self) -> bool:
        """The reader has scrolled away and there is text below (empty room does not count)."""
        hidden = self.flow.natural - self.scroll_y - self.size.height
        return not self.sliding and not self.following and hidden > 1

    def hold(self) -> bool:
        """Stop following, so that opened content stays in view; says whether it was following."""
        was = self.following
        self.release_anchor()
        return was

    def follow(self) -> None:
        self.anchor()
        self._anchor_released = False

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self.post_message(self.Moved())

    def watch_virtual_size(self) -> None:
        self.post_message(self.Moved())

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
        self.sliding = True
        self.anchor()
        self.release_anchor()  # so that the move can be animated

        def measure() -> None:  # the message has a position only once laid out
            self.flow.refresh(layout=True)
            self.set_timer(0.05, slide)

        def slide() -> None:
            self.scroll_to(y=self.flow.turn_top, duration=0.25, release_anchor=False, force=True)
            # Follow the reply from here. A timer, not the animation's callback,
            # which never fires when there is nothing to move.
            self.set_timer(0.35, arrived)

        def arrived() -> None:
            self.sliding = False
            self.anchor()

        self.call_after_refresh(measure)


class Note(Static):
    def __init__(self, text: str, kind: str = "note"):
        self.kind = kind
        super().__init__(sanitize(text), markup=False, classes=f"note note-{kind}")


# -- steps: what is kept -----------------------------------------------------------
# Tool name → what it is called in the summary line.
STEP_KINDS = {"shell": "command", "write": "edit", "edit": "edit", "patch": "edit", "read": "read",
              "list": "read", "glob": "search", "grep": "search", "web_search": "web search",
              "web_fetch": "page", "delegate": "subagent", "question": "question", "todo": "plan"}
_ORDER = ("command", "edit", "read", "search", "web search", "page", "subagent", "question", "plan", "tool call",
          "thought")


class ToolStep:
    """One tool call. ``widget`` exists only while its block is open."""

    def __init__(self, title: str, name: str = ""):
        self.label = title
        self.step_kind = STEP_KINDS.get(name, "tool call")
        self.title = self._heading("⋯", title)
        self.failed = False
        self.ok: bool | None = None  # None while it runs
        self.output = self.diff = ""
        self.owner: StepGroup | None = None
        self.widget: ToolBlock | None = None

    @staticmethod
    def _heading(mark: str, title: str) -> str:
        return f"{mark} {shorten(reveal(title), 120)}"

    def finish(self, ok: bool, title: str, output: str, diff: str) -> None:
        stats = ""
        if diff:
            lines = diff.splitlines()
            added = sum(1 for x in lines if x.startswith("+") and not x.startswith("+++"))
            removed = sum(1 for x in lines if x.startswith("-") and not x.startswith("---"))
            stats = f"  +{added} -{removed}"
        self.title = self._heading("✓" if ok else "✗", title + stats)
        self.ok, self.failed = ok, not ok
        self.output, self.diff = output, diff
        if self.widget is not None:
            self.widget.draw()
        if self.owner is not None:
            self.owner.summarise()

    def make_widget(self, collapsed: bool) -> ToolBlock:
        self.widget = ToolBlock(self, collapsed)
        return self.widget


class ThoughtStep:
    """The reasoning a model showed before answering or calling a tool."""

    step_kind = "thought"
    failed = False

    def __init__(self, text: str = ""):
        self.text = text
        self.owner: StepGroup | None = None
        self.widget: Thought | None = None

    def make_widget(self, collapsed: bool) -> Thought:
        self.widget = Thought(self, collapsed)
        return self.widget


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


@dataclass
class Steps:
    """A run of steps between two pieces of answer text."""

    entries: list = field(default_factory=list)
    dropped: int = 0  # older steps no longer kept
    dropped_failed: int = 0
    widget: StepGroup | None = None

    def append(self, entry) -> list:
        """Add a step and return those dropped to make room."""
        self.entries.append(entry)
        gone = []
        while len(self.entries) > MAX_STEPS:
            gone.append(self.entries.pop(0))
            self.dropped += 1
            self.dropped_failed += bool(gone[-1].failed)
        return gone

    @property
    def failed(self) -> int:
        return self.dropped_failed + sum(entry.failed for entry in self.entries)


@dataclass
class AnswerItem:
    text: str = ""
    widget: AnswerText | None = None
    joined: bool = False  # carries on the text before it, which the output limit cut off


@dataclass
class Remark:
    text: str
    kind: str = "note"
    widget: Note | None = None


def split_turn(items: list) -> tuple[list, list, list]:
    """A finished request's items as (folded away, the answer, warnings that stay in view)."""
    texts = [item for item in items if isinstance(item, AnswerItem) and item.text.strip()]
    answers = texts[-1:]
    while answers and answers[0].joined and len(texts) > len(answers):
        answers.insert(0, texts[-len(answers) - 1])
    kept = [item for item in items if isinstance(item, Remark) and item.kind in ("warn", "error")]
    apart = {id(item) for item in answers + kept}
    inner = [item for item in items if id(item) not in apart
             and not (isinstance(item, AnswerItem) and not item.text.strip())]
    return inner, answers, kept


# -- steps: what is drawn ------------------------------------------------------------
class ToolBlock(Collapsible):
    """A summary line that expands to the output or diff."""

    def __init__(self, step: ToolStep, collapsed: bool = True):
        self.step = step
        self.body = Static("", markup=False, classes="tool-body")
        super().__init__(self.body, title=Content(step.title), collapsed=collapsed, classes="tool")
        self.draw()

    def draw(self) -> None:
        step = self.step
        self.title = Content(step.title)
        self.set_class(step.failed, "tool-failed")
        if step.ok is None:
            return
        if step.diff and step.ok:
            self.body.update(Syntax(sanitize(clean_diff(step.diff)[:20000]), "diff", theme="ansi_dark",
                                    word_wrap=True, background_color="default"))
        else:
            self.body.update(sanitize(step.output[:6000]) + ("\n…" if len(step.output) > 6000 else ""))


class Thought(Collapsible):
    def __init__(self, step: ThoughtStep, collapsed: bool = True):
        self.step = step
        self.body = Static(step.text, markup=False, classes="thinking-body")
        super().__init__(self.body, title="Thinking", collapsed=collapsed, classes="thinking")


class StepHeader(Static, can_focus=True):
    """A line that folds and unfolds. Tap it, or focus it and press Enter."""

    BINDINGS = [Binding("enter,space", "toggle", "Show steps", show=False)]

    class Toggle(Message):
        pass

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Toggle())

    def action_toggle(self) -> None:
        self.post_message(self.Toggle())


class Foldable(Vertical):
    """A header line over a body that is filled only while open."""

    def __init__(self, classes: str):
        self.opened = False
        self._was_following = False
        self.header = StepHeader("", markup=False, classes=f"{classes}-header")
        self.body = Vertical(classes=f"{classes}-body")
        self.body.display = False
        super().__init__(self.header, self.body, classes=classes)

    def set_open(self, opened: bool) -> None:
        raise NotImplementedError

    def toggle(self) -> None:
        log = next((a for a in self.ancestors if isinstance(a, ChatLog)), None)
        if not self.opened:
            # Otherwise a view pinned to the bottom scrolls the opened lines away.
            self._was_following = log.hold() if log else False
            self.set_open(True)
            self.call_after_refresh(self.header.scroll_visible, animate=False, top=True)
        else:
            self.set_open(False)
            if log and self._was_following:  # pick up where the reader was
                self.call_after_refresh(log.follow)

    def on_step_header_toggle(self, message: StepHeader.Toggle) -> None:
        message.stop()
        self.toggle()


class StepGroup(Foldable):
    """The "+ 1 command, 2 thoughts" line."""

    def __init__(self, steps: Steps | list | None = None):
        if not isinstance(steps, Steps):
            steps = Steps(list(steps or []))
        self.steps = steps
        super().__init__("steps")
        steps.widget = self
        for entry in steps.entries:
            entry.owner, entry.widget = self, None
        self.summarise()

    @property
    def entries(self) -> list:
        return self.steps.entries

    async def add(self, entry) -> None:
        entry.owner = self
        gone = self.steps.append(entry)
        if self.opened:
            await self.body.mount(entry.make_widget(collapsed=False))
        for oldest in gone:
            if oldest.widget is not None:
                await oldest.widget.remove()
                oldest.widget = None
        self.summarise()

    async def discard(self, entry) -> None:
        """Forget a step that a retry is about to redo."""
        if entry in self.entries:
            self.entries.remove(entry)
            if entry.widget is not None:
                await entry.widget.remove()
                entry.widget = None
        if self.entries:
            self.summarise()
        else:
            await self.remove()

    def summarise(self) -> None:
        text, _ = summary_text(self.entries)
        if self.steps.dropped:
            text += f" · {self.steps.dropped} older not shown"
        line = Text(f"{'−' if self.opened else '+'} {text}")
        if self.steps.failed:
            line.append(f" · {self.steps.failed} failed", style="#ed8796")
        if getattr(self, "_line", None) != line:
            self._line = line
            self.header.update(line)

    def set_open(self, opened: bool) -> None:
        self.opened = opened
        if opened:
            self.body.mount_all([entry.make_widget(collapsed=False) for entry in self.entries])
        else:
            self.body.remove_children()
            for entry in self.entries:
                entry.widget = None
        self.body.display = opened
        self.summarise()


def duration(seconds: float) -> str:
    if seconds < 1:
        return "<1s"
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


class WorkBlock(Foldable):
    """Everything done before the answer, folded into "Worked for 2m 14s"."""

    def __init__(self, items: list, seconds: float, changes: str = "", opened: bool = False):
        super().__init__("work")
        self.items, self.seconds, self.changes = items, seconds, changes
        self.start_open = opened  # the reader was looking at these steps when the run ended
        self.summarise()

    def on_mount(self) -> None:
        if self.start_open:
            self.set_open(True)

    def summarise(self) -> None:
        line = Text(f"{'▾' if self.opened else '▸'} Worked for {duration(self.seconds)}")
        failed = sum(item.failed for item in self.items if isinstance(item, Steps))
        if failed:
            line.append(f" · {failed} failed", style="#ed8796")
        self.header.update(line)

    def set_open(self, opened: bool) -> None:
        self.opened = opened
        if opened:
            widgets: list = []
            older = len(self.items) - MAX_WORK
            if older > 0:
                widgets.append(Note(f"{older} earlier items are not shown here. They are still saved in this chat."))
            for item in self.items[-MAX_WORK:]:
                if isinstance(item, Steps):
                    widgets.append(StepGroup(item))
                elif isinstance(item, AnswerItem):
                    widgets.append(AnswerText(item.text))
                else:
                    widgets.append(Note(item.text, item.kind))
            if self.changes:
                widgets.append(Note(self.changes, "changes"))
            self.body.mount_all(widgets)
        else:
            self.body.remove_children()
        self.body.display = opened
        self.summarise()


def short_model(name: str) -> str:
    """``google/gemini-2.5-flash`` → ``gemini-2.5-flash``: the maker's prefix costs a phone line."""
    return name.rsplit("/", 1)[-1] or name


class TurnFooter(Horizontal):
    """The model and tokens of one answer, and a Copy for it."""

    def __init__(self, model: str, record: dict, source: str | None):
        parts = [short_model(sanitize(model))]
        if record.get("tokens_in") or record.get("tokens_out"):
            mark = "~" if record.get("estimated") else ""
            parts.append(f"{mark}{count(record.get('tokens_in', 0))} in")
            parts.append(f"{count(record.get('tokens_out', 0))} out")
        widgets = [Static(" · ".join(parts), markup=False, classes="turn-info")]
        if source:
            widgets.append(CopyChip(lambda: source, classes="turn-copy"))
        super().__init__(*widgets, classes="turn-footer")


def status_text(status: str, steps: int) -> str:
    """Why a run ended, when it did not simply finish."""
    return {"cancelled": "Stopped by you.", "max_steps": f"Stopped at the step limit ({steps})."}.get(status, "")


def files_text(changes: list[dict]) -> str:
    if not changes:
        return ""
    lines = [f"Changed {len(changes)} file{'s' if len(changes) != 1 else ''}:"]
    lines += [f"  {c['action']:<8} {c['path']}  +{c['added']} -{c['removed']}" for c in changes]
    return "\n".join(lines)
