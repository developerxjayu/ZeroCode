"""Drive the real interface with key presses, against the scripted provider."""

import asyncio

from fake import FakeProvider, error, reply
from textual.widgets import Input, Markdown, OptionList, Static

from zerocode.providers import ProviderClient
from zerocode.ui.app import ZeroCodeApp
from zerocode.ui.editor import CodeArea, EditorScreen
from zerocode.ui.popups import Checklist, Form
from zerocode.ui.widgets import Composer, Note, StepGroup, ToolBlock, UserMessage, WorkBlock


def make_app(project, script=None, configured=True, models=None):
    fake = FakeProvider(script, models)
    app = ZeroCodeApp(project, ProviderClient(fake.transport()))
    app.fake = fake
    if configured:
        provider = app.registry.add_custom("Test", "test-key-123456", "https://example.test/v1")
        app.registry.add_manual_model(provider.id, "test-model")
        app.update_settings(default_model=[provider.id, "test-model"])
    return app


async def until(pilot, predicate, what="condition"):
    for _ in range(400):
        if predicate():
            await pilot.pause()
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}: screen={pilot.app.screen!r}")


def title(app):
    return str(app.screen.query_one(".popup-title", Static).render())


async def popup(pilot, name):
    app = pilot.app
    await until(pilot, lambda: app.screen.query(".popup-title") and name in title(app), name)


async def pick(pilot, text):
    """Type into the search box and press Enter."""
    pilot.app.screen.query_one(Input).value = text
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()


async def select(pilot, key):
    """Highlight a row by key and press Enter (popups without a search box)."""
    screen = pilot.app.screen
    options = screen.query_one(OptionList)
    options.highlighted = options.get_option_index(key)
    await asyncio.sleep(0.55)  # past the anti-misfire guard
    await pilot.press("enter")
    await pilot.pause()


async def send(pilot, text):
    composer = pilot.app.main.query_one(Composer)
    composer.focus()
    composer.text = text
    await pilot.press("enter")


async def finished(pilot):
    await until(pilot, lambda: not pilot.app.running and pilot.app._events.empty(), "agent to finish")


async def unfold(pilot):
    """Open every "Worked for" block, then every steps line, so that their contents exist."""
    for kind in (WorkBlock, StepGroup):
        for block in pilot.app.main.query(kind):
            if not block.opened:
                block.set_open(True)
        await pilot.pause()


def notes(app):
    return [str(n.render()) for n in app.main.query(Note)]


async def test_home_then_chat_layout(project):
    app = make_app(project, [reply("**Hello** from the model", reasoning="hmm")])
    async with app.run_test(size=(80, 28)) as pilot:
        await pilot.pause()
        main = app.main
        assert main.has_class("home") and not main.query_one("#log").display
        assert main.query_one("#logo").display
        assert "Build" in str(main.query_one("#chip-mode").render())
        assert "test-model" in str(main.query_one("#chip-model").render())
        assert "ctrl+p menu" in str(main.query_one("#menu-hint").render())
        await send(pilot, "hi there")
        await finished(pilot)
        assert main.has_class("chat") and not main.query_one("#logo").display
        assert main.query_one(UserMessage) and main.query_one(Markdown)
        assert "Hello" in main.query_one(Markdown).source
        composer = main.query_one("#composer-box")
        assert composer.region.bottom >= 28 - 3  # pinned to the bottom
        assert main.query_one(Composer).text == ""


async def test_resize_keeps_composer_visible(project):
    app = make_app(project)
    async with app.run_test(size=(90, 30)) as pilot:
        for width, height in ((40, 14), (34, 12), (120, 40)):
            await pilot.resize_terminal(width, height)
            await pilot.pause()
            box = app.main.query_one("#composer-box").region
            assert box.height >= 2 and box.bottom <= height and box.right <= width, (width, height, box)


async def test_menu_navigation_and_escape(project):
    app = make_app(project)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pilot.press("down", "down", "down", "enter")  # Settings (after Chat, Projects, GitHub)
        await popup(pilot, "Settings")
        await pilot.press("down", "enter")  # AI Config
        await popup(pilot, "AI Config")
        await pilot.press("escape")
        await popup(pilot, "Settings")
        await pilot.press("escape")
        await popup(pilot, "Menu")
        await pilot.press("escape")
        await until(pilot, lambda: app.screen is app.main, "home")


