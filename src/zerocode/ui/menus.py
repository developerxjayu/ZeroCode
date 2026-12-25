"""The popup flows behind the command menu and the composer chips.

Each flow is a coroutine run in a worker. A sub-menu returns False when the
user pressed Escape, so its parent shows itself again, and True when the flow
is finished and every popup should close.
"""

from __future__ import annotations

import asyncio
import datetime
import shutil
from pathlib import Path

from rich.console import Group
from rich.syntax import Syntax
from rich.text import Text

from .. import attachments, config, projects
from ..agent import PermissionRequest
from .. import plan as plan_module
from ..paths import data_dir
from ..providers import Provider, ProviderError
from ..providers.adapters import pick_level, thinking_capability
from ..providers.base import THINKING_STYLES, validate_base_url
from ..secrets import mask
from ..storage import Session, StorageError
from ..tools import github as github_tool
from ..tools import web
from .editor import EditorScreen
from .help import HelpScreen
from .popups import (Busy, Checklist, Field, Form, Item, LoginPopup, Menu, TextEdit, comes_back,
                     own)
from .text import clean_diff, reveal, sanitize, shorten

BACK_HINT = "↑↓ move · enter select · esc back"


def when(stamp: float) -> str:
    moment = datetime.datetime.fromtimestamp(stamp)
    if moment.date() == datetime.date.today():
        return moment.strftime("%H:%M")
    return moment.strftime("%d %b")


async def confirm(app, title: str, action: str, detail: str = "") -> bool:
    choice = await app.ask(Menu(title, [Item("no", "Cancel"), Item("yes", action)],
                                body=detail or None, search=False, guard=0.2))
    return choice == "yes"


async def busy(app, message: str, work, title: str = "Please wait"):
    """Run a network call behind a popup. Returns the result or None."""
    outcome = await app.ask(Busy(message, work, title))
    if outcome is None:
        return None
    ok, value = outcome
    if ok:
        return value
    if isinstance(value, ProviderError):
        app.warn(value.message)
        return None
    if isinstance(value, attachments.AttachError):
        app.warn(str(value))
        return None
    raise value


PREVIEW_LIMIT = 60_000


def approval_popup(request: PermissionRequest) -> Menu:
    preview = reveal(request.preview) if request.preview else ""
    # A reason whose detail is the whole preview (a shell command) is not written out twice.
    parts = [Text(label if preview and preview in (reveal(detail), f"$ {reveal(detail)}")
                  else f"{label}: {shorten(reveal(detail), 300)}", style="bold")
             for label, detail in request.reasons]
    if not preview:
        parts.append(Text(shorten(reveal(request.title), 300)))  # which call this is about
    cut = False
    if preview:
        cut = len(preview) > PREVIEW_LIMIT
        if cut:
            half = PREVIEW_LIMIT // 2
            preview = (f"{preview[:half]}\n\n⚠ {len(preview) - PREVIEW_LIMIT} CHARACTERS ARE NOT SHOWN "
                       f"HERE ⚠\n\n{preview[-half:]}")
        lines = preview.count("\n") + 1 + len(preview) // 60
        if lines > 8:
            parts.append(Text(f"▼ long: scroll to read all of it (about {lines} lines)", style="bold yellow"))
        if preview.startswith("---"):
            # Header lines are only left out of a file change, where the reasons name the file.
            # Anywhere else (a search query shaped like a diff) every line is what will be sent.
            of_files = request.title.split(" ", 1)[0] in ("write", "edit", "patch")
            parts.append(Syntax(clean_diff(preview) if of_files else preview, "diff", theme="ansi_dark",
                                word_wrap=True,
                                background_color="default"))
        else:
            parts.append(Text(preview))
    items = [Item("once", "Allow once")]
    if request.can_remember:
        items.append(Item("session", "Allow for this session"))
    items.append(Item("deny", "Deny", section=" "))  # a gap, so a thumb does not slip from Allow
    risky = cut or not request.can_remember or any("Delet" in label for label, _ in request.reasons)
    return Menu("Permission needed", items, selected="deny" if risky else "once",
                body=Group(*parts), search=False, guard=0.5, footer="esc denies")


OWN_ANSWER = "own"


def question_popup(question: str, options: list) -> Menu:
    items = [Item(str(n), option) for n, option in enumerate(options)]
    items.append(Item(OWN_ANSWER, "Type your own answer…"))
    return Menu("Question from the agent", items, body=sanitize(question), search=False, guard=0.4,
                footer="↑↓ move · enter select · esc skips the question")


def answer_form(question: str) -> Form:
    return Form("Your answer", [Field("answer", "Answer", placeholder="type here")],
                help_text=sanitize(question)[:300], submit="Send")


# -- composer selectors ------------------------------------------------------
GOAL_WARNING = (
    "The agent will run every command without asking, including ones that delete files, anywhere "
    "Termux can reach. It retries without limit and works until the goal is done or you stop it "
    "(esc esc). A web page or file it reads could try to steer it, and a command can read "
    "anything your Termux user can, your saved keys included.")


async def mode_menu(app) -> None:
    choice = await app.ask(Menu("Agent", [
        Item("build", "Build", "reads, edits, runs"), Item("ask", "Ask", "read-only"),
        Item("goal", "Goal", "no approvals")],
        selected=app.mode, search=False, footer="tab switches Build / Ask"))
    if choice == "goal" and app.mode != "goal":
        if not await confirm(app, "Turn on Goal mode?", "Turn on Goal mode", GOAL_WARNING):
            return
    if choice:
        app.set_mode(choice)


