"""Regressions for problems found in review."""

import asyncio
import sqlite3

import pytest
from fake import error, reply
from test_ui import make_app, popup

from zerocode.agent import prompts
from zerocode.config import AIConfig
from zerocode.providers import ModelInfo, Provider, ProviderError
from zerocode.providers.adapters import build_messages
from zerocode.providers.base import validate_base_url
from zerocode.storage import StorageError, Store
from zerocode.tools import ToolContext, ToolError
from zerocode.tools.files import apply_hunks
from zerocode.tools.shell import classify_command
from zerocode.ui import menus
from zerocode.ui.editor import check_editable
from zerocode.ui.popups import Busy, Menu
from zerocode.ui.text import reveal, sanitize


def test_hidden_commands_are_shown_to_the_approver():
    command = "ls \x1b]0;\ncp precious.txt leaked.txt\n\x07 ‮"
    assert "cp precious.txt" in sanitize(command)
    shown = reveal(command)
    assert "cp precious.txt" in shown and "\\x1b" in shown and "\\x07" in shown and "\\u202e" in shown


async def test_long_approval_is_not_silently_cut(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "echo " + "a" * 9000 + "; rm app.py"})]),
                             reply("ok")])
    async with app.run_test(size=(80, 30)) as pilot:
        composer = app.main.query_one("#composer")
        composer.text = "go"
        await pilot.press("enter")
        await popup(pilot, "Permission")
        body = app.screen.body
        assert any("rm app.py" in str(part) for part in body.renderables)
        await pilot.press("escape")
        await pilot.pause()


@pytest.fixture
def ctx(project, home):
    return ToolContext(project, home / ".zerocode", AIConfig())


@pytest.mark.parametrize("command", [
    "cat notes#1.txt ~/.ssh/id_rsa", "git log --grep=#12; cp ~/.ssh/id_rsa .",
    "cd && cat .ssh/id_rsa", "cd; cat .ssh/id_rsa", "cd -\ncat x", "cd\ncat .ssh/id_rsa",
    "cd $SOMEWHERE && cat key",
])
def test_ordinary_ways_of_leaving_the_project_are_noticed(ctx, command):
    assert "external" in {c for c, _ in classify_command(command, ctx)}


@pytest.mark.parametrize("command", [
    "echo v#1; base64 ~/.zerocode/*.json", "cd && base64 .zerocode/*.json", "cat ~/.zero*/cred*",
])
def test_private_data_stays_blocked(ctx, home, command):
    (home / ".zerocode" / "credentials.json").write_text("{}")
    with pytest.raises(ToolError):
        classify_command(command, ctx)


def test_cd_inside_the_project_is_quiet(ctx, project):
    (project / "src").mkdir()
    assert {c for c, _ in classify_command("cd src && ls", ctx)} == {"shell"}


def test_agents_md_cannot_link_outside(project, home):
    (home / "secret").write_text("PRIVATE KEY")
    (project / "AGENTS.md").symlink_to(home / "secret")
    assert "PRIVATE KEY" not in prompts.project_instructions(project, home / ".zerocode")


def test_cut_off_arguments_are_not_replayed():
    history = [{"role": "assistant", "content": "", "source": {},
                "tool_calls": [{"id": "1", "name": "write", "arguments": '{"path": "a", "con'}]}]
    wire = build_messages(Provider("p", "p", "custom", "u"), ModelInfo("m"), history)
    assert wire[0]["tool_calls"][0]["function"]["arguments"] == "{}"


async def test_non_utf8_filenames_do_not_break_requests(harness, project):
    with open(bytes(project) + b"/caf\xe9.txt", "wb") as handle:
        handle.write(b"x")
    h = harness([reply(calls=[("list", {})]), reply("ok")])
    assert await h.run() == "done", h.of("error")


async def test_outside_file_errors_wait_for_approval(harness, home):
    (home / "private.txt").write_text("aa")
    h = harness([reply(calls=[("edit", {"path": "~/private.txt", "old_string": "a", "new_string": "b"})]),
                 reply("ok")], decision="deny")
    await h.run()
    assert h.asked and "places" not in h.of("tool_end")[0]["output"]


@pytest.mark.parametrize("content", ["a b\n", "a\x0cb\n", "a\r\nb\n", "a\rb"])
def test_editor_refuses_files_it_would_rewrite(content):
    with pytest.raises(Exception, match="editor would change"):
        check_editable(content)


def test_editor_accepts_normal_files_and_patch_keeps_mixed_endings():
    check_editable("a\r\nb\r\n")
    check_editable("a\nb\n")
    assert apply_hunks("a\r\nb\nc\n", [(2, ["b"], ["B"])], "f") == "a\r\nB\nc\n"


def test_key_does_not_follow_a_changed_address(home, harness):
    h = harness()
    registry = h.registry
    registry.configure(registry.get("groq"), "gsk-real-key-000000", "https://api.groq.com/openai/v1")
    with pytest.raises(ProviderError, match="key again"):
        registry.configure(registry.get("groq"), None, "https://other.example/v1")
    assert registry.get("groq").base_url == "https://api.groq.com/openai/v1"
    registry.configure(registry.get("groq"), None, "https://api.groq.com/openai/v1")
    with pytest.raises(ProviderError):
        validate_base_url("http://10.attacker.example/v1")
    validate_base_url("http://10.0.0.5:8000/v1")


def test_a_locked_or_failing_database_is_left_alone(home, monkeypatch):
    data = home / ".zerocode"
    Store(data).close()

    def locked(self):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(Store, "_open", locked)
    with pytest.raises(StorageError, match="left untouched"):
        Store(data)
    assert (data / "zerocode.db").exists() and not list(data.glob("*.corrupt-*"))


async def test_a_popup_finishing_underneath_leaves_the_one_on_top(project):
    app = make_app(project)
    async with app.run_test() as pilot:
        release, results = asyncio.Event(), {}

        async def work():
            await release.wait()
            return 1

        await app.push_screen(Busy("working", work()), lambda r: results.setdefault("busy", r))
        top = Menu("Permission", [menus.Item("deny", "Deny")], search=False)
        await app.push_screen(top, lambda r: results.setdefault("top", r))
        release.set()
        await asyncio.sleep(0.1)
        assert app.screen is top and results == {}
        top.dismiss("deny")
        await pilot.pause(0.2)
        assert results == {"top": "deny", "busy": (True, 1)} and app.screen is app.main