async def test_ctrl_home_opens_menu_and_becomes_the_hint(project):
    app = make_app(project)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+home")
        await popup(pilot, "Menu")
        await pilot.press("escape")
        await pilot.pause()
        assert "ctrl+home menu" in str(app.main.query_one("#menu-hint").render())


async def test_mode_switch_and_tool_run_with_approval(project):
    app = make_app(project, [
        reply(calls=[("edit", {"path": "app.py", "old_string": "hello", "new_string": "hey"})]),
        reply(calls=[("shell", {"command": "echo ran > out.txt"})]),
        reply("All done."),
    ])
    async with app.run_test(size=(90, 30)) as pilot:
        await pilot.press("tab")
        assert app.mode == "ask"
        await pilot.press("tab")
        assert app.mode == "build"
        await send(pilot, "change it")
        await popup(pilot, "Permission")
        assert not (project / "out.txt").exists()
        await select(pilot, "once")
        await finished(pilot)
        assert (project / "out.txt").read_text() == "ran\n"
        await unfold(pilot)
        blocks = app.main.query(ToolBlock)
        assert len(blocks) == 2 and str(blocks.first().title).startswith("✓")
        assert any("app.py" in n and "Changed 1 file" in n for n in notes(app))


async def test_denying_in_the_popup(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "touch nope"})]), reply("ok")])
    async with app.run_test() as pilot:
        await send(pilot, "go")
        await popup(pilot, "Permission")
        await pilot.press("escape")
        await finished(pilot)
        assert not (project / "nope").exists()


async def test_escape_twice_interrupts(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 30"})])])
    app.update_settings(permissions=dict(app.settings.permissions, shell="allow"))
    async with app.run_test() as pilot:
        await send(pilot, "wait")
        await until(pilot, lambda: app.main.query(StepGroup), "tool")
        await pilot.press("escape")
        assert app.running
        await pilot.press("escape")
        await finished(pilot)
        assert any("Stopped by you" in n for n in notes(app))
        assert "Stopped" in str(app.main.query_one("#status").render())


async def test_provider_errors_show_and_app_survives(project):
    app = make_app(project, [error(401, "bad key test-key-123456")])
    async with app.run_test() as pilot:
        await send(pilot, "hi")
        await finished(pilot)
        text = "\n".join(notes(app))
        assert "rejected" in text and "test-key-123456" not in text


async def test_no_model_keeps_the_typed_text(project):
    app = make_app(project, configured=False)
    async with app.run_test() as pilot:
        await send(pilot, "keep me")
        await popup(pilot, "Select model")
        await pilot.press("escape")
        await pilot.pause()
        assert app.main.query_one(Composer).text == "keep me" and not app.store.sessions()


async def test_configure_builtin_provider_and_tick_models(project):
    app = make_app(project, configured=False,
                   models=[{"id": "alpha"}, {"id": "beta", "context_length": 32000}])
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "settings")
        await popup(pilot, "Settings")
        await pick(pilot, "providers")
        await popup(pilot, "API Providers")
        labels = [str(i.label) for i in app.screen.items]
        assert labels[:4] == ["Google Gemini", "OpenRouter", "NVIDIA", "Groq"]
        await pick(pilot, "groq")
        await popup(pilot, "Groq")
        assert isinstance(app.screen, Form) and app.screen.query_one("#f-key", Input).password
        app.screen.query_one("#f-key", Input).value = "gsk-test-key-000000"
        await pilot.press("enter", "enter")
        await popup(pilot, "Groq models")
        assert isinstance(app.screen, Checklist)
        await pick(pilot, "beta")
        assert app.registry.get("groq").enabled == ["beta"]
        await pilot.press("escape")
        await popup(pilot, "API Providers")
        await pick(pilot, "groq")
        await popup(pilot, "Groq")
        assert any("••••0000" in i.hint for i in app.screen.items)
        await pilot.press("escape", "escape", "escape", "escape")
        await until(pilot, lambda: app.screen is app.main, "home")
        await pilot.press("ctrl+o")
        await popup(pilot, "Select model")
        assert [(i.section, i.label) for i in app.screen.items][0] == ("GROQ", "beta")
        await pick(pilot, "beta")
        assert app.selected_model() == ("groq", "beta")
        # Deleting the provider never leaves a dangling selection.
        app.registry.delete("groq")
        app.provider_removed("groq")
        assert app.selected_model() is None