# -- attachments --------------------------------------------------------------
PICKER_SETUP = (
    "To pick files from the phone:\n"
    "1. Install the Termux:API app from the same place as Termux (F-Droid or GitHub).\n"
    "2. Run: pkg install termux-api\n"
    "3. If the picker does not open, allow Termux:API to display over other apps.\n\n"
    "Or choose “Enter a file path” (run termux-setup-storage once to reach ~/storage).")


async def attach_menu(app) -> None:
    from .app import MAX_ATTACHED

    items = []
    if len(app.pending) < MAX_ATTACHED:
        items.append(Item("pick", "Choose from phone",
                          "Android picker" if attachments.picker_available() else "needs setup"))
        items.append(Item("path", "Enter a file path"))
    if app.pending:
        items.append(Item("clear", "Remove attachments", f"{len(app.pending)}"))
    footer = f"Saved in the project's {attachments.FOLDER}/ folder"
    choice = await app.ask(Menu("Attach", items, search=False, footer=footer))
    if choice == "clear":  # the copies stay in the project
        app.pending = []
        app.refresh_composer()
    elif choice == "path":
        await attach_path(app)
    elif choice == "pick" and not attachments.picker_available():
        await app.ask(Menu("File picker", [Item("ok", "OK")], search=False, body=PICKER_SETUP))
    elif choice == "pick":
        root, redact = app.workdir, app.secrets.redact

        async def pick_and_save():
            picked = await attachments.pick()
            try:
                return attachments.save(root, picked, redact=redact)
            finally:
                picked.unlink(missing_ok=True)

        item = await busy(app, "Choose a file in the Android picker, then come back here. "
                               "Closed it without choosing? Tap ✕.", pick_and_save(), "Waiting for a file")
        if item:
            app.add_attachment(item)


async def attach_path(app) -> None:
    added = []

    def validate(values):
        raw = values["path"].strip().strip("'\"")
        if not raw:
            return "Enter the path of a file."
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = app.workdir / path
        try:
            added.append(attachments.save(app.workdir, path, path.name, app.secrets.redact))
        except (attachments.AttachError, OSError) as error:
            return str(error)

    await app.ask(Form("Attach a file", [
        Field("path", "File path", placeholder="~/storage/downloads/photo.jpg")],
        validate=validate, submit="Attach"))
    if added:
        app.add_attachment(added[0])


async def model_menu(app, for_default: bool = False) -> None:
    current = app.default_model() if for_default else app.selected_model()
    items = []
    for provider, models in app.registry.enabled_models():
        for model in models:
            key = f"{provider.id}\n{model.id}"
            items.append(Item(key, model.id, "✓" if current == (provider.id, model.id) else "",
                              section=provider.name.upper()))
    if for_default and items:
        items.insert(0, Item("none", "No default (use the last model)"))
    items.append(Item("providers", "Manage providers…", section=" "))
    selected = f"{current[0]}\n{current[1]}" if current else None
    footer = BACK_HINT if len(items) > 1 else "No models are enabled yet. Set up a provider first."
    choice = await app.ask(Menu("Default model" if for_default else "Select model", items,
                                selected=selected, footer=footer))
    if choice == "providers":
        await providers_menu(app)
    elif choice == "none":
        app.update_settings(default_model=None)
    elif choice:
        provider_id, model_id = choice.split("\n", 1)
        if for_default:
            app.update_settings(default_model=[provider_id, model_id])
        else:
            app.set_model(provider_id, model_id)
        capability = await configure_model(app, provider_id, model_id)
        if capability and capability.supported:
            await thinking_menu(app, (provider_id, model_id), for_default)
    app.refresh_composer()


async def configure_model(app, provider_id: str, model_id: str):
    """Fetch a model's thinking levels and limits behind a popup."""
    capability = await busy(app, f"Fetching AI config for {model_id}…",
                            app.registry.fetch_model_config(provider_id, model_id),
                            "Fetching AI config")
    app.refresh_composer()
    return capability


LEVEL_NAMES = {"minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High",
               "xhigh": "Extra high", "max": "Max"}


def current_model(app, pair):
    provider = app.registry.get(pair[0]) if pair else None
    model = provider.model(pair[1]) if provider else None
    return (provider, model) if model else (None, None)


@comes_back
async def thinking_menu(app, pair=None, for_default: bool = False) -> None:
    pair = pair or app.selected_model()
    provider, model = current_model(app, pair)
    if model is None:
        app.warn("Select a model first.")
        return
    if model.thinking is None and provider.kind != "custom":
        await configure_model(app, *pair)
    while True:
        provider, model = current_model(app, pair)
        if model is None:
            return
        capability = thinking_capability(provider, model)
        mode, level = app.thinking()
        default = f" · {capability.default}" if capability.default else ""
        items = [Item("auto", "Default", f"model decides{default}")]
        if capability.supported:
            if capability.can_disable:
                items.append(Item("off", "Off", "no thinking"))
            items += [Item(f"on:{name}", LEVEL_NAMES[name]) for name in capability.levels]
            if not capability.levels:
                items.append(Item(f"on:{level}", "On"))
        items.append(Item("fetch", "⟳ Fetch again", f"from {capability.source}"))
        selected = f"on:{pick_level(level, capability.levels)}" if mode == "on" else mode
        note = BACK_HINT if capability.supported else capability.note
        choice = await app.ask(own(Menu(f"Thinking level · {shorten(model.id, 30)}", items,
                                    selected=selected, search=False, footer=note)))
        if choice == "fetch":
            await configure_model(app, *pair)
            continue
        if choice:
            state, _, picked = choice.partition(":")
            if for_default:
                app.update_settings(thinking=state, thinking_level=picked or level)
            else:
                app.set_thinking(state, picked or level)
        return


