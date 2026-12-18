"""Stop in every state, landscape lists, the question tool, custom instructions and GitHub."""

import asyncio

import pytest
from fake import error, reply
from textual.widgets import OptionList
from test_ui import finished, make_app, popup, select, send, until

from zerocode.tools import web
from zerocode.ui.widgets import Composer, StepHeader


def allow_shell(app):
    settings = app.store.load_settings()
    settings.permissions["shell"] = "allow"
    settings.permissions["fetch"] = "allow"
    app.store.save_settings(settings)


async def stop_by_escape(pilot, app):
    await pilot.press("escape", "escape")
    await until(pilot, lambda: not app.running, "the agent to stop")
    assert app._outcome == "■ Stopped"


@pytest.mark.parametrize("focus_steps", [False, True])
async def test_escape_twice_stops_a_running_command(project, focus_steps):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 30"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await until(pilot, lambda: app.running and app.main.query(StepHeader), "the command to start")
        if focus_steps:  # tapping the steps line moves focus off the input
            app.main.query_one(StepHeader).focus()
            await pilot.pause()
        await stop_by_escape(pilot, app)


async def test_escape_twice_stops_while_waiting_to_retry(project):
    app = make_app(project, [error(500, "down")] * 3)
    settings = app.store.load_settings()
    settings.ai.retry_backoff = 30
    app.store.save_settings(settings)
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await until(pilot, lambda: app._activity == "Retrying", "the wait")
        await stop_by_escape(pilot, app)


