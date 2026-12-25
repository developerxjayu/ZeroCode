"""The application: one screen that is the home page until a chat starts."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Markdown, Static, TextArea

from .. import attachments, reset
from ..agent import Agent, Event, PermissionRequest
from .. import plan as plan_module
from ..agent.prompts import CONTINUE, CUT_OFF
from ..paths import data_dir
from ..tools import github as github_tool
from ..providers import ModelUnavailable, ProviderClient, ProviderError, Registry
from ..providers.adapters import pick_level, thinking_capability
from ..providers.base import sees_images
from ..secrets import Secrets
from ..storage import Project, Session, StorageError, Store
from . import menus
from .editor import EditorScreen
from .popups import NARROW, with_back
from .text import count, sanitize, shorten
from .widgets import (AnswerItem, AnswerText, ChatLog, Chip, Composer, CopyChip, Note, Remark, StepGroup, Steps,
                      TabBar, ThoughtStep, ToolStep, TurnFooter, UserMessage, WorkBlock, files_text, logo, put,
                      short_model, split_turn, status_text)

log = logging.getLogger("zerocode")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
MAX_RENDERED = 200
MAX_ATTACHED = 4
MAX_TABS = 8
END_WINDOW = 1.5  # seconds in which a second End press quits
FLUSH = 0.12  # streamed text is drawn in batches this far apart: every draw lays the screen out again
TAB_NAME = 16
# How a run can end with work left to do.
RESUMABLE = ("cancelled", "error", "max_steps", "running")


class Parts:
    """The screen's fixed widgets, held by name: finding one by searching walks every item of the chat."""

    def __init__(self):
        self.tabbar = TabBar(id="tabbar")
        self.chat = ChatLog()
        self.setup = Chip("Add an API key to start  ›", id="setup", markup=False)
        self.box = Vertical(id="composer-box")
        self.attached = Chip("", id="attached", markup=False)
        self.plan = Chip("", id="plan", markup=False)
        self.queued = Chip("", id="queued", markup=False)
        for row in (self.attached, self.plan, self.queued):
            row.display = False  # shown once there is something to say; empty, they still take a line
        self.attach = Chip("+", id="attach", markup=False)
        self.composer = Composer(id="composer")
        self.action = Chip("", id="action", markup=False)
        self.mode = Chip("", id="chip-mode", markup=False)
        self.model = Chip("", id="chip-model", markup=False)
        self.provider = Chip("", id="chip-provider", markup=False)
        self.thinking_sep = Static(" · ", classes="sep")
        self.thinking = Chip("", id="chip-thinking", markup=False)
        self.status = Chip("", id="status", markup=False)
        self.latest = Chip("↓ Latest", id="latest", markup=False)
        self.usage = Static("", id="usage", markup=False)
        self.menu = Chip("", id="menu-hint", markup=False)


class MainScreen(Screen):
    def __init__(self):
        super().__init__()
        self.parts = Parts()

    def compose(self) -> ComposeResult:
        parts = self.parts
        yield parts.tabbar
        yield Static(id="top-space")
        yield Static(logo(), id="logo")
        yield parts.setup
        with Vertical(id="chat-area"):
            yield parts.chat
            yield parts.latest
        with Vertical(id="home-wrap"):
            with parts.box:
                yield parts.attached
                yield parts.plan
                yield parts.queued
                with Horizontal(id="input-row"):
                    yield parts.attach
                    yield parts.composer
                    yield parts.action
                with Horizontal(id="chips"):
                    yield parts.mode
                    yield Static(" · ", classes="sep")
                    yield parts.model
                    yield Static(" ", classes="sep wide-only")
                    yield parts.provider
                    yield parts.thinking_sep
                    yield parts.thinking
        yield Static(id="bottom-space")
        with Horizontal(id="statusbar"):
            yield parts.status
            yield parts.usage
            yield parts.menu

    def on_mount(self) -> None:
        self.add_class("home")
        self.parts.composer.focus()
        self.app.call_after_refresh(self.app.refresh_composer)

    def on_resize(self, event) -> None:
        self.set_class(event.size.height < 18, "short")
        self.set_class(event.size.width < NARROW, "narrow")
        self.app.call_after_refresh(self.app.refresh_composer)