# -- main menu ----------------------------------------------------------------
@comes_back
async def main_menu(app) -> None:
    selected = "chat"
    while True:
        choice = await app.ask(own(Menu("Menu", [
            Item("chat", "Chat", "new · history", section="Go to"),
            Item("projects", "Projects", "files · sessions", section="Go to"),
            Item("github", "GitHub", "token · gh", section="Go to"),
            Item("settings", "Settings", "providers · AI", section="Go to"),
            Item("help", "Help", "keys · commands", section="Go to"),
        ], selected=selected, footer=f"{BACK_HINT} · ctrl+q quit")))
        if choice is None:
            return
        selected = choice
        if choice == "help":
            await app.ask(HelpScreen(app.settings))
            continue
        handler = {"chat": chat_menu, "projects": projects_menu, "github": github_menu,
                   "settings": settings_menu}[choice]
        if await handler(app):
            return


def session_items(app, sessions: list[Session], show_project: bool) -> list[Item]:
    names = {p.id: p.name for p in app.store.projects()}
    items = []
    for session in sessions:
        project = names.get(session.project_id) if show_project else None
        hint = f"{project} · {when(session.updated)}" if project else when(session.updated)
        current = "● " if app.session and app.session.id == session.id else ""
        items.append(Item(session.id, current + session.title, hint, section="Previous"))
    return items


async def session_actions(app, session_id: str) -> bool:
    """Resume or delete one conversation. True when resumed."""
    session = app.store.session(session_id)
    if session is None:
        return False
    choice = await app.ask(Menu(shorten(session.title, 40), [
        Item("resume", "Resume"), Item("delete", "Delete")], search=False))
    if choice == "resume":
        return app.open_session(session)
    if choice == "delete" and app.may_change_session():
        if await confirm(app, "Delete conversation?", "Delete permanently", session.title):
            app.delete_session(session.id)
    return False


@comes_back
async def chat_menu(app) -> bool:
    selected = None
    while True:
        items = [Item("new", "+ New Chat")] + session_items(app, app.store.sessions(), True)
        choice = await app.ask(own(Menu("Chat", items, selected=selected, footer=BACK_HINT)))
        if choice is None:
            return False
        selected = choice
        if choice == "new":
            return app.new_chat()
        if await session_actions(app, choice):
            return True


# -- github ---------------------------------------------------------------------
GITHUB_INTRO = (
    "Connect GitHub so the agent can work with your repositories: read code and issues, open pull "
    "requests, comment, and manage releases and Actions. Reading public data works without "
    "connecting. Anything that changes GitHub asks you first (Permissions below).")
CONNECT_HELP = (
    "Browser login is the easiest: ZeroCode starts it for you, shows a code, and you approve it on "
    "github.com. It needs the GitHub CLI (pkg install gh). Or paste an access token you created "
    "yourself.")
VIA = {"browser": "browser login", "token": "an access token", "gh": "the gh login"}


def profile_text(app, token: str, info: dict | None) -> str:
    if not token:
        return GITHUB_INTRO
    if not info:
        return (f"A token ({mask(token)}) is saved, but GitHub did not return your profile (see the "
                "message). If it was rejected, disconnect and connect again; otherwise use Refresh.")
    lines = [f"{info['name']} (@{info['login']})" if info["name"] else f"@{info['login']}"]
    if info["bio"]:
        lines.append(shorten(info["bio"].replace("\n", " "), 120))
    extra = " · ".join(filter(None, [info["company"], info["location"]]))
    if extra:
        lines.append(extra)
    stats = []
    if info["repos"] is not None:
        stats.append(f"{info['repos']} public repos")
    if info["followers"] is not None:
        stats.append(f"{info['followers']} followers")
    if info["plan"]:
        stats.append(f"{info['plan'].title()} plan")
    if stats:
        lines.append(" · ".join(stats))
    via = VIA.get(app.store.get("github_via", ""), "")
    lines.append(f"Signed in with {via or 'a token'} ({mask(token)})")
    if info["scopes"] is not None:
        lines.append("Access: " + (info["scopes"] or "none"))
    else:
        lines.append("Access: fine-grained token (limited to the repositories you chose)")
    repo = github_tool.detect_repo(app.workdir)
    if repo:
        lines.append(f"Project repository: {repo}")
    return sanitize("\n".join(lines))


async def load_profile(app, token: str) -> None:
    app.github_info = await busy(app, "Loading your GitHub profile…",
                                 github_tool.profile(token, app.registry.client.transport), "GitHub")


