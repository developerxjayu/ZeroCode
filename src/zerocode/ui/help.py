"""The Help page: keys, menus, commands and where things are kept."""

from __future__ import annotations

from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Static

from .. import __version__
from ..config import PERMISSIONS, Settings
from ..paths import data_dir
from .popups import Popup, hint_for

KEYS = (
    ("enter", "send the message"),
    ("ctrl+j", "new line (shift+enter where the terminal supports it)"),
    ("esc esc", "stop the agent"),
    ("tab", "switch Build / Ask"),
    ("ctrl+r", "continue after a stop (same as the Continue button)"),
    ("ctrl+g", "attach a file (same as +)"),
    ("ctrl+p", "menu (ctrl+home where the terminal sends it)"),
    ("ctrl+o", "choose a model"),
    ("ctrl+t", "choose the thinking level"),
    ("ctrl+e", "show or hide the latest agent steps"),
    ("ctrl+n", "new chat (the + in the top bar does the same)"),
    ("ctrl+q", "quit"),
    ("end end", "quit (End twice, same as ctrl+q)"),
    ("esc", "close a popup or go back"),
)
MENU = (
    ("Chat", "new chat, resume or delete earlier ones"),
    ("Projects", "create projects, their sessions, files, editor and Custom Instruction"),
    ("GitHub", "your profile, Connect (browser login or token), GitHub permissions, shell access to the token"),
    ("Settings", "providers, AI Config, default model and agent, permissions, web search, general, "
                 "hard reset"),
    ("Help", "this page"),
)
TOOLS = (
    ("read, list", "look at files and folders"),
    ("glob, grep", "find files and text"),
    ("write, edit, patch", "create and change files (Build only)"),
    ("shell", "run a command (Build only)"),
    ("delegate", "give a task to a read-only subagent"),
    ("web_search", "search with Tavily or DuckDuckGo"),
    ("web_fetch", "read a web page or local server"),
    ("github_get, github_api", "read, or (asking first) change, GitHub through its API"),
    ("gh", "run the GitHub CLI (pkg install gh)"),
    ("question", "ask you a question with options or your own answer (not in Goal mode)"),
)
COMMANDS = (
    ("zerocode", "start in the current folder"),
    ("zerocode FOLDER", "start in that folder"),
    ("zerocode --no-mouse", "turn off touch, so tapping opens the keyboard"),
    ("zerocode --doctor", "print diagnostic information"),
    ("zerocode --version", "print the version"),
    ("zerocode --help", "list the command options"),
)


def _table(rows) -> Table:
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold", max_width=20)
    table.add_column()
    for left, right in rows:
        table.add_row(Text(left), Text(right))
    return table


class HelpScreen(Popup):
    BINDINGS = [
        Binding("up", "scroll(-1)", show=False, priority=True),
        Binding("down", "scroll(1)", show=False, priority=True),
        Binding("pageup", "scroll(-10)", show=False, priority=True),
        Binding("pagedown", "scroll(10)", show=False, priority=True),
    ]

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings

    def sections(self):
        yield f"ZeroCode {__version__}", Text(
            "A coding agent for your terminal. Ask for a change and it reads the project, edits files, "
            "runs commands and reports what actually happened.")
        yield "Keys", _table(KEYS)
        yield "Menu", _table(MENU)
        yield "Modes", _table((
            ("Build", "reads, edits and runs commands, asking where Permissions say so"),
            ("Ask", "read-only: explains and searches, changes nothing"),
            ("Goal", "never asks, retries without limit, works until done or stopped. Tap the mode "
                     "name to choose it. Settings set to Deny still apply.")))
        yield "Button beside the input", Text(
            "↑ sends. ▶ Continue shows when the agent stopped early and the box is empty; typing turns "
            "it into ↑. While the agent works it is ↳ Follow up (queued, sent when the run finishes) "
            "or ■ Stop. The top bar has a tab per chat of this project, and + for a new one.")
        yield "Plan checklist", Text(
            "For bigger tasks the agent makes a checklist and ticks steps off. The strip above the text "
            "box shows Plan 3/7 and the current step; tap it for the full list. It is "
            "kept even when the context is compacted. You cannot edit it: to change it, tell the agent. Settings → General "
            "→ Approve the plan first makes it wait for your go.")
        yield "Files and images", Text(
            "When the model accepts images, + appears beside the input. Choose from the phone "
            "(needs the Termux:API app and pkg install termux-api) or enter a path. Copies are kept "
            "in the project's attachments folder.")
        yield "Several API keys", Text(
            "Settings → API Providers → a provider → API Keys. When one key hits its limit, the "
            "next one is used.")
        yield "Chat screen", Text(
            "Tap the mode, model or thinking level under the input to change it. "
            "While the agent works, its steps are lines such as “+ 1 command, 2 thoughts”. When it "
            "finishes, they fold into “Worked for …” above the answer, with the changed files at the "
            "bottom; tap it (or press ctrl+e) to see them. Under each answer are the model, the tokens "
            "the whole task used and ⧉ Copy; code blocks have their own Copy. ↓ Latest jumps back to "
            "the newest text after you scroll up. At the top of a popup, ← goes back and ✕ closes it.")
        yield "Thinking level", Text(
            "When you choose a model, its supported levels are fetched and offered. "
            "“Default” lets the model decide.")
        yield "Tools the agent uses", _table(TOOLS)
        yield "Permissions now", _table(
            tuple((label, self.settings.permissions[name]) for name, (label, _) in PERMISSIONS.items()))
        yield "Web search", Text(
            "DuckDuckGo needs no key. For Tavily, add a key under Settings → Web Search.")
        yield "Commands", _table(COMMANDS)
        yield "Project instructions", Text("Put rules for the agent in an AGENTS.md file in the project.")
        yield "Your data", Text(f"Settings, chats, keys and logs are in {data_dir()}.")

    def compose(self) -> ComposeResult:
        with Vertical(classes="popup-box help-box"):
            yield self.header("Help")
            with VerticalScroll(classes="help-text"):
                for title, body in self.sections():
                    yield Static(Text(title, style="bold #7aa2f7"))
                    yield Static(body)
                    yield Static("")
            yield Static(hint_for("↑↓ scroll · esc back", self.close_mark), classes="popup-help")

    def on_mount(self) -> None:
        self.query_one(VerticalScroll).focus()

    def action_scroll(self, lines: int) -> None:
        self.query_one(VerticalScroll).scroll_relative(y=lines, animate=False)