class ZeroCodeApp(App):
    CSS_PATH = "styles.tcss"
    TITLE = "ZeroCode"
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("ctrl+p", "menu", "Menu", priority=True),
        Binding("ctrl+home", "menu_home", "Menu", priority=True),
        Binding("ctrl+o", "model", "Model", priority=True),
        Binding("ctrl+t", "thinking", "Thinking", priority=True),
        Binding("ctrl+n", "new_chat", "New chat", priority=True),
        Binding("ctrl+e", "steps", "Show steps", priority=True),
        Binding("ctrl+r", "continue", "Continue", priority=True),
        Binding("ctrl+g", "attach", "Attach", priority=True),
        Binding("ctrl+c", "stop_or_quit", "Stop", priority=True),
        # Esc reaches here when something other than the input has focus (a steps
        # line you tapped, say). Popups and the input handle Esc before this.
        Binding("escape", "escape_key", "Stop", show=False),
        # End twice quits, like ctrl+q. It has priority because the chat, once touched, would take
        # the key for its own scrolling; in the text box End still moves the cursor first.
        Binding("end", "end_key", "Quit", show=False, priority=True),
    ]

    def __init__(self, workdir: Path | None = None, client: ProviderClient | None = None,
                 store: Store | None = None, secrets: Secrets | None = None):
        super().__init__()
        directory = data_dir()
        self.store = store or Store(directory)
        self.secrets = secrets or Secrets(directory)
        self.registry = Registry(self.store, self.secrets, client)
        self.agent = Agent(self.store, self.registry, self._on_event, self._approve,
                           ask_user=self._ask_user)
        self.settings = self.store.load_settings()
        self.launch_dir = Path(workdir or Path.cwd()).resolve()
        self.session: Session | None = None
        self.project: Project | None = None
        self.mode = self.settings.default_mode
        self._draft_model: tuple | None = None
        self._draft_thinking: tuple | None = None
        self.running = False
        self._worker = None
        self._events: asyncio.Queue = asyncio.Queue()
        self._stop_armed = 0.0
        self._quit_armed = 0.0
        self._steps = (0, self.settings.ai.max_steps)
        self._activity = ""
        self._frame = 0
        self._outcome = ""
        self._stream = None  # writes into the answer that is arriving
        self._answer: AnswerItem | None = None
        self._thought: ThoughtStep | None = None
        self._group: StepGroup | None = None
        self._turn: list = []  # what this run has shown, folded away when it ends
        self._tools: dict[str, ToolStep] = {}
        self._hiccups: list[Note] = []  # warnings to take away once the model replies
        self._retry_note: Note | None = None
        self._buffer: list[str] = []  # streamed text not drawn yet
        self._flush_due = False
        self._join_next = False  # the next text carries on an answer that was cut off
        self.pending: list[dict] = []  # attachments for the next message
        self.resumable = False
        self.github_info: dict | None = None  # the connected GitHub profile, once loaded
        self.queued: list[tuple[str, list]] = []  # follow-ups typed while the agent works
        self._drafts: dict = {}  # unsent text per session (None: the new chat)
        self._looked_up: set = set()  # models whose inputs were asked for

    def get_default_screen(self) -> Screen:
        return MainScreen()

    def on_mount(self) -> None:
        self.theme = "textual-dark"
        github_tool.clean_login_folder(data_dir())  # left over from a crashed login
        self.run_worker(self._consume(), group="events")
        self.set_interval(0.12, self._tick)
        for warning in (self.store.warning, self.secrets.warning):
            if warning:
                self.warn(warning)
        self.refresh_composer()

    # -- helpers ----------------------------------------------------------
    @property
    def main(self) -> MainScreen:
        return self.screen_stack[0]

    def warn(self, message: str) -> None:
        self.notify(sanitize(self.secrets.redact(message)), severity="warning", timeout=8, markup=False)

    async def ask(self, screen):
        """Show a popup and wait for its result (only from a worker)."""
        return await self.push_screen_wait(screen)

    def flow(self, coroutine) -> None:
        async def guarded():
            try:
                await coroutine
            except StorageError as error:
                self.warn(str(error))
            except Exception as error:  # a broken dialog must not end the app
                log.exception("menu failed")
                self.warn(f"Something went wrong: {type(error).__name__}: {error}")
            self.refresh_composer()

        self.run_worker(guarded(), group="menus", exit_on_error=False)

    def update_settings(self, **changes) -> None:
        settings = self.store.load_settings()
        for name, value in changes.items():
            setattr(settings, name, value)
        self.store.save_settings(settings)
        self.settings = settings

    def default_model(self) -> tuple | None:
        value = self.store.load_settings().default_model
        return tuple(value) if value else None

    def draft_session(self) -> Session:
        """An unsaved session reflecting the home-screen choices."""
        session = Session("draft", "New chat", self.project.id if self.project else None,
                          str(self.workdir), self.mode)
        if self._draft_model:
            session.provider_id, session.model_id = self._draft_model
        if self._draft_thinking:
            session.thinking, session.level = self._draft_thinking
        return session

    @property
    def workdir(self) -> Path:
        if self.session:
            return Path(self.session.workdir)
        return Path(self.project.path) if self.project else self.launch_dir

    def selected_model(self) -> tuple | None:
        try:
            provider, model = self.registry.resolve(self.session or self.draft_session())
        except ModelUnavailable:
            return None
        return provider.id, model.id

    def thinking(self) -> tuple[str, str]:
        session = self.session or self.draft_session()
        return (session.thinking or self.settings.thinking,
                session.level or self.settings.thinking_level)

    def set_mode(self, mode: str) -> None:
        leaving_goal = self.mode == "goal" and mode != "goal"
        self.mode = mode
        if self.session:
            self.session.mode = mode
            self.store.save_session(self.session)
        if self.running:
            self.notify("Approvals are back on now. The rest applies from your next message."
                        if leaving_goal else f"{mode.title()} applies from your next message.", markup=False)
        self.refresh_composer()

    def set_model(self, provider_id: str, model_id: str) -> None:
        self.update_settings(last_model=[provider_id, model_id])
        if self.session:
            self.session.provider_id, self.session.model_id = provider_id, model_id
            self.store.save_session(self.session)
        else:
            self._draft_model = (provider_id, model_id)
        self.refresh_composer()

    def set_thinking(self, state: str, level: str) -> None:
        if self.session:
            self.session.thinking, self.session.level = state, level
            self.store.save_session(self.session)
        else:
            self._draft_thinking = (state, level)
        self.update_settings(thinking=state, thinking_level=level)
        self.refresh_composer()

    def refresh_composer(self) -> None:
        if not self.screen_stack or not isinstance(self.screen_stack[0], MainScreen):
            return
        parts = self.main.parts
        if not parts.mode.is_attached:
            return
        self.settings = self.store.load_settings()
        put(parts.mode, self.mode.title())
        for widget in (parts.mode, parts.box):
            widget.set_class(self.mode == "ask", "ask")
            widget.set_class(self.mode == "goal", "goal")
        pair = self.selected_model()
        provider = self.registry.get(pair[0]) if pair else None
        model_text = short_model(pair[1]) if pair else "Select model"
        state, level = self.thinking()
        model = provider.model(pair[1]) if provider else None
        capability = thinking_capability(provider, model) if model else None
        if capability and not capability.supported:
            thought, state = "", "auto"  # nothing to choose: take no room
        else:
            effort = pick_level(level, capability.levels) if capability else level
            if capability and not capability.levels:
                effort = "think:on"
            thought = {"auto": "think:auto", "off": "think:off", "on": effort}[state]
        width = max(self.size.width, 30)
        name = provider.name if provider else ""
        show_provider = width >= 64
        room = width - 26 - (len(name) if show_provider else 0)
        put(parts.model, shorten(model_text, max(room, 10)))
        put(parts.provider, name if show_provider else "")
        put(parts.thinking, thought)
        parts.thinking.display = parts.thinking_sep.display = bool(thought)
        parts.thinking.set_class(state == "on", "on")
        key = "ctrl+home" if self.settings.menu_key == "ctrl+home" else "ctrl+p"
        put(parts.menu, "☰ Menu" if width < NARROW else f"{key} menu")
        parts.setup.set_class(pair is None and not any(p.configured for p in self.registry.providers()), "needed")
        parts.attach.display = bool(model and sees_images(model))
        self.refresh_action()
        self.refresh_tabs()
        parts.attached.display = bool(self.pending)
        put(parts.attached, sanitize(" ".join(
            f"📎 {f['name']} ({attachments.describe_size(f['size'])})" for f in self.pending)))
        if model and model.inputs is None and provider.kind != "custom" and pair not in self._looked_up:
            self._looked_up.add(pair)  # chosen before images were detected: ask once
            self.run_worker(self._learn_inputs(*pair), group="lookup", exit_on_error=False)
        self._refresh_status()
        self.refresh_latest()

    def refresh_latest(self) -> None:
        """Offer "↓ Latest" while the reader is above the newest text."""
        if not self.screen_stack:  # closing down
            return
        main = self.main
        behind = main.has_class("chat") and main.parts.chat.behind
        if main.parts.latest.is_attached and main.parts.latest.display != behind:
            main.parts.latest.display = behind

    def on_chat_log_moved(self, message: ChatLog.Moved) -> None:
        self.refresh_latest()

    def on_copy_chip_copy(self, message: CopyChip.Copy) -> None:
        self.run_worker(self.copy_text(message.text), group="copy", exit_on_error=False)

    async def copy_text(self, text: str) -> None:
        self.copy_to_clipboard(text)  # the terminal's clipboard, where it supports one
        if await github_tool.copy_to_clipboard(text):
            self.notify("Copied.", timeout=2, markup=False)
        else:
            self.notify("Copy sent to the terminal. If nothing was copied, install Termux:API.",
                        timeout=5, markup=False)

    async def _learn_inputs(self, provider_id: str, model_id: str) -> None:
        try:
            await self.registry.fetch_model_config(provider_id, model_id)
        except (ProviderError, StorageError, OSError) as error:
            log.info("could not look up %s: %s", model_id, error)
            return
        self.refresh_composer()

    def can_continue(self) -> bool:
        return self.resumable and not self.running and self.session is not None

    # -- the tabs at the top ------------------------------------------------------
    def tab_sessions(self) -> list[Session]:
        """This project's most recent sessions, oldest first, always including the open one."""
        if self.project:
            found = self.store.sessions(self.project.id)
        else:
            found = [s for s in self.store.sessions()
                     if s.project_id is None and s.workdir == str(self.workdir)]
        recent = sorted(found, key=lambda s: s.updated, reverse=True)[:MAX_TABS]
        if self.session:
            recent = [self.session if s.id == self.session.id else s for s in recent]
            if all(s.id != self.session.id for s in recent):
                recent.append(self.session)
        return sorted(recent, key=lambda s: s.created)

    def tab_mark(self, session: Session) -> str:
        """● working, ⚠ waiting for you, ✗ failed, ■ stopped; nothing when all is well."""
        if self.session and session.id == self.session.id and self.running:
            return "⚠ " if self._activity.startswith("Waiting") else "● "
        return {"error": "✗ ", "cancelled": "■ ", "max_steps": "■ ",
                "running": "■ "}.get(session.meta.get("status", ""), "")

    def refresh_tabs(self) -> None:
        if not self.screen_stack or not isinstance(self.screen_stack[0], MainScreen):
            return
        bar = self.main.parts.tabbar
        if not bar.is_attached:
            return
        try:
            sessions = self.tab_sessions()
        except (StorageError, ValueError, OSError):
            return  # keep the tabs as they are
        tabs = [(s.id, self.tab_mark(s) + shorten(sanitize(s.title or "New chat"), TAB_NAME),
                 bool(self.session and s.id == self.session.id)) for s in sessions]
        if self.session is None:
            tabs.append(("", "New chat", True))
        self._tab_ids = bar.show(tabs)

    def open_tab(self, widget_id: str) -> None:
        session_id = getattr(self, "_tab_ids", {}).get(widget_id)
        if not session_id or (self.session and session_id == self.session.id):
            return
        try:
            session = self.store.session(session_id)
            if session is None:
                self.warn("That chat no longer exists.")
                self.refresh_tabs()
            else:
                self.open_session(session)
        except (StorageError, ValueError, OSError) as error:
            self.warn(f"Could not open that chat: {error}")

    def new_tab(self) -> None:
        if self.session is None and not self.running:  # already on an empty chat
            self.main.parts.composer.focus()
            return
        self.new_chat(self.project)

    # -- the button beside the text box ------------------------------------------
    ACTION_LABELS = {"send": "↑", "idle": "↑", "continue": "▶ Continue", "follow": "↳ Follow up",
                     "stop": "■ Stop"}

    def composer_text(self) -> str:
        try:
            return self.main.parts.composer.text.strip()
        except Exception:
            return ""

    def action_kind(self) -> str:
        """What the button does now: send, follow (queue while working), continue, stop or nothing."""
        has_input = bool(self.composer_text() or self.pending)
        if self.running:
            return "follow" if has_input else "stop"
        if has_input:
            return "send"
        return "continue" if self.can_continue() else "idle"

    def refresh_action(self) -> None:
        parts = self.main.parts
        if not parts.action.is_attached:
            return
        kind = self.action_kind()
        put(parts.action, self.ACTION_LABELS[kind])
        for name in self.ACTION_LABELS:
            parts.action.set_class(kind == name, name)
        parts.composer.placeholder = "Follow up..." if self.running else "Ask anything..."
        self.refresh_plan()
        parts.queued.display = bool(self.queued)
        if self.queued:
            first = shorten(self.queued[-1][0].replace("\n", " "), 50)
            more = f" (+{len(self.queued) - 1})" if len(self.queued) > 1 else ""
            put(parts.queued, sanitize(f"↳ Queued: {first}{more} · tap to take back"))

    def plan_items(self) -> list[dict]:
        return Agent.plan_of(self.session) if self.session else []

    def refresh_plan(self) -> None:
        """The one-line checklist strip above the text box."""
        strip = self.main.parts.plan
        if not strip.is_attached:
            return
        items = self.plan_items()
        strip.display = bool(items)
        if items:
            done, total = plan_module.counts(items)
            current = plan_module.current(items)
            put(strip, sanitize(f"☑ Plan {done}/{total}" + (f" · {shorten(current, 60)}" if current else
                                                            " · finished") + "  ›"))
            strip.set_class(not current, "finished")

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if isinstance(event.text_area, Composer) and self.screen is self.screen_stack[0]:
            self.refresh_action()

    def submit_input(self) -> None:
        composer = self.main.parts.composer
        self.on_composer_submitted(Composer.Submitted(composer.text.strip()))
        composer.focus()

    def _queue(self, text: str) -> None:
        if sum(len(f) for _, f in self.queued) + len(self.pending) > MAX_ATTACHED:
            self.warn(f"Only {MAX_ATTACHED} files can wait for the next message. Send or take back the queue first.")
            return
        files, self.pending = self.pending, []
        self.queued.append((text, files))
        self.main.parts.composer.clear()
        self.refresh_composer()

    def _unqueue(self) -> None:
        """Put queued follow-ups back in the text box, so nothing is sent by surprise."""
        if not self.queued:
            return
        texts = [t for t, _ in self.queued if t]
        for _, files in self.queued:
            self.pending = (files + self.pending)[:MAX_ATTACHED]
        self.queued = []
        composer = self.main.parts.composer
        composer.text = "\n\n".join(filter(None, texts + [composer.text.strip()]))
        composer.move_cursor(composer.document.end)
        self.refresh_composer()

    def _send_queued(self, status: str) -> None:
        """After a run: send the follow-ups if it finished, otherwise return them to the text box."""
        if not self.queued:
            return
        session = self.session
        if status != "done" or session is None or not self._model_ready(session):
            self._unqueue()
            self.notify("Your follow-up is back in the text box." if status != "done"
                        else "Your follow-up is in the text box.", markup=False)
            return
        text = "\n\n".join(t for t, _ in self.queued if t) or "See the attached file."
        files = [f for _, fs in self.queued for f in fs][:MAX_ATTACHED]
        self.queued = []
        self._start(session, text, files)

    def _refresh_status(self) -> None:
        parts = self.main.parts
        if not parts.status.is_attached:
            return
        narrow = self.size.width < NARROW
        steps, limit = self._steps
        progress = f"Steps: {steps} / {limit or 'Unlimited'}"
        if self.running:
            mark = SPINNER[self._frame % len(SPINNER)]
            armed = time.monotonic() < self._stop_armed
            stop = "esc again to stop" if armed else "" if narrow else "esc esc stops"
            status = " · ".join(filter(None, [f"{mark} {self._activity or 'Working'}", progress, stop]))
        elif self.session:
            status = " · ".join(filter(None, [self._outcome, progress if steps else "",
                                              self.project.name if self.project else ""])) or "Ready"
        else:
            where = str(self.workdir).replace(str(Path.home()), "~", 1)
            status = f"{self.project.name} · {where}" if self.project else where
        put(parts.status, sanitize(status), layout=False)  # a fixed-size line: the spinner only repaints it
        usage = ""
        meta = self.session.meta if self.session else {}
        if meta.get("tokens_in"):
            total = meta.get("tokens_in", 0) + meta.get("tokens_out", 0)
            percent = 100 * meta.get("context_tokens", 0) // max(meta.get("context_budget", 1), 1)
            mark = "~" if meta.get("estimated") else ""
            usage = f"ctx {percent}%" if narrow else f"{mark}{count(total)} tok · ctx {percent}%"
        put(parts.usage, usage)

    def _tick(self) -> None:
        if self.running:
            self._frame += 1
            self._refresh_status()

    # -- actions -------------------------------------------------------------
    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action in ("menu", "menu_home", "model", "thinking", "new_chat", "steps", "continue", "attach",
                      "escape_key"):
            return self.screen is self.screen_stack[0]
        if action == "end_key":  # the text box handles End itself and then reports the press
            return self.screen is self.screen_stack[0] and not isinstance(self.focused, Composer)
        if action == "stop_or_quit":
            return not isinstance(self.screen, EditorScreen)  # ctrl+c copies there
        return True

    async def action_quit(self) -> None:
        editor = next((s for s in self.screen_stack if isinstance(s, EditorScreen)), None)
        if editor and editor.dirty:
            if self.screen is editor:
                editor.action_close()  # asks before discarding
            return
        self.exit()

    def action_menu(self) -> None:
        self.flow(menus.main_menu(self))

    def action_menu_home(self) -> None:
        # Seeing this proves the terminal delivers Ctrl+Home, so advertise it.
        if self.settings.menu_key != "ctrl+home":
            self.update_settings(menu_key="ctrl+home")
        self.action_menu()

    def action_model(self) -> None:
        self.flow(menus.model_menu(self))

    def action_thinking(self) -> None:
        self.flow(menus.thinking_menu(self))

    def action_steps(self) -> None:
        """Open or close the most recent block of agent steps."""
        blocks = [w for w in self.main.parts.chat.flow.children if isinstance(w, (StepGroup, WorkBlock))]
        if blocks:
            blocks[-1].toggle()

    def action_escape_key(self) -> None:
        self.on_composer_stop()

    async def action_end_key(self) -> None:
        """End outside the text box: go to the newest text; twice quits."""
        self.main.parts.chat.follow()
        await self._count_end()

    async def _count_end(self) -> None:
        """End pressed twice within a moment quits, the same as ctrl+q."""
        now = time.monotonic()
        if now < self._quit_armed:
            self._quit_armed = 0.0
            await self.action_quit()
        else:
            self._quit_armed = now + END_WINDOW
            self.notify("Press End again to quit.", markup=False, timeout=END_WINDOW)

    async def on_composer_end_key(self) -> None:
        await self._count_end()

    def action_new_chat(self) -> None:
        self.new_chat(self.project)

    def action_continue(self) -> None:
        if self.can_continue() and self._model_ready(self.session):
            self._start(self.session, CONTINUE, [], "▶ Continue")

    def action_attach(self) -> None:
        if self.main.parts.attach.display or self.pending:
            self.flow(menus.attach_menu(self))
        else:
            self.notify("The selected model is not known to accept images.", markup=False)

    def add_attachment(self, item: dict) -> None:
        self.pending.append(item)
        self.refresh_composer()

    def action_stop_or_quit(self) -> None:
        if self.running:
            self.stop_agent()
        else:
            self.notify("Press ctrl+q to quit.", markup=False)

    def on_chip_pressed(self, message: Chip.Pressed) -> None:
        if self.screen is not self.screen_stack[0]:
            return
        if message.chip_id == "chip-mode":
            self.flow(menus.mode_menu(self))
        elif message.chip_id in ("chip-model", "chip-provider"):
            self.action_model()
        elif message.chip_id == "chip-thinking":
            self.action_thinking()
        elif message.chip_id == "menu-hint":
            self.action_menu()
        elif message.chip_id == "status" and self.running:
            self.stop_agent()
        elif message.chip_id == "action":
            kind = self.action_kind()
            if kind == "continue":
                self.action_continue()
            elif kind in ("send", "follow"):
                self.submit_input()
            elif kind == "stop":
                self.stop_agent()
        elif message.chip_id == "queued":
            self._unqueue()
        elif message.chip_id == "latest":
            self.main.parts.chat.follow()
        elif message.chip_id == "setup":
            self.flow(menus.providers_menu(self))
        elif message.chip_id == "plan":
            self.flow(menus.plan_menu(self))
        elif message.chip_id == "new-tab":
            self.new_tab()
        elif message.chip_id and message.chip_id.startswith("tab-"):
            self.open_tab(message.chip_id)
        elif message.chip_id in ("attach", "attached"):
            self.action_attach()

    def on_composer_cycle_mode(self) -> None:
        self.set_mode("ask" if self.mode == "build" else "build")

    def on_composer_stop(self) -> None:
        if not self.running:
            return
        if time.monotonic() < self._stop_armed:
            self.stop_agent()
        else:
            self._stop_armed = time.monotonic() + 3
            self._refresh_status()

    def stop_agent(self) -> None:
        if self._worker and self.running:
            self._activity = "Stopping"
            self._worker.cancel()

    # -- sessions -------------------------------------------------------------
    def may_change_session(self) -> bool:
        if self.running:
            self.warn("The agent is still working. Stop it first (esc esc).")
            return False
        return True

    def _draft_key(self):
        """A session's own id, or one slot per project for chats not started yet."""
        if self.session:
            return self.session.id
        return ("new", self.project.id if self.project else None)

    def _stash_draft(self) -> None:
        """Keep the unsent text of the session being left."""
        text = self.main.parts.composer.text
        if text.strip():
            self._drafts[self._draft_key()] = text
        else:
            self._drafts.pop(self._draft_key(), None)

    def _restore_draft(self) -> None:
        composer = self.main.parts.composer
        # Taken out of the store: it lives in the text box now, and is kept again only if you leave unsent.
        composer.text = self._drafts.pop(self._draft_key(), "")
        composer.move_cursor(composer.document.end)

    def new_chat(self, project: Project | None = None) -> bool:
        if not self.may_change_session():
            return False
        self._stash_draft()
        self.session, self.project = None, project
        self.pending, self.resumable = [], False
        self.mode = self.settings.default_mode
        self._draft_model = self._draft_thinking = None
        self._reset_view()
        self.main.remove_class("chat")
        self.main.add_class("home")
        self._restore_draft()
        self.refresh_composer()
        self.main.parts.composer.focus()
        return True

    def open_session(self, session: Session) -> bool:
        if not self.may_change_session():
            return False
        self._stash_draft()
        if not Path(session.workdir).is_dir():
            self.warn(f"The project folder is missing: {session.workdir}")
        # Removing every approval is never carried over silently from earlier.
        left_goal = session.mode == "goal" and not (self.session and self.session.id == session.id)
        if left_goal:
            session.mode = "build"
            self.store.save_session(session)
        self.pending = []
        self.resumable = session.meta.get("status") in RESUMABLE
        self.session = session
        self.project = self.store.project(session.project_id)
        self.mode = session.mode
        self._draft_model = self._draft_thinking = None
        self._reset_view()
        self._steps = (session.meta.get("steps", 0), self.settings.ai.max_steps)
        self._show_chat()
        self._render_history(session)
        if left_goal:
            self.main.parts.chat.flow.mount(Note(
                "This chat was in Goal mode and reopened in Build. Choose Goal again to continue "
                "without approvals.", "warn"))
        self._restore_draft()
        self.refresh_composer()
        if session.provider_id:
            try:
                self.registry.resolve(session)
            except ModelUnavailable as error:
                self.warn(str(error))
        return True

    def delete_session(self, session_id: str) -> None:
        self.store.delete_session(session_id)
        if self.session and self.session.id == session_id:
            self.new_chat(self.project)
        self._drafts.pop(session_id, None)

    def project_removed(self, project_id: str) -> None:
        if (self.project and self.project.id == project_id) or (
                self.session and self.session.project_id == project_id):
            self.new_chat()

    def provider_removed(self, provider_id: str) -> None:
        if self.session and self.session.provider_id == provider_id:
            # Changed in place: a running agent holds this same object.
            self.session.provider_id = self.session.model_id = None
        if self._draft_model and self._draft_model[0] == provider_id:
            self._draft_model = None
        self.settings = self.store.load_settings()
        self.refresh_composer()

    def _reset_view(self) -> None:
        self.main.parts.chat.clear()
        self._stream = self._answer = self._thought = self._group = self._retry_note = None
        self._turn, self._hiccups, self._buffer, self._tools = [], [], [], {}
        self._join_next = False
        self._steps = (0, self.settings.ai.max_steps)
        self._outcome = ""

    def _show_chat(self) -> None:
        self.main.remove_class("home")
        self.main.add_class("chat")
        self.main.parts.chat.anchor()

    def _render_history(self, session: Session) -> None:
        """Draw a saved chat the way it looked when each request had finished."""
        messages = self.store.messages(session.id)
        widgets: list = []
        items: list = []
        steps: Steps | None = None
        record = notice = None
        model, joined, started, ended = "", False, 0.0, 0.0

        def add_step(entry) -> None:
            nonlocal steps
            if steps is None:
                steps = Steps()
                items.append(steps)
            steps.append(entry)

        def close() -> None:
            """One request is complete: fold its work away above its answer."""
            nonlocal items, steps, record, notice, model, joined
            inner, answers, kept = split_turn(items)
            changes = files_text(notice.get("changes", [])) if notice else ""
            if inner or changes:
                seconds = record["seconds"] if record else max(ended - started, 0)
                widgets.append(WorkBlock(inner, seconds, changes))
            if answers:
                widgets.extend(AnswerText(answer.text) for answer in answers)
                widgets.append(TurnFooter(record["model"] if record else model, record or {},
                                          "\n\n".join(answer.text for answer in answers)))
            line = status_text(notice.get("status", ""), notice.get("steps", 0)) if notice else ""
            if line:
                widgets.append(Note(line))
            widgets.extend(Note(item.text, item.kind) for item in kept)
            items, steps, record, notice, model, joined = [], None, None, None, "", False

        if len(messages) > MAX_RENDERED:
            widgets.append(Note(f"{len(messages) - MAX_RENDERED} earlier messages are not shown."))
        for message in messages[-MAX_RENDERED:]:
            data = message.data
            if not started:
                started = message.created
            if message.kind == "user":
                if not data.get("hidden"):
                    close()
                    started = ended = message.created
                    widgets.append(UserMessage(data.get("display") or data["content"],
                                               [f["name"] for f in data.get("attachments") or []]))
                elif data.get("content") == CUT_OFF:
                    joined = True
            elif message.kind == "assistant":
                ended = message.created
                model = (data.get("source") or {}).get("model", model)
                if data.get("reasoning") and self.settings.show_reasoning:
                    add_step(ThoughtStep(sanitize(data["reasoning"])))
                if data.get("content"):
                    items.append(AnswerItem(sanitize(data["content"]), joined=joined))
                    steps, joined = None, False
            elif message.kind == "tool":
                ended = message.created
                title = data.get("title") or data.get("name", "tool")
                step = ToolStep(title, data.get("name", ""))
                step.finish(data.get("ok", False), title, data.get("content", ""), data.get("diff", ""))
                add_step(step)
            elif message.kind == "summary":
                items.append(Remark("— earlier context was compacted here —"))
                steps = None
            elif message.kind == "notice":
                notice = data
            elif message.kind == "turn":
                record = data
        if record and record.get("plan_open"):
            self.resumable = True  # it finished with checklist items left: Continue carries on
        close()
        self.main.parts.chat.flow.mount_all(widgets)

    # -- running the agent ------------------------------------------------------
    def on_composer_submitted(self, message: Composer.Submitted) -> None:
        if not message.text and not self.pending:
            return
        if self.running:
            self._queue(message.text)
            return
        session = self.session or self.draft_session()
        if not self._model_ready(session):
            return
        try:
            if self.session is None:
                draft = session
                session = self.store.create_session(draft.workdir, draft.mode, draft.project_id)
                session.provider_id, session.model_id = draft.provider_id, draft.model_id
                session.thinking, session.level = draft.thinking, draft.level
                self.store.save_session(session)
                self.session = session
        except StorageError as error:
            self.warn(str(error))
            return
        files, self.pending = self.pending, []
        self.main.parts.composer.clear()
        self._start(session, message.text or "See the attached file.", files)

    def _model_ready(self, session: Session) -> bool:
        try:
            self.registry.resolve(session)
        except ModelUnavailable as error:
            self.warn(str(error))  # the typed text stays in the composer
            self.action_model()
            return False
        return True

    def _start(self, session: Session, text: str, files: list, display: str | None = None) -> None:
        self._show_chat()
        flow = self.main.parts.chat.flow  # old warnings and errors have had their say
        stale = [w for w in flow.children if isinstance(w, Note) and w.kind in ("warn", "error")]
        if stale:
            flow.remove_children(stale)
        self._turn, self._hiccups, self._retry_note = [], [], None
        self._group, self._join_next = None, False
        self.running = True
        self._outcome, self._activity = "", "Thinking"
        self._stop_armed = 0
        limit = 0 if session.mode == "goal" else self.store.load_settings().ai.max_steps
        self._steps = (0, limit)
        self.refresh_composer()
        self._worker = self.run_worker(
            self.agent.run(session, text, files, display), group="agent", exit_on_error=False)

    def hard_reset(self) -> bool:
        if not self.may_change_session():
            return False
        try:
            reset.hard_reset(self.registry)
        except (StorageError, OSError) as error:
            self.warn(f"The reset did not finish: {error}")
            return False
        self.agent.grants.clear()
        self._looked_up.clear()
        self._drafts.clear()
        self.main.parts.composer.clear()
        self.settings = self.store.load_settings()
        self.new_chat(None)
        self.notify("ZeroCode has been reset.", markup=False)
        return True

    async def _approve(self, request: PermissionRequest) -> str:
        future = asyncio.get_running_loop().create_future()
        popup = menus.approval_popup(request)

        def answered(choice) -> None:
            if not future.done():
                future.set_result(choice or "deny")

        self.bell()
        self._activity = "Waiting for your approval"
        self.refresh_tabs()
        await self.push_screen(popup, answered)
        try:
            return await future
        except asyncio.CancelledError:
            if popup.is_attached:
                popup.dismiss(None)
            raise
        finally:
            self._activity = "Working"
            self.refresh_tabs()

    async def _show(self, popup):
        """Show a popup from the agent's task and wait for its result."""
        future = asyncio.get_running_loop().create_future()

        def answered(choice) -> None:
            if not future.done():
                future.set_result(choice)

        await self.push_screen(popup, answered)
        try:
            return await future
        except asyncio.CancelledError:
            if popup.is_attached:
                popup.dismiss(None)
            raise

    async def _ask_user(self, question: str, options: list) -> str | None:
        """The agent's question tool: choose an option or type an answer. None if dismissed."""
        self.bell()
        self._activity = "Waiting for your answer"
        self.refresh_tabs()
        try:
            while True:
                choice = await self._show(menus.question_popup(question, options))
                if choice is None:
                    return None
                if choice != menus.OWN_ANSWER:
                    answer = options[int(choice)]
                    break
                typed = await self._show(with_back(menus.answer_form(question)))  # ← to the options
                if typed is not None and typed["answer"].strip():
                    answer = typed["answer"].strip()
                    break  # Esc or an empty box goes back to the options
        finally:
            self._activity = "Working"
            self.refresh_tabs()
        await self._add_item(Remark(f"Q: {question}\nA: {answer}"))
        return answer

    def _on_event(self, event: Event) -> None:
        self._events.put_nowait((self.session.id if self.session else None, event))

    async def _consume(self) -> None:
        """Draw agent events in order, on the UI task."""
        while True:
            session_id, event = await self._events.get()
            try:
                if event.type == "done" or (self.session and session_id == self.session.id):
                    await self._draw(event)
            except Exception:
                log.exception("could not draw %s", event.type)

    async def _add_item(self, item, widget=None) -> None:
        """Show something new in the conversation; later steps start a new summary line."""
        self._group = None
        item.widget = widget or Note(item.text, item.kind)
        self._turn.append(item)
        await self.main.parts.chat.add(item.widget)

    async def _add_step(self, entry) -> None:
        if self._group is None:
            steps = Steps()
            group = StepGroup(steps)
            await self._add_item(steps, group)
            self._group = group
        await self._group.add(entry)

    async def _add_hiccup(self, text: str) -> Note:
        note = Note(text, "warn")
        self._hiccups.append(note)
        await self.main.parts.chat.add(note)
        return note

    async def _recovered(self) -> None:
        """The model is replying again: take the retry and rate-limit warnings away."""
        if not self._hiccups:
            return
        notes, self._hiccups, self._retry_note = self._hiccups, [], None
        attached = [note for note in notes if note.is_attached]
        if attached:
            await self.main.parts.chat.flow.remove_children(attached)

    def _later(self) -> None:
        if not self._flush_due:
            self._flush_due = True
            self.set_timer(FLUSH, self._flush)

    async def _flush(self) -> None:
        """Draw the streamed text that has arrived since the last time."""
        self._flush_due = False
        thought = self._thought
        if thought is not None and thought.widget is not None:  # only while its line is open
            thought.widget.body.update(thought.text)
        if self._buffer and self._stream is not None:
            text = "".join(self._buffer)
            self._buffer.clear()
            await self._stream.write(text)

    async def _end_message(self) -> None:
        await self._flush()
        stream, self._stream = self._stream, None
        if stream is not None:
            await stream.stop()
        self._answer = self._thought = None

    async def _fold(self, data: dict) -> None:
        """The run is over: tuck the work into one block above the answer."""
        record = data.get("turn")
        if not record:
            return
        chat = self.main.parts.chat
        inner, answers, kept = split_turn(self._turn)
        changes = files_text(data["changes"])
        self._turn, self._group = [], None
        with self.batch_update():
            block = None
            if inner or changes:
                # Someone reading the steps keeps them in view.
                reading = chat.behind or any(
                    isinstance(item, Steps) and item.widget is not None and item.widget.opened for item in inner)
                block = WorkBlock(inner, record["seconds"], changes, opened=reading)
            old = [item.widget for item in inner + kept if item.widget is not None and item.widget.is_attached]
            shown = [answer.widget for answer in answers if answer.widget is not None and answer.widget.is_attached]
            if block is not None:
                await chat.flow.mount(block, before=shown[0] if shown else None)
            if old:
                await chat.flow.remove_children(old)
            tail: list = []
            if answers:
                tail.append(TurnFooter(record["model"], record, "\n\n".join(a.text for a in answers)))
            line = status_text(data["status"], data["steps"])
            if line:
                tail.append(Note(line))
            tail.extend(Note(item.text, item.kind) for item in kept)
            if tail:
                await chat.flow.mount_all(tail)

    async def _draw(self, event: Event) -> None:
        data, kind = event.data, event.type
        if kind == "user_message":
            sent = UserMessage(data["text"], data.get("files"))
            self._turn, self._group = [], None
            await self.main.parts.chat.add(sent)
            if not data.get("continued"):  # Continue keeps the earlier work in view
                self.main.parts.chat.start_turn(sent)
        elif kind == "step":
            await self._end_message()
            self._steps = (data["step"], data["limit"])
            self._activity = "Thinking"
        elif kind == "text_delta":
            await self._recovered()
            text = sanitize(data["text"])
            if self._answer is None:
                self._answer = AnswerItem(text, joined=self._join_next)
                self._join_next = False
                widget = AnswerText()
                await self._add_item(self._answer, widget)
                self._stream = Markdown.get_stream(widget)
                await self._stream.write(text)
            else:
                self._answer.text += text
                self._buffer.append(text)
                self._later()
            self._activity = "Responding"
        elif kind == "reasoning_delta":
            await self._recovered()
            if not self.settings.show_reasoning:
                return
            if self._thought is None:
                self._thought = ThoughtStep()
                await self._add_step(self._thought)
            self._thought.text += sanitize(data["text"])
            self._later()
        elif kind == "stream_reset":
            answer, thought = self._answer, self._thought
            self._buffer.clear()
            await self._end_message()
            if answer is not None:
                self._turn = [item for item in self._turn if item is not answer]
                self._join_next = answer.joined
                await answer.widget.remove()
            if thought is not None and thought.owner is not None:
                group = thought.owner
                await group.discard(thought)
                if not group.entries:
                    self._turn = [item for item in self._turn if item is not group.steps]
            last = self._turn[-1] if self._turn else None
            self._group = last.widget if isinstance(last, Steps) else None
        elif kind == "assistant_message":
            await self._recovered()
            await self._end_message()
        elif kind == "tool_start":
            await self._recovered()
            if not data.get("subagent"):
                step = ToolStep(data["title"], data["name"])
                self._tools[data["id"]] = step
                await self._add_step(step)
            self._activity = shorten(data["title"], 30)
        elif kind == "tool_end":
            step = self._tools.pop(data["id"], None)
            if step is None:
                step = ToolStep(data["title"], data["name"])
                await self._add_step(step)
            step.finish(data["ok"], data["title"], data["output"], data["diff"])
        elif kind == "subagent_step":
            self._activity = shorten(f"{data['agent']}: {data['title']}", 30)
        elif kind == "retry":
            text = (f"Retry {data['attempt']}/{data['limit'] or '∞'} in {data['delay']:g}s: "
                    f"{data['text']}")
            if self._retry_note in self._hiccups:
                self._retry_note.update(sanitize(text))  # one line, however long it keeps trying
            else:
                self._retry_note = await self._add_hiccup(text)
            self._activity = "Retrying"
        elif kind == "compaction":
            if data["state"] == "start":
                self._activity = "Compacting context"
            else:
                await self._add_item(Remark(f"Compacted {data['messages']} earlier messages to save context."))
        elif kind == "plan":
            self.refresh_plan()  # the strip above the input is the one place the plan shows
        elif kind == "notice":
            self._join_next = self._join_next or bool(data.get("joins"))
            if data.get("transient"):
                await self._add_hiccup(data["text"])
            else:
                await self._add_item(Remark(data["text"], "warn"))
        elif kind == "error":
            await self._end_message()
            await self._add_item(Remark(data["text"], "error"))
        elif kind == "log":
            log.error("agent error", exc_info=data["error"])
        elif kind == "usage":
            await self._recovered()
            self._refresh_status()
        elif kind == "done":
            await self._end_message()
            await self._recovered()
            for step in self._tools.values():
                step.finish(False, step.label, "Interrupted.", "")
            self._tools = {}
            await self._fold(data)
            self.running = False
            plan_open = bool((data.get("turn") or {}).get("plan_open"))
            self.resumable = (data["status"] in RESUMABLE or plan_open) and data.get("resumable", True)
            self._outcome = {"done": "✓ Finished", "error": "✗ Failed", "cancelled": "■ Stopped",
                             "max_steps": "■ Step limit"}[data["status"]]
            self.refresh_composer()
            self._send_queued(data["status"])