@comes_back
async def github_menu(app) -> bool:
    selected, tried = None, False
    while True:
        token = app.secrets.get("github")
        if not token:
            app.github_info, tried = None, False
        elif app.github_info is None and not tried:
            tried = True
            await load_profile(app, token)
        policy = app.settings.permissions
        items = [Item("permissions", "Permissions",
                      f"read {policy['github_read']} · change {policy['github_write']}")]
        if token:
            items.append(Item("refresh", "Refresh profile"))
        footer = f"GitHub CLI: {'found' if shutil.which('gh') else 'not installed (pkg install gh)'} · esc back"
        choice = await app.ask(own(Menu(
            "GitHub", items, selected=selected, search=False, body=profile_text(app, token, app.github_info),
            footer=footer, button=("Disconnect", "disconnect") if token else ("Connect", "connect"))))
        if choice is None:
            return False
        selected = choice
        if choice == "permissions":
            await github_permissions(app)
        elif choice == "refresh":
            if token:
                await load_profile(app, token)
        elif choice == "connect":
            await connect_github(app)
            tried = False
        elif choice == "disconnect" and await confirm(
                app, "Disconnect GitHub?", "Disconnect",
                "The token is removed from ZeroCode. To revoke it on GitHub too, remove the app or "
                "token at github.com/settings/applications (or /settings/tokens)."):
            app.secrets.delete("github")
            app.store.set("github_via", "")
            app.github_info = None


SHELL_TOKEN_HELP = (
    "ON: git push and pull work inside shell commands, but every shell command (and any script it "
    "runs) can then read your token and send it anywhere. Use a fine-grained token limited to the "
    "repositories you need. OFF: only the GitHub tools use the token.")


@comes_back
async def github_permissions(app) -> None:
    selected = None
    while True:
        policy = app.settings.permissions
        shell = app.settings.github_shell
        items = [Item(name, config.PERMISSIONS[name][0], policy[name].upper())
                 for name in ("github_read", "github_write", "github_delete")]
        items.append(Item("shell", "Shell commands may use the token", "ON" if shell else "OFF",
                          section="Git in the shell", help=SHELL_TOKEN_HELP))
        choice = await app.ask(own(Menu(
            "GitHub permissions", items, selected=selected, search=False,
            footer="enter cycles allow → ask → deny (delete: ask → deny). In Goal mode nothing asks.")))
        if choice is None:
            return
        selected = choice
        if choice == "shell":
            app.update_settings(github_shell=not shell)
            continue
        values = config.permission_choices(choice)
        policy[choice] = values[(values.index(policy[choice]) + 1) % len(values)]
        app.update_settings(permissions=policy)


async def connect_github(app) -> None:
    items = [Item("browser", "Browser login", "recommended"), Item("token", "Access token", "paste one")]
    if shutil.which("gh"):
        items.append(Item("gh", "Use my gh login", "gh auth token"))
    choice = await app.ask(Menu("Connect GitHub", items, search=False, body=CONNECT_HELP, footer=BACK_HINT))
    if choice == "browser":
        await browser_connect(app)
    elif choice == "token":
        await set_github_token(app)
    elif choice == "gh":
        imported = await busy(app, "Asking gh for its token…", github_tool.token_from_gh())
        if imported:
            save_github_token(app, imported, "gh")


def save_github_token(app, token: str, via: str) -> None:
    app.secrets.set("github", token)
    app.store.set("github_via", via)
    app.github_info = None


async def browser_connect(app) -> None:
    """GitHub's device login, run by gh with every question answered for the user."""
    folder = data_dir() / "gh-login"

    async def opener(code: str) -> str:
        if await github_tool.open_login_page():
            return "Opened your browser. Paste the code there and approve."
        return "Could not open a browser from here. Open github.com/login/device yourself."

    async def copier(code: str) -> str:
        app.copy_to_clipboard(code)  # the terminal's clipboard, where it supports one
        if await github_tool.copy_to_clipboard(code):
            return "Code copied."
        return "Copy requested. If nothing was copied, select the code and copy it by hand."

    popup = LoginPopup(opener, copier)

    async def on_code(code: str, url: str) -> None:
        popup.set_code(code, url)  # show it at once; copying can be slow without Termux:API
        if await github_tool.copy_to_clipboard(code):
            popup.set_code(code, url, "The code is already copied.")

    async def work() -> None:
        try:
            token = await github_tool.browser_login(folder, on_code)
            outcome = ("ok", token)
        except ProviderError as error:
            outcome = ("error", error.message)
        except Exception as error:  # never leave the popup waiting on a login that has failed
            outcome = ("error", f"The login failed ({type(error).__name__}).")
        if popup.is_attached:
            popup.dismiss(outcome)

    job = asyncio.create_task(work())
    try:
        outcome = await app.ask(popup)
    finally:
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
    if outcome is None:
        return
    kind, value = outcome
    if kind == "ok" and github_tool.valid_token(value):
        save_github_token(app, value, "browser")
        app.notify("Connected to GitHub.", markup=False)
    else:
        app.warn(value if kind == "error" else "GitHub did not return a usable token.")


async def set_github_token(app) -> None:
    saved = []

    def validate(values):
        token = values["token"].strip()
        if not github_tool.valid_token(token):
            return "That does not look like a token (no spaces, at least 20 characters)."
        try:
            save_github_token(app, token, "token")
        except OSError as error:
            return str(error)
        saved.append(token)

    await app.ask(Form("GitHub token", [Field("token", "Access token", password=True,
                                              placeholder="ghp_… or github_pat_…")],
                       validate=validate, submit="Save"))


# -- projects -------------------------------------------------------------------
async def new_project(app) -> None:
    created = []

    def validate(values):
        try:
            created.append(projects.create_project(
                app.store, app.settings.workspace, values["name"], values["description"]))
        except (projects.ProjectError, StorageError) as error:
            return str(error)

    await app.ask(Form("New project", [
        Field("name", "Project name", placeholder="my-game"),
        Field("description", "Description (optional)")],
        help_text=f"Created in {app.settings.workspace}", validate=validate, submit="Create"))
    if created:
        verb = "Added existing folder" if created[0].adopted else "Created"
        app.notify(f"{verb} {created[0].path}", markup=False)