async def test_add_custom_provider_form(project):
    app = make_app(project, configured=False, models=[{"id": "m1"}])
    async with app.run_test(size=(80, 34)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "settings")
        await popup(pilot, "Settings")
        await pick(pilot, "providers")
        await popup(pilot, "API Providers")
        await pick(pilot, "add provider")
        await popup(pilot, "Add provider")
        for field, value in (("name", "Local"), ("key", "abc"), ("url", "not a url")):
            app.screen.query_one(f"#f-{field}", Input).value = value
        app.screen.save()
        await pilot.pause()
        assert "https://" in str(app.screen.query_one(".form-error").render())
        app.screen.query_one("#f-url", Input).value = "http://127.0.0.1:9999/v1"
        app.screen.save()
        await popup(pilot, "Local models")
        await pick(pilot, "m1")
        assert app.registry.enabled_models()[0][1][0].id == "m1"


async def test_ai_config_persists(project):
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "settings")
        await popup(pilot, "Settings")
        await pick(pilot, "ai config")
        await popup(pilot, "AI Config")
        await pick(pilot, "maximum agent steps")
        await popup(pilot, "Maximum agent steps")
        await select(pilot, "0")
        await popup(pilot, "AI Config")
        await pick(pilot, "retry limit")
        await popup(pilot, "Retry limit")
        await select(pilot, "custom")
        await popup(pilot, "Retry limit")
        app.screen.query_one(Input).value = "99"
        await pilot.press("enter")
        await pilot.pause()
        assert "must be 0 to 10" in str(app.screen.query_one(".form-error").render())
        app.screen.query_one(Input).value = "7"
        await pilot.press("enter")
        await popup(pilot, "AI Config")
        await pick(pilot, "show effective")
        await popup(pilot, "Effective configuration")
        body = str(app.screen.query_one(".popup-body Static").render())
        assert "Unlimited" in body and "test-model" in body
    again = ZeroCodeApp(project)
    assert again.settings.ai.max_steps == 0 and again.settings.ai.retry_limit == 7


async def test_permissions_screen(project):
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "settings")
        await popup(pilot, "Settings")
        await pick(pilot, "permissions")
        await popup(pilot, "Permissions")
        await pick(pilot, "shell")
        await popup(pilot, "Permissions")
        assert app.store.load_settings().permissions["shell"] == "deny"


async def test_chat_history_resume_and_delete(project):
    app = make_app(project, [reply("first answer"), reply("second answer")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "alpha question")
        await finished(pilot)
        await pilot.press("ctrl+n")
        await send(pilot, "beta question")
        await finished(pilot)
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "chat")
        await popup(pilot, "Chat")
        await pick(pilot, "alpha")
        await popup(pilot, "alpha question")
        await select(pilot, "resume")
        await until(pilot, lambda: app.screen is app.main, "chat")
        assert app.session.title == "alpha question"
        assert [m.source for m in app.main.query(Markdown)] == ["first answer"]
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "chat")
        await popup(pilot, "Chat")
        await pick(pilot, "beta")
        await popup(pilot, "beta question")
        await select(pilot, "delete")
        await popup(pilot, "Delete conversation")
        await select(pilot, "yes")
        await popup(pilot, "Chat")
        assert [s.title for s in app.store.sessions()] == ["alpha question"]