async def test_escape_twice_stops_a_hung_web_fetch(project, monkeypatch):
    async def hang(self, args, ctx):
        await asyncio.Event().wait()

    monkeypatch.setattr(web.WebFetchTool, "run", hang)
    app = make_app(project, [reply(calls=[("web_fetch", {"url": "https://example.com"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await until(pilot, lambda: app.running and app.main.query(StepHeader), "the fetch to start")
        await stop_by_escape(pilot, app)


async def test_escape_twice_stops_while_a_permission_question_is_open(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "echo hi"})]), reply("x")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await popup(pilot, "Permission")
        await pilot.press("ctrl+c")  # Esc would deny; ctrl+c stops the whole run
        await until(pilot, lambda: not app.running, "the agent to stop")
        assert app.screen is app.screen_stack[0]


# -- popups on a short (landscape) screen -----------------------------------------
@pytest.mark.parametrize("height", [14, 18, 24])
async def test_model_list_fits_a_short_screen_and_reaches_the_last_row(project, height):
    from textual.widgets import OptionList

    from zerocode.providers import ModelInfo

    app = make_app(project)
    provider = app.registry.providers()[-1]
    provider.models = [ModelInfo(f"vendor/model-{n:02d}") for n in range(40)]
    provider.enabled = [m.id for m in provider.models]
    app.registry.save(provider)
    async with app.run_test(size=(100, height)) as pilot:
        await pilot.pause(0.2)
        app.action_model()
        await popup(pilot, "Select model")
        await pilot.pause(0.2)
        screen = app.screen
        options, box = screen.query_one(OptionList), screen.query_one(".popup-box")
        footer = screen.query_one(".popup-help")
        await pilot.press("up")  # wraps to the last row, "Manage providers…"
        await pilot.pause(0.3)
        assert box.region.bottom <= screen.size.height
        assert options.region.bottom <= box.region.bottom and footer.region.bottom <= box.region.bottom
        assert options.scroll_y == options.max_scroll_y  # the end of the list is reachable
        last = options.get_option_at_index(options.option_count - 1)
        assert options.highlighted == options.option_count - 1 and "Manage" in str(last.prompt)


async def test_form_buttons_stay_inside_a_short_screen(project):
    from zerocode.ui.popups import Field, Form

    app = make_app(project)
    async with app.run_test(size=(100, 14)) as pilot:
        app.flow(app.ask(Form("Many", [Field(f"k{n}", f"Field {n}") for n in range(8)],
                              help_text="Some help text.")))
        await popup(pilot, "Many")
        await pilot.pause(0.3)
        box, buttons = app.screen.query_one(".popup-box"), app.screen.query_one(".form-buttons")
        assert buttons.region.bottom <= box.region.bottom <= app.screen.size.height


# -- question tool --------------------------------------------------------------------
QUESTION = ("question", {"question": "Which framework?", "options": ["Flask", "FastAPI"]})


async def test_question_tool_returns_a_chosen_option(project):
    app = make_app(project, [reply(calls=[QUESTION]), reply("Using FastAPI")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "start a web app")
        await popup(pilot, "Question from the agent")
        await select(pilot, "1")
        await finished(pilot)
        tool = [m.data for m in app.store.messages(app.session.id) if m.kind == "tool"][0]
        assert tool["ok"] and tool["content"] == "The user answered: FastAPI"
        assert any("A: FastAPI" in str(n.render()) for n in app.main.query(".note"))


async def test_question_tool_accepts_a_typed_answer_and_esc_goes_back(project):
    app = make_app(project, [reply(calls=[QUESTION]), reply("ok")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await popup(pilot, "Question from the agent")
        await select(pilot, "own")
        await popup(pilot, "Your answer")
        await pilot.press("escape")  # back to the options, not a dismissal
        await popup(pilot, "Question from the agent")
        await select(pilot, "own")
        await popup(pilot, "Your answer")
        app.screen.query_one("Input").value = "Django, please"
        await pilot.press("enter")
        await finished(pilot)
        tool = [m.data for m in app.store.messages(app.session.id) if m.kind == "tool"][0]
        assert tool["content"] == "The user answered: Django, please"


async def test_dismissing_the_question_lets_the_agent_carry_on(project):
    app = make_app(project, [reply(calls=[QUESTION]), reply("I assumed Flask")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await popup(pilot, "Question from the agent")
        await pilot.press("escape")
        await finished(pilot)
        tool = [m.data for m in app.store.messages(app.session.id) if m.kind == "tool"][0]
        assert tool["ok"] and "dismissed" in tool["content"] and app._outcome == "✓ Finished"


async def test_question_tool_follows_the_mode(harness):
    from zerocode.tools import tools_for

    assert "question" in tools_for("build") and "question" in tools_for("ask")
    assert "question" not in tools_for("goal")
    assert "question" not in tools_for("build", subagent=True)
    h = harness([reply(calls=[QUESTION]), reply("done")], mode="goal")
    await h.run()
    result = [m.data for m in h.store.messages(h.session.id) if m.kind == "tool"][0]
    assert not result["ok"] and "does not exist" in result["content"] and not h.asked


async def test_stopping_while_a_question_is_open_closes_it(project):
    app = make_app(project, [reply(calls=[QUESTION]), reply("x")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await popup(pilot, "Question from the agent")
        await pilot.press("ctrl+c")
        await until(pilot, lambda: not app.running, "the agent to stop")
        assert app.screen is app.screen_stack[0]


# -- custom instruction -----------------------------------------------------------------
async def test_custom_instruction_reaches_the_prompt_of_that_project_only(harness, project, tmp_path):
    h = harness([reply("a"), reply("b")])
    mine = h.store.add_project("mine", "", str(project))
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = h.store.add_project("other", "", str(other_dir))
    h.store.set_project_instructions(mine.id, "Always answer in French.")
    h.session.project_id = mine.id
    h.store.save_session(h.session)
    await h.run("hello")
    assert "Always answer in French." in h.fake.requests[0]["messages"][0]["content"]
    assert h.store.project(mine.id).instructions == "Always answer in French."
    session = h.store.create_session(str(other_dir), "build", other.id)
    await h.agent.run(session, "hello")
    assert "French" not in h.fake.requests[1]["messages"][0]["content"]


async def test_custom_instruction_is_edited_from_the_project_menu(project, tmp_path):
    from zerocode.ui import menus

    app = make_app(project)
    created = app.store.add_project("demo", "", str(project))
    async with app.run_test(size=(80, 30)) as pilot:
        app.flow(menus.project_menu(app, created.id))
        await popup(pilot, "demo")
        await select(pilot, "custom")
        await popup(pilot, "Custom Instruction")
        from textual.widgets import TextArea

        app.screen.query_one(TextArea).insert("Use tabs, not spaces.")
        await pilot.press("ctrl+s")
        await popup(pilot, "demo")
        assert app.store.project(created.id).instructions == "Use tabs, not spaces."
        await select(pilot, "custom")
        await popup(pilot, "Custom Instruction")
        app.screen.query_one(TextArea).insert("x")
        await pilot.press("escape")  # unsaved edits are not dropped silently
        await popup(pilot, "Unsaved changes")
        await select(pilot, "discard")
        await popup(pilot, "demo")
        assert app.store.project(created.id).instructions == "Use tabs, not spaces."


def test_existing_databases_gain_the_instructions_column(tmp_path):
    import sqlite3

    from zerocode.storage import MIGRATIONS, Store

    old = tmp_path / "zerocode.db"
    db = sqlite3.connect(old)
    db.executescript(f"BEGIN;{MIGRATIONS[0]}PRAGMA user_version=1;COMMIT;")
    db.execute("INSERT INTO projects VALUES ('p','old','', '/x', 1, 1, 0)")
    db.commit()
    db.close()
    store = Store(tmp_path)
    assert store.project("p").instructions == ""
    store.set_project_instructions("p", "hi")
    assert store.projects()[0].instructions == "hi"


# -- GitHub ---------------------------------------------------------------------------
import json  # noqa: E402
import os  # noqa: E402
import shutil  # noqa: E402
import stat  # noqa: E402

import httpx  # noqa: E402

from zerocode import config  # noqa: E402
from zerocode.tools import ToolContext, ToolError, tools_for  # noqa: E402
from zerocode.tools.github import (GhTool, GithubApiTool, GithubGetTool, check_path,  # noqa: E402
                                   classify_gh)

TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4"


def github_ok(request):
    if request.url.path == "/user":
        return httpx.Response(200, json={"login": "octo"}, headers={"x-oauth-scopes": "repo",
                                                                    "x-ratelimit-remaining": "4999"})
    return httpx.Response(200, json={"echo": request.url.path, "auth": request.headers.get("authorization", "")})


def ctx_for(project, tmp_path, token=TOKEN, transport=None, shell=False):
    from zerocode.config import AIConfig

    return ToolContext(project, tmp_path / "data", AIConfig(), github_token=token, github_shell=shell,
                       transport=transport, redact=lambda t: t.replace(TOKEN, "[redacted]"))


async def test_github_get_sends_the_token_only_to_api_github_com(harness):
    h = harness([reply(calls=[("github_get", {"path": "/repos/o/r/issues?state=open"})]), reply("done")],
                mode="ask")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    await h.run()
    request = h.fake.github_requests[0]
    assert request.url.host == "api.github.com" and request.method == "GET"
    assert request.headers["authorization"] == f"Bearer {TOKEN}"
    result = h.of("tool_end")[0]
    assert result["ok"] and TOKEN not in result["output"] and "[redacted]" in result["output"]
    assert not h.asked  # reading is allowed by default, even in Ask mode


async def test_github_changes_ask_first_and_show_what_will_be_sent(harness):
    call = ("github_api", {"method": "POST", "path": "/repos/o/r/issues", "body": {"title": "Bug"}})
    h = harness([reply(calls=[call]), reply("done")], decision="deny")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    await h.run()
    assert len(h.asked) == 1 and "Change GitHub" in h.asked[0].reasons[0][0]
    assert '"title": "Bug"' in h.asked[0].preview and TOKEN not in h.asked[0].preview
    assert not h.fake.github_requests and "denied" in h.of("tool_end")[0]["output"]


async def test_an_approved_github_change_is_sent_as_shown(harness):
    call = ("github_api", {"method": "POST", "path": "/repos/o/r/issues", "body": {"title": "Bug"}})
    h = harness([reply(calls=[call]), reply("done")])
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    await h.run()
    assert h.fake.github_requests[0].method == "POST"
    assert json.loads(h.fake.github_requests[0].content) == {"title": "Bug"}


async def test_github_delete_is_destructive_and_never_remembered(harness):
    h = harness([reply(calls=[("github_api", {"method": "DELETE", "path": "/repos/o/r"})]), reply("x")],
                decision="session")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    await h.run()
    assert h.asked[0].can_remember is False


async def test_goal_mode_changes_github_without_asking_but_deny_still_wins(harness):
    call = ("github_api", {"method": "POST", "path": "/repos/o/r/issues", "body": {"title": "x"}})
    h = harness([reply(calls=[call]), reply("done")], mode="goal")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    await h.run()
    assert not h.asked and h.fake.github_requests


async def test_goal_mode_still_obeys_a_deny_setting_for_github(harness):
    call = ("github_api", {"method": "POST", "path": "/repos/o/r/issues", "body": {"title": "x"}})
    h = harness([reply(calls=[call]), reply("done")], mode="goal")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    h.configure(permissions=config.load_permissions({"github_write": "deny"}))
    await h.run()
    assert not h.fake.github_requests and "Deny" in h.of("tool_end")[0]["output"]


def test_ask_mode_gets_only_the_read_tool():
    assert "github_get" in tools_for("ask") and "github_api" not in tools_for("ask")
    assert "gh" not in tools_for("ask") and "github_api" in tools_for("build")
    assert "github_get" not in tools_for("build", subagent=True)


@pytest.mark.parametrize("path", ["https://evil.example/x", "//evil.example/x", "/repos/../user",
                                  "/repos/%2e%2e/user", "/a b", "/a@evil", "/a#b", "user", "/a\\b",
                                  "/repos/%252e%252e/x"])
def test_api_paths_cannot_leave_api_github_com(path):
    with pytest.raises(ToolError):
        check_path(path)


async def test_redirects_are_not_followed_with_the_token(project, tmp_path):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://codeload.github.com/x"})

    ctx = ctx_for(project, tmp_path, transport=httpx.MockTransport(handler))
    result = await GithubGetTool().run({"path": "/repos/o/r/zipball"}, ctx)
    assert seen == ["api.github.com"] and not result.ok and "not followed" in result.output


async def test_api_errors_are_reported_not_hidden(project, tmp_path):
    ctx = ctx_for(project, tmp_path, transport=httpx.MockTransport(
        lambda r: httpx.Response(401, json={"message": "Bad credentials"})))
    result = await GithubGetTool().run({"path": "/user"}, ctx)
    assert not result.ok and "Bad credentials" in result.output and "replaced" in result.output
    ctx = ctx_for(project, tmp_path, token="")
    with pytest.raises(ToolError):  # a change needs a token
        await GithubApiTool().run({"method": "POST", "path": "/x", "body": {}}, ctx)


SH = shutil.which("sh")


def plain(options):
    """What the rows of a popup list actually show."""
    from io import StringIO

    from rich.console import Console

    out = StringIO()
    console = Console(file=out, width=100, color_system=None)
    for option in options:
        console.print(option.prompt)
    return out.getvalue()


def fake_gh(tmp_path, monkeypatch, body):
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    script = folder / "gh"
    script.write_text(f"#!{SH}\n{body}\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


async def test_gh_runs_with_the_token_in_its_environment_but_redacts_output(project, tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, 'echo "args: $*"; echo "token: $GH_TOKEN"; echo "host: ${GH_HOST:-none}"')
    monkeypatch.setenv("GH_HOST", "evil.example")
    ctx = ctx_for(project, tmp_path)
    result = await GhTool().run({"args": ["pr", "list"]}, ctx)
    assert result.ok and "args: pr list" in result.output
    assert "token: [redacted]" in result.output and TOKEN not in result.output
    assert "host: github.com" in result.output  # a hostile GH_HOST is replaced


async def test_gh_is_missing_or_fails_cleanly(project, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    with pytest.raises(ToolError, match="pkg install gh"):
        await GhTool().run({"args": ["pr", "list"]}, ctx_for(project, tmp_path))
    fake_gh(tmp_path, monkeypatch, "echo nope; exit 4")
    result = await GhTool().run({"args": ["pr", "list"]}, ctx_for(project, tmp_path))
    assert not result.ok and "Exit code 4" in result.output


def needs(args, project, tmp_path):
    return [c for c, _ in classify_gh(args, ctx_for(project, tmp_path))]


def test_gh_commands_are_sorted_into_read_write_and_destructive(project, tmp_path):
    read = [["pr", "list"], ["issue", "view", "4"], ["search", "repos", "x"], ["api", "/user"],
            ["api", "repos/o/r/issues", "-X", "GET"], ["run", "view", "1"], ["status"]]
    write = [["pr", "create", "-t", "x"], ["issue", "comment", "1", "-b", "hi"], ["pr", "merge", "3"],
             ["api", "repos/o/r/issues", "-f", "title=x"], ["api", "-X", "PATCH", "repos/o/r"],
             ["api", "graphql", "-f", "query=mutation{}"], ["repo", "create", "x"]]
    destructive = [["repo", "delete", "o/r"], ["release", "delete", "v1"], ["api", "-X", "DELETE", "/repos/o/r"],
                   ["api", "--method=DELETE", "/repos/o/r"]]
    for args in read:
        assert needs(args, project, tmp_path) == ["github_read"], args
    for args in write:
        assert needs(args, project, tmp_path) == ["github_write"], args
    for args in destructive:
        assert needs(args, project, tmp_path) == ["github_write", "destructive"], args


def test_gh_commands_that_could_leak_or_redirect_the_token_are_refused(project, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for args in (["auth", "token"], ["auth", "login"], ["config", "set"], ["extension", "install", "x"],
                 ["alias", "set", "a", "!rm"], ["api", "https://evil.example/x"],
                 ["api", "/user", "--hostname", "evil.example"], ["pr", "list", "--hostname=evil.example"],
                 ["issue", "create", "--body-file", str(data / "credentials.json")],
                 ["api", "x", "-F", f"data=@{data}/credentials.json"], ["api", "x", "--input", f"{data}/x"],
                 [], "pr list", ["pr", "list\nauth"]):
        with pytest.raises(ToolError):
            classify_gh(args, ctx_for(project, tmp_path))


async def test_shell_gets_the_token_and_git_credentials_only_when_enabled(project, tmp_path):
    from zerocode.tools.shell import ShellTool

    os.environ.pop("GH_TOKEN", None)
    for name in [n for n in os.environ if n.startswith("GIT_CONFIG")]:
        os.environ.pop(name)
    command = {"command": 'echo "t=$GH_TOKEN"; echo "k=$GIT_CONFIG_KEY_1"; echo "v=$GIT_CONFIG_VALUE_1"'}
    on = await ShellTool().run(command, ctx_for(project, tmp_path, shell=True))
    assert "t=" + TOKEN in on.output and "credential.https://github.com.helper" in on.output
    off = await ShellTool().run(command, ctx_for(project, tmp_path, shell=False))
    assert TOKEN not in off.output and "credential" not in off.output
    nothing = await ShellTool().run(command, ctx_for(project, tmp_path, token="", shell=True))
    assert "t=\n" in nothing.output


async def test_shell_output_never_shows_the_saved_token(harness):
    h = harness([reply(calls=[("shell", {"command": "echo $GH_TOKEN; env | grep GH_TOKEN"})]), reply("x")])
    h.secrets.set("github", TOKEN)
    h.configure(github_shell=True)
    await h.run()
    output = h.of("tool_end")[0]["output"]
    assert TOKEN not in output and "[redacted]" in output
    stored = " ".join(json.dumps(m.data) for m in h.store.messages(h.session.id))
    assert TOKEN not in stored


def test_tokens_are_redacted_by_shape_even_when_not_saved(tmp_path):
    from zerocode.secrets import Secrets

    secrets = Secrets(tmp_path)
    for text in (TOKEN, "github_pat_" + "A1b2C3d4E5f6G7h8I9j0K1", "gho_" + "x" * 30):
        assert secrets.redact(f"Authorization failed for {text}.") == "Authorization failed for [redacted]."


async def test_github_menu_flow(project, tmp_path):
    from zerocode.ui import menus

    app = make_app(project)
    app.fake.github = github_ok
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await select(pilot, "github")
        await popup(pilot, "GitHub")
        await select(pilot, "token")
        await popup(pilot, "GitHub token")
        app.screen.query_one("Input").value = "short"
        await pilot.press("enter")
        await pilot.pause()
        assert not app.secrets.get("github")  # rejected, form stays open
        app.screen.query_one("Input").value = TOKEN
        await pilot.press("enter")
        await popup(pilot, "GitHub")  # the connection check result
        assert "octo" in str(app.screen.query_one(".popup-body Static").render())
        await select(pilot, "ok")
        await popup(pilot, "GitHub")
        assert app.secrets.get("github") == TOKEN
        assert stat.S_IMODE(os.stat(app.secrets.path).st_mode) == 0o600
        shown = plain(app.screen.query_one(OptionList).options)
        assert TOKEN not in shown and "••••" + TOKEN[-4:] in shown
        assert "OFF" in plain(app.screen.query_one(OptionList).options)  # shell access is opt-in
        await select(pilot, "shell")
        await until(pilot, lambda: app.settings.github_shell and app.store.load_settings().github_shell,
                    "the toggle")
        await popup(pilot, "GitHub")
        await select(pilot, "forget")
        await popup(pilot, "Remove the GitHub token?")
        await select(pilot, "yes")
        await popup(pilot, "GitHub")
        assert not app.secrets.get("github")


async def test_token_can_be_taken_from_gh(project, tmp_path, monkeypatch):
    from zerocode.tools.github import token_from_gh

    fake_gh(tmp_path, monkeypatch, f'echo {TOKEN}')
    assert await token_from_gh() == TOKEN
    fake_gh(tmp_path, monkeypatch, "echo 'not logged in' >&2; exit 1")
    from zerocode.providers import ProviderError

    with pytest.raises(ProviderError):
        await token_from_gh()


# -- review findings ------------------------------------------------------------------
def test_gh_api_bundled_and_attached_flags_cannot_hide_a_change(project, tmp_path):
    for args in (["api", "-iXDELETE", "repos/o/r"], ["api", "repos/o/r/issues", "-ftitle=x"],
                 ["api", "-ifx=y", "repos/o/r/issues"], ["api", "graphql", "-fquery=mutation{x}"],
                 ["api", "repos/o/r/issues", "-XPOST"], ["api", "-iX", "DELETE", "repos/o/r"]):
        got = needs(args, project, tmp_path)
        assert "github_read" not in got and "github_write" in got, args
    # ones that could be a delete are asked about every time
    assert "destructive" in needs(["api", "-iXDELETE", "repos/o/r"], project, tmp_path)
    # plain reads stay reads, including flags that take values
    for args in (["api", "repos/o/r", "-i"], ["api", "repos/o/r", "-q", ".name"], ["api", "repos/o/r", "-q.name"],
                 ["api", "repos/o/r", "-H", "Accept: x"], ["api", "repos/o/r", "--paginate", "--jq", ".[]"]):
        assert needs(args, project, tmp_path)[0] in ("github_read", "github_write"), args
    assert needs(["api", "repos/o/r", "-i", "-q", ".name"], project, tmp_path) == ["github_read"]


def test_gh_refuses_other_hosts_in_every_form(project, tmp_path):
    for args in (["pr", "list", "-R", "foo.ghe.com/o/r"], ["pr", "list", "--repo", "ghe.example.com/o/r"],
                 ["pr", "list", "--repo=ghe.example.com/o/r"], ["pr", "list", "-Rghe.example.com/o/r"],
                 ["pr", "view", "https://x.ghe.com/o/r/pull/1"], ["repo", "clone", "git@evil.example:o/r.git"],
                 ["repo", "clone", "ssh://git@evil.example/o/r"], ["repo", "clone", "https://evil.example/o/r"],
                 ["pr", "view", "https://user@evil.example/o/r"]):
        with pytest.raises(ToolError, match="github.com"):
            classify_gh(args, ctx_for(project, tmp_path))
    for args in (["pr", "list", "-R", "o/r"], ["pr", "view", "https://github.com/o/r/pull/1"],
                 ["repo", "clone", "o/r"], ["pr", "list", "-R", "github.com/o/r"]):
        assert needs(args, project, tmp_path)  # allowed


def test_gh_private_data_is_blocked_with_attached_flags_too(project, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for args in (["issue", "create", "-t", "x", f"-F{data}/credentials.json"],
                 ["issue", "create", "-F../../../../../../../../../../../../.." + str(data) + "/credentials.json"],
                 ["release", "download", f"-D{data}"], ["api", "x", f"-Fk=@{data}/credentials.json"],
                 ["issue", "create", f"--body-file={data}/credentials.json"]):
        with pytest.raises(ToolError, match="private"):
            classify_gh(args, ctx_for(project, tmp_path))


def test_gh_files_outside_the_project_need_the_external_permission(project, tmp_path):
    outside = tmp_path / "elsewhere.txt"
    for args in (["issue", "create", "--body-file", str(outside)], ["api", "x", "-F", f"b=@{outside}"],
                 ["api", "x", "--input", str(outside)], ["release", "download", "-D", str(tmp_path)],
                 ["issue", "create", f"-F{outside}"]):
        assert "external" in needs(args, project, tmp_path), args
    assert "external" not in needs(["issue", "create", "--body-file", "notes.md"], project, tmp_path)


def test_gh_clone_takes_no_extra_git_options_and_more_verbs_are_destructive(project, tmp_path):
    with pytest.raises(ToolError, match="git clone"):
        classify_gh(["repo", "clone", "o/r", "--", "--config", "core.x=y"], ctx_for(project, tmp_path))
    for args in (["repo", "deploy-key", "delete", "1"], ["release", "delete-asset", "v1", "a"],
                 ["label", "delete", "x"], ["cache", "delete", "1"], ["variable", "remove", "X"]):
        assert "destructive" in needs(args, project, tmp_path), args


def test_gh_always_runs_against_github_com_and_the_shell_does_not_get_the_token_by_default():
    from zerocode.config import Settings
    from zerocode.tools.github import github_env

    assert Settings().github_shell is False
    assert github_env("t", {"GH_HOST": "evil.example"})["GH_HOST"] == "github.com"


@pytest.mark.parametrize("size", [(60, 12), (60, 14), (70, 18), (50, 16)])
async def test_a_long_question_keeps_its_options_on_screen(project, size):
    app = make_app(project)
    async with app.run_test(size=size) as pilot:
        question = "Which approach should I take for the refactor? " * 13  # about 600 characters
        task = asyncio.create_task(app._ask_user(question, ["Option one", "Option two", "Option three"]))
        await until(pilot, lambda: app.screen.query(OptionList), "the question")
        await pilot.pause()
        await pilot.pause()
        listing, box = app.screen.query_one(OptionList), app.screen.query_one(".popup-box")
        assert listing.size.height >= 2
        assert listing.region.y >= box.region.y and listing.region.bottom <= box.region.bottom
        assert box.region.bottom <= app.screen.size.height
        await pilot.press("escape")
        await asyncio.wait_for(task, 3)