@comes_back
async def projects_menu(app) -> bool:
    selected = None
    while True:
        items = [Item("new", "+ New Project")]
        items += [Item(p.id, p.name, shorten(p.description, 24) or when(p.updated), section="Projects",
                       help=p.path) for p in app.store.projects()]
        choice = await app.ask(own(Menu("Projects", items, selected=selected, footer=BACK_HINT)))
        if choice is None:
            return False
        selected = choice
        if choice == "new":
            await new_project(app)
        elif await project_menu(app, choice):
            return True


@comes_back
async def project_menu(app, project_id: str) -> bool:
    selected = None
    while True:
        project = app.store.project(project_id)
        if project is None:
            return False
        choice = await app.ask(own(Menu(project.name, [
            Item("sessions", "Sessions"), Item("files", "Files"),
            Item("custom", "Custom Instruction", "set" if project.instructions.strip() else "empty"),
            Item("delete", "Delete Project")],
            selected=selected, body=project.description or None, footer=project.path, search=False)))
        if choice is None:
            return False
        selected = choice
        if choice == "sessions" and await sessions_menu(app, project):
            return True
        if choice == "files":
            if Path(project.path).is_dir():
                await files_menu(app, Path(project.path), project.name)
            else:
                app.warn(f"The folder no longer exists: {project.path}")
        if choice == "custom":
            await custom_instruction(app, project)
        if choice == "delete" and await delete_project_menu(app, project):
            return False


async def custom_instruction(app, project) -> None:
    """Instructions given to the agent in every chat of this project, kept in ZeroCode."""
    text = await app.ask(TextEdit(
        "Custom Instruction", project.instructions,
        "Sent to the agent in every chat of this project, after AGENTS.md. Applies from the next message."))
    if text is not None and text != project.instructions:
        app.store.set_project_instructions(project.id, text.strip())
        app.notify("Custom Instruction saved." if text.strip() else "Custom Instruction cleared.",
                   markup=False)


@comes_back
async def sessions_menu(app, project) -> bool:
    selected = None
    while True:
        items = [Item("new", "+ New Session")] + session_items(app, app.store.sessions(project.id), False)
        choice = await app.ask(own(Menu(f"{project.name} · Sessions", items, selected=selected,
                                    footer=BACK_HINT)))
        if choice is None:
            return False
        selected = choice
        if choice == "new":
            return app.new_chat(project)
        if await session_actions(app, choice):
            return True


async def delete_project_menu(app, project) -> bool:
    if not app.may_change_session():
        return False
    reason = projects.deletable_reason(app.store, project, app.settings.workspace)
    items = [Item("no", "Cancel"), Item("forget", "Remove from ZeroCode", "keeps files"),
             Item("files", "Delete project and files", disabled=reason is not None)]
    choice = await app.ask(Menu(f"Delete {project.name}?", items, search=False, guard=0.2,
                                body=f"{project.path}\nIts sessions are deleted either way.",
                                footer=f"Files are protected: {reason}" if reason else ""))
    if choice not in ("forget", "files"):
        return False
    if choice == "files" and not await confirm(
            app, "Delete every file?", "Yes, delete the folder", f"This cannot be undone:\n{project.path}"):
        return False
    try:
        projects.delete_project(app.store, project, app.settings.workspace, choice == "files")
    except (projects.ProjectError, OSError, StorageError) as error:
        app.warn(str(error))
        return False
    app.project_removed(project.id)
    return True


@comes_back
async def files_menu(app, root: Path, name: str) -> None:
    folder, selected = "", None
    while True:
        try:
            entries = projects.list_dir(root, folder)
        except projects.ProjectError as error:
            app.warn(str(error))
            if not folder:
                return
            folder = ""
            continue
        items = [Item("..", "../")] if folder else []
        items += [Item(entry, entry + ("/" if is_dir else "")) for entry, is_dir in entries]
        if not items:
            items = [Item("empty", "(empty folder)", disabled=True)]
        choice = await app.ask(own(Menu(f"{name}/{folder}", items, selected=selected,
                                    footer="enter open · esc up")))
        if choice is None or choice == "..":
            if not folder:
                return
            selected = Path(folder).name
            folder = "" if Path(folder).parent == Path(".") else str(Path(folder).parent)
            continue
        relative = str(Path(folder) / choice)
        selected = choice
        if dict(entries).get(choice):
            folder, selected = relative, None
            continue
        await file_actions(app, root, relative)


async def file_actions(app, root: Path, relative: str) -> None:
    action = await app.ask(Menu(relative, [Item("edit", "Edit"), Item("delete", "Delete")], search=False))
    if action is None:
        return
    try:
        target = projects.resolve_inside(root, relative)
        if action == "edit":
            await app.ask(EditorScreen(target, relative))
        elif await confirm(app, "Delete file?", "Delete permanently", relative):
            target.unlink()
            app.notify(f"Deleted {relative}", markup=False)
    except (projects.ProjectError, OSError) as error:
        app.warn(str(error))


# -- settings ----------------------------------------------------------------------
RESET_WARNING = (
    "Deletes all chats, settings, providers, API keys, the project list and the global AGENTS.md, "
    "as on a new install. Project folders and their files stay on the phone. This cannot be undone.")