async def test_project_sessions_files_editor_and_delete(project, home):
    app = make_app(project, [reply("in the project")])
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "projects")
        await popup(pilot, "Projects")
        await pick(pilot, "new project")
        await popup(pilot, "New project")
        app.screen.query_one("#f-name", Input).value = "Demo"
        await pilot.press("enter", "enter")
        await popup(pilot, "Projects")
        folder = home / "Projects" / "Demo"
        assert folder.is_dir()
        (folder / "src").mkdir()
        (folder / "src" / "main.py").write_text("x = 1\n")

        await pick(pilot, "demo")
        await popup(pilot, "Demo")
        await select(pilot, "files")
        await popup(pilot, "Demo/")
        await pick(pilot, "src")
        await popup(pilot, "Demo/src")
        await pick(pilot, "main.py")
        await popup(pilot, "src/main.py")
        await select(pilot, "edit")
        await until(pilot, lambda: isinstance(app.screen, EditorScreen), "editor")
        editor = app.screen
        area = editor.query_one(CodeArea)
        assert area.text == "x = 1\n" and area._highlights
        await pilot.press("end", "0")
        assert editor.dirty
        await pilot.press("escape")
        await popup(pilot, "Unsaved changes")
        await select(pilot, "keep")
        await pilot.press("ctrl+s")
        await until(pilot, lambda: not editor.dirty, "save")
        assert (folder / "src/main.py").read_text() == "x = 10\n"
        await pilot.press("escape")
        await popup(pilot, "Demo/src")
        await pick(pilot, "main.py")
        await popup(pilot, "src/main.py")
        await select(pilot, "delete")
        await popup(pilot, "Delete file")
        await select(pilot, "yes")
        await popup(pilot, "Demo/src")
        assert not (folder / "src/main.py").exists()
        await pilot.press("escape")  # up one folder
        await popup(pilot, "Demo/")
        await pilot.press("escape")  # back to the project
        await popup(pilot, "Demo")

        await select(pilot, "sessions")
        await popup(pilot, "Sessions")
        await pick(pilot, "new session")
        await until(pilot, lambda: app.screen is app.main, "home")
        assert app.workdir == folder.resolve()
        await send(pilot, "project question")
        await finished(pilot)
        assert app.session.project_id == app.project.id

        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await pick(pilot, "projects")
        await popup(pilot, "Projects")
        await pick(pilot, "demo")
        await popup(pilot, "Demo")
        await select(pilot, "delete")
        await popup(pilot, "Delete Demo")
        await select(pilot, "files")
        await popup(pilot, "Delete every file")
        await select(pilot, "yes")
        await popup(pilot, "Projects")
        assert not folder.exists() and not app.store.projects() and app.session is None


async def test_thinking_menu_follows_model_capability(project):
    app = make_app(project)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+t")
        await popup(pilot, "Thinking")
        assert all(i.disabled for i in app.screen.items if i.key.startswith("on"))
        await pilot.press("escape")
        app.registry.configure(app.registry.get("gemini"), "AIza-test-key", app.registry.get("gemini").base_url)
        app.registry.add_manual_model("gemini", "gemini-2.5-flash")
        app.set_model("gemini", "gemini-2.5-flash")
        await pilot.press("ctrl+t")
        await popup(pilot, "Thinking")
        await select(pilot, "on:high")
        assert app.thinking() == ("on", "high")


async def test_hostile_output_is_drawn_as_plain_text(project):
    app = make_app(project, [reply("[red]x[/] \x1b]0;title\x07 [@click=app.quit]tap[/]",
                                   calls=[("read", {"path": "[bold]nope[/"})]), reply("[/] end")])
    async with app.run_test() as pilot:
        await send(pilot, "[@click=app.quit]me[/]")
        await finished(pilot)
        await unfold(pilot)
        assert app.is_running and app.main.query_one(ToolBlock)
        assert "\x1b" not in "".join(m.source for m in app.main.query(Markdown))


async def test_quit_keys_never_lose_unsaved_edits(project):
    app = make_app(project)
    async with app.run_test() as pilot:
        await pilot.press("ctrl+c")
        await pilot.pause()
        assert app.is_running
        app.push_screen(EditorScreen(project / "app.py", "app.py"))
        await until(pilot, lambda: isinstance(app.screen, EditorScreen), "editor")
        await pilot.press("end", "z", "ctrl+c", "ctrl+q")
        await popup(pilot, "Unsaved changes")
        assert app.is_running