@comes_back
async def settings_menu(app) -> bool:
    selected = None
    while True:
        settings = app.settings
        default = app.default_model()
        choice = await app.ask(own(Menu("Settings", [
            Item("providers", "API Providers"),
            Item("ai", "AI Config", "tokens · steps"),
            Item("model", "Default Model", shorten(default[1], 26) if default else "none"),
            Item("agent", "Default Agent", settings.default_mode.title()),
            Item("permissions", "Permissions"),
            Item("web", "Web Search", SEARCH_NAMES[settings.web_search]),
            Item("general", "General Settings"),
            Item("reset", "Hard reset", "erase everything", section=" "),
        ], selected=selected, footer=BACK_HINT)))
        if choice is None:
            return False
        selected = choice
        if choice == "providers":
            await providers_menu(app)
        elif choice == "ai":
            await ai_menu(app)
        elif choice == "model":
            await model_menu(app, for_default=True)
        elif choice == "agent":
            picked = await app.ask(Menu("Default Agent", [Item("build", "Build"), Item("ask", "Ask")],
                                        selected=settings.default_mode, search=False))
            if picked:
                app.update_settings(default_mode=picked)
                app.refresh_composer()
        elif choice == "permissions":
            await permissions_menu(app)
        elif choice == "web":
            await web_menu(app)
        elif choice == "reset":
            if not app.may_change_session():
                continue
            if await confirm(app, "Hard reset ZeroCode?", "Erase everything", RESET_WARNING) \
                    and app.hard_reset():
                return True
        else:
            await general_menu(app)


SEARCH_NAMES = {"auto": "Auto", "tavily": "Tavily", "duckduckgo": "DuckDuckGo"}


@comes_back
async def web_menu(app) -> None:
    selected = None
    while True:
        choice_now = app.settings.web_search
        key = app.secrets.get("tavily")
        items = [Item("service", "Search service", SEARCH_NAMES[choice_now],
                      help="Auto uses Tavily when a key is saved, otherwise DuckDuckGo."),
                 Item("key", "Tavily API key", mask(key))]
        if key:
            items.append(Item("forget", "Remove Tavily key"))
        how = "ddgs library" if web.library() else "built-in (ddgs library not installed)"
        choice = await app.ask(own(Menu("Web Search", items, selected=selected, search=False,
                                    footer=f"DuckDuckGo: {how}")))
        if choice is None:
            return
        selected = choice
        if choice == "service":
            picked = await app.ask(Menu("Search service", [
                Item(name, label) for name, label in SEARCH_NAMES.items()],
                selected=choice_now, search=False))
            if picked:
                app.update_settings(web_search=picked)
        elif choice == "key":
            def validate(values):
                if not values["key"].strip():
                    return "Paste your Tavily key, or press Cancel."
                try:
                    app.secrets.set("tavily", values["key"])
                except OSError as error:
                    return str(error)

            await app.ask(Form("Tavily API key", [Field("key", "API key", password=True,
                                                        placeholder="tvly-…")], validate=validate))
        elif await confirm(app, "Remove the Tavily key?", "Remove"):
            app.secrets.delete("tavily")


@comes_back
async def permissions_menu(app) -> None:
    selected = None
    while True:
        policy = app.settings.permissions
        items = [Item(name, label, policy[name].upper())
                 for name, (label, _) in config.PERMISSIONS.items() if not name.startswith("github")]
        choice = await app.ask(own(Menu("Permissions", items, selected=selected,
                                    footer="enter cycles allow → ask → deny · GitHub: see its menu")))
        if choice is None:
            return
        selected = choice
        values = config.permission_choices(choice)
        policy[choice] = values[(values.index(policy[choice]) + 1) % len(values)]
        app.update_settings(permissions=policy)


@comes_back
async def plan_menu(app) -> None:
    """The full checklist. Only the agent changes it; the user reads it."""
    selected = None
    while True:
        items = app.plan_items()
        if not items:
            return
        done, total = plan_module.counts(items)
        rows = [Item(str(number), f"{plan_module.MARKS[item['status']]} {item['text']}")
                for number, item in enumerate(items)]
        choice = await app.ask(own(Menu(f"Plan · {done} of {total} finished", rows, selected=selected,
                                    search=False,
                                    footer="✓ done  ◉ working on  ○ waiting  – skipped. "
                                           "To change the plan, tell the agent.")))
        if choice is None:
            return
        selected = choice


@comes_back
async def general_menu(app) -> None:
    selected = None
    while True:
        settings = app.settings
        choice = await app.ask(own(Menu("General Settings", [
            Item("workspace", "Project workspace", settings.workspace),
            Item("mouse", "Touch / mouse support", "ON" if settings.mouse else "OFF",
                 help="Turn OFF if tapping should open the Android keyboard. Restart to apply."),
            Item("reasoning", "Show model thinking", "ON" if settings.show_reasoning else "OFF"),
            Item("approve", "Approve the plan first", "ON" if settings.approve_plan else "OFF",
                 help="When the agent makes a new checklist, it waits for your go before starting. "
                      "Not used in Goal mode."),
        ], selected=selected, footer=f"Data: {data_dir()}")))
        if choice is None:
            return
        selected = choice
        if choice == "mouse":
            app.update_settings(mouse=not settings.mouse)
            app.notify("Restart ZeroCode to apply.", markup=False)
        elif choice == "reasoning":
            app.update_settings(show_reasoning=not settings.show_reasoning)
        elif choice == "approve":
            app.update_settings(approve_plan=not settings.approve_plan)
        else:
            def validate(values):
                path = Path(values["path"].strip() or ".").expanduser()
                if not values["path"].strip() or not path.is_absolute():
                    return "Enter an absolute path, or one starting with ~/"
                if path.is_relative_to(data_dir()):
                    return "The workspace cannot be inside ZeroCode's data folder."

            values = await app.ask(Form("Project workspace",
                                        [Field("path", "Folder for new projects", settings.workspace)],
                                        validate=validate))
            if values:
                app.update_settings(workspace=values["path"].strip())


def save_ai(app, name: str, text: str) -> str | None:
    """Store one AI Config value; returns an error message if it is invalid."""
    settings = app.settings
    try:
        setattr(settings.ai, name, config.parse_value(name, text))
        config.validate_ai(settings.ai)
    except config.ConfigError as error:
        return str(error)
    app.update_settings(ai=settings.ai)
    return None


async def edit_ai_field(app, name: str) -> None:
    spec = config.AI_FIELDS[name]
    current = getattr(app.settings.ai, name)
    if spec.kind == "bool":
        save_ai(app, name, "off" if current else "on")
        return
    if spec.kind == "choice" or spec.presets:
        values = spec.choices or spec.presets
        items = [Item(str(v), config.format_value(name, v)) for v in values]
        if not spec.choices:
            items.append(Item("custom", "Custom…"))
        choice = await app.ask(Menu(spec.label, items, body=spec.help, search=False,
                                    selected=str(current) if current in values else "custom"))
        if choice is None:
            return
        if choice != "custom":
            error = save_ai(app, name, choice)
            if error:
                app.warn(error)
            return
    shown = "" if current is None else str(current)
    await app.ask(Form(spec.label, [Field("value", "Value", shown)], help_text=spec.help,
                       validate=lambda values: save_ai(app, name, values["value"])))


@comes_back
async def ai_menu(app) -> None:
    selected = None
    while True:
        ai = app.settings.ai
        items = [Item(name, spec.label, config.format_value(name, getattr(ai, name)), help=spec.help)
                 for name, spec in config.AI_FIELDS.items()]
        items.append(Item("effective", "Show effective configuration", section=" "))
        items.append(Item("reset", "Reset to defaults", section=" "))
        choice = await app.ask(own(Menu("AI Config", items, selected=selected, footer=BACK_HINT)))
        if choice is None:
            return
        selected = choice
        if choice == "reset":
            if await confirm(app, "Reset AI Config?", "Reset"):
                app.update_settings(ai=config.AIConfig())
        elif choice == "effective":
            session = app.session or app.draft_session()
            rows = app.agent.effective_config(session)
            await app.ask(Menu("Effective configuration", [Item("ok", "OK")], search=False,
                               body="\n".join(f"{label}: {value}" for label, value in rows)))
        else:
            await edit_ai_field(app, choice)


# -- providers -----------------------------------------------------------------------
def provider_status(provider: Provider) -> str:
    if not provider.configured:
        return "Not configured"
    return f"{len(provider.enabled)} enabled"


@comes_back
async def providers_menu(app) -> None:
    selected = None
    while True:
        items = [Item(p.id, p.name, provider_status(p), section="Providers", help=p.base_url)
                 for p in app.registry.providers()]
        items.append(Item("add", "+ Add Provider", section=" "))
        choice = await app.ask(own(Menu("API Providers", items, selected=selected, footer=BACK_HINT)))
        if choice is None:
            app.refresh_composer()
            return
        selected = choice
        if choice == "add":
            await add_provider(app)
        else:
            provider = app.registry.get(choice)
            if provider and provider.configured:
                await manage_provider(app, choice)
            elif provider:
                if await configure_provider(app, provider):
                    await fetch_and_select(app, provider.id)


async def configure_provider(app, provider: Provider) -> bool:
    """Edit endpoint and key. The stored key is never shown."""
    stored = app.secrets.get(provider.id)
    extra = len(app.secrets.keys(provider.id)) - 1
    kept = f"keep {mask(stored)}" + (f" and {extra} more" if extra > 0 else "")
    fields = [
        Field("key", "API key", password=True, placeholder=kept if stored else "paste your key"),
        Field("url", "Base URL", provider.base_url),
    ]
    if provider.kind == "custom":
        fields.append(Field("style", "Thinking parameter", provider.thinking_style, options=THINKING_STYLES))

    def validate(values):
        try:
            url = validate_base_url(values["url"])
            if provider.kind == "custom":
                provider.thinking_style = values["style"]
            app.registry.configure(provider, values["key"] or None, url)
        except (ProviderError, StorageError, OSError) as error:
            return str(error)

    note = ("A key typed here replaces the first one. A new address keeps only that key."
            if extra > 0 else "")
    return await app.ask(Form(provider.name, fields, validate=validate, help_text=note)) is not None


async def add_provider(app) -> None:
    added: list[Provider] = []

    def validate(values):
        if not values["key"].strip():
            return "Enter the API key (any text for a local server that needs none)."
        try:
            added.append(app.registry.add_custom(
                values["name"], values["key"], values["url"], values["style"]))
        except (ProviderError, StorageError, OSError) as error:
            return str(error)

    await app.ask(Form("Add provider", [
        Field("name", "Provider name", placeholder="My provider"),
        Field("key", "API key", password=True),
        Field("url", "OpenAI-compatible base URL", placeholder="https://host/v1"),
        Field("style", "Thinking parameter", "none", options=THINKING_STYLES),
    ], validate=validate, submit="Connect"))
    if not added:
        return
    provider = added[0]
    while not await fetch_and_select(app, provider.id):
        choice = await app.ask(Menu("Could not list models", [
            Item("manual", "Enter a model ID by hand"), Item("edit", "Edit configuration"),
            Item("remove", "Remove this provider")], search=False,
            body="The model list could not be fetched. The reason is shown in the notification."))
        if choice == "manual" and await add_model_id(app, provider.id):
            return
        if choice == "edit" and await configure_provider(app, app.registry.get(provider.id)):
            continue
        if choice != "manual":  # Esc or Remove: don't keep a half-made provider
            app.registry.delete(provider.id)
            return


async def fetch_and_select(app, provider_id: str) -> bool:
    provider = app.registry.get(provider_id)
    models = await busy(app, f"Connecting to {provider.name}…",
                        app.registry.refresh_models(provider))
    if models is None:
        return False
    await models_menu(app, provider_id)
    pair = app.selected_model()
    _, model = current_model(app, pair)
    if model is not None and pair[0] == provider_id and model.thinking is None:
        await configure_model(app, *pair)
    return True


async def add_model_id(app, provider_id: str) -> bool:
    def validate(values):
        try:
            app.registry.add_manual_model(provider_id, values["model"])
        except (ProviderError, StorageError) as error:
            return str(error)

    return await app.ask(Form("Add model", [Field("model", "Model ID", placeholder="vendor/model-name")],
                              validate=validate, submit="Add")) is not None


@comes_back
async def models_menu(app, provider_id: str) -> None:
    selected = None
    while True:
        provider = app.registry.get(provider_id)
        if provider is None:
            return
        items = [Item("done", "✓ Done"), Item("refresh", "⟳ Refresh model list"),
                 Item("manual", "+ Add model ID by hand")]
        enabled = set(provider.enabled)
        ordered = sorted(provider.models, key=lambda m: m.id not in enabled)
        items += [Item(m.id, m.id, f"{m.context_length // 1000}k" if m.context_length else "",
                       section="Models (checked = enabled)", checked=m.id in enabled) for m in ordered]
        choice = await app.ask(own(Checklist(
            f"{provider.name} models", items,
            lambda model_id, on: app.registry.set_enabled(provider_id, model_id, on),
            selected=selected, footer="enter or tap toggles · type to search")))
        if choice in (None, "done"):
            app.refresh_composer()
            return
        selected = choice
        if choice == "refresh":
            await busy(app, "Refreshing…", app.registry.refresh_models(provider))
        elif choice == "manual":
            await add_model_id(app, provider_id)


@comes_back
async def manage_provider(app, provider_id: str) -> None:
    selected = None
    while True:
        provider = app.registry.get(provider_id)
        if provider is None or not provider.configured:
            return
        saved = len(app.secrets.keys(provider.id))
        choice = await app.ask(own(Menu(provider.name, [
            Item("models", "Models", f"{len(provider.enabled)} enabled"),
            Item("keys", "API Keys", f"{saved} saved" if saved else "none"),
            Item("update", "Update API Key / Configuration", mask(app.secrets.get(provider.id))),
            Item("delete", "Delete"),
        ], selected=selected, footer=provider.base_url, search=False)))
        if choice is None:
            return
        selected = choice
        if choice == "models":
            if provider.models:
                await models_menu(app, provider_id)
            elif not await fetch_and_select(app, provider_id):
                await models_menu(app, provider_id)  # still allows a manual ID
        elif choice == "keys":
            await keys_menu(app, provider_id)
        elif choice == "update":
            await configure_provider(app, provider)
        elif await confirm(app, f"Delete {provider.name}?", "Delete provider",
                           "Its API key, settings and model choices are removed."):
            app.registry.delete(provider_id)
            app.provider_removed(provider_id)
            return


def key_status(app, provider_id: str, key: str) -> str:
    wait = app.secrets.cooling(provider_id, key)
    if wait:
        return f"resting {int(wait // 60) + 1} min"
    return "in use" if key == app.secrets.get(provider_id) else "ready"


@comes_back
async def keys_menu(app, provider_id: str) -> None:
    """Several keys for one provider: when one hits a limit, the next is used."""
    selected = None
    while True:
        provider = app.registry.get(provider_id)
        if provider is None:
            return
        keys = app.secrets.keys(provider_id)
        items = [Item(str(number), f"Key {number + 1}  {mask(key)}", key_status(app, provider_id, key))
                 for number, key in enumerate(keys)]
        items.append(Item("add", "+ Add another key", section=" "))
        choice = await app.ask(own(Menu(f"{provider.name} keys", items, selected=selected, search=False,
                                    footer="When one key hits its limit, the next is used.")))
        if choice is None:
            app.refresh_composer()
            return
        selected = choice
        if choice == "add":
            def validate(values):
                if not values["key"].strip():
                    return "Paste the key, or press Cancel."
                try:
                    if not app.secrets.add(provider_id, values["key"]):
                        return "That key is already saved."
                except OSError as error:
                    return str(error)

            await app.ask(Form("Add API key", [Field("key", "API key", password=True)],
                               validate=validate, submit="Add"))
            continue
        key = keys[int(choice)]
        actions = [Item("use", "Use this key now")]
        if len(keys) > 1:
            actions.append(Item("remove", "Remove"))
        action = await app.ask(Menu(f"Key {int(choice) + 1}  {mask(key)}", actions, search=False))
        if action == "use":
            app.secrets.use(provider_id, key)
        elif action == "remove" and await confirm(app, "Remove this key?", "Remove", mask(key)):
            app.secrets.remove(provider_id, key)
            selected = None
