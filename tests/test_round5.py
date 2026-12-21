"""The button beside the text box, follow-ups, the GitHub popup and its login, and session tabs."""

import asyncio

import pytest
from fake import error, reply
from test_ui import finished, make_app, send, until

from zerocode.ui.widgets import Chip, Composer, UserMessage


def allow_shell(app):
    settings = app.store.load_settings()
    settings.permissions["shell"] = "allow"
    app.store.save_settings(settings)


def last_user(body):
    return [m for m in body["messages"] if m["role"] == "user"][-1]["content"]


def label(app):
    return str(app.main.query_one("#action", Chip).render())


# -- the button -------------------------------------------------------------------
async def test_button_is_send_when_there_is_text_and_continue_when_there_is_none(project):
    app = make_app(project, [error(500, "down"), error(500, "down"), reply("again")])
    settings = app.store.load_settings()
    settings.ai.retry_limit, settings.ai.retry_backoff = 1, 0.1
    app.store.save_settings(settings)
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause()
        assert app.action_kind() == "idle" and label(app) == "↑"  # nothing to send or continue
        composer = app.main.query_one(Composer)
        composer.text = "do it"
        await pilot.pause()
        assert app.action_kind() == "send"
        await pilot.click("#action")  # the button sends, Enter is not needed
        await finished(pilot)
        assert app._outcome == "✗ Failed" and composer.text == ""
        assert app.action_kind() == "continue" and label(app) == "▶ Continue"
        composer.text = "no, do this instead"
        await pilot.pause()
        assert app.action_kind() == "send" and label(app) == "↑"  # typing turns Continue into send
        composer.text = ""
        await pilot.pause()
        assert app.action_kind() == "continue"
        await pilot.click("#action")
        await finished(pilot)
        assert app.action_kind() == "idle"
        assert [str(m.render()) for m in app.main.query(UserMessage)] == ["do it", "▶ Continue"]


async def test_enter_still_sends(project):
    app = make_app(project, [reply("ok")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "hello")
        await finished(pilot)
        assert "hello" in last_user(app.fake.requests[-1])


# -- follow-ups while the agent works -----------------------------------------------
def slow_run(*more):
    return [reply(calls=[("shell", {"command": "sleep 1"})]), reply("first done"), *more]


async def test_a_follow_up_is_queued_and_sent_when_the_run_finishes(project):
    app = make_app(project, slow_run(reply("second done")))
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        assert app.action_kind() == "stop" and label(app) == "■ Stop"
        composer = app.main.query_one(Composer)
        composer.text = "and also second"
        await pilot.pause()
        assert app.action_kind() == "follow" and label(app) == "↳ Follow up"
        await pilot.click("#action")
        await pilot.pause()
        assert app.queued and composer.text == "" and app.main.query_one("#queued").display
        assert "second" in str(app.main.query_one("#queued").render())
        await until(pilot, lambda: len(app.fake.requests) >= 3 and not app.running, "the follow-up to run")
        await finished(pilot)
        assert "and also second" in last_user(app.fake.requests[-1])
        assert not app.queued and not app.main.query_one("#queued").display
        assert [str(m.render()) for m in app.main.query(UserMessage)] == ["first", "and also second"]


async def test_enter_while_working_queues_too(project):
    app = make_app(project, slow_run(reply("second done")))
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running, "the run")
        await send(pilot, "next please")  # Enter
        assert [t for t, _ in app.queued] == ["next please"]
        await until(pilot, lambda: len(app.fake.requests) >= 3 and not app.running, "the follow-up")
        await finished(pilot)
        assert "next please" in last_user(app.fake.requests[-1])


async def test_a_stopped_run_returns_the_follow_up_to_the_text_box(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 20"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        await send(pilot, "second")
        assert app.queued
        await pilot.press("escape", "escape")
        await finished(pilot)
        composer = app.main.query_one(Composer)
        assert not app.queued and composer.text == "second"  # not sent by surprise
        assert len(app.fake.requests) == 1


async def test_tapping_the_queued_line_takes_it_back(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 20"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        await send(pilot, "one")
        await send(pilot, "two")
        assert "(+1)" in str(app.main.query_one("#queued").render())
        await pilot.click("#queued")
        await pilot.pause()
        assert not app.queued and app.main.query_one(Composer).text == "one\n\ntwo"
        app.stop_agent()
        await finished(pilot)


async def test_the_stop_button_stops_the_agent_with_one_tap(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 20"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        await pilot.click("#action")
        await finished(pilot)
        assert app._outcome == "■ Stopped"


# -- the GitHub popup -----------------------------------------------------------------
import os  # noqa: E402
import stat  # noqa: E402

import httpx  # noqa: E402
from test_round4 import SH, TOKEN, fake_gh, github_ok, needs, plain  # noqa: E402
from test_ui import popup, select  # noqa: E402
from textual.widgets import Button, OptionList, Static  # noqa: E402

from zerocode import config  # noqa: E402
from zerocode.paths import data_dir  # noqa: E402
from zerocode.tools import github as gh  # noqa: E402
from zerocode.ui.popups import LoginPopup  # noqa: E402


def body_text(app):
    return "\n".join(str(w.render()) for w in app.screen.query(".popup-body Static"))


async def open_github(pilot, app):
    await pilot.press("ctrl+p")
    await popup(pilot, "Menu")
    await select(pilot, "github")
    await until(pilot, lambda: app.screen.query("#menu-button"), "the GitHub popup")


def button_label(app):
    return str(app.screen.query_one("#menu-button", Button).label)


async def test_github_popup_has_a_white_connect_button_and_then_shows_the_profile(project):
    app = make_app(project)
    app.fake.github = github_ok
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        assert button_label(app) == "Connect" and "Connect GitHub so the agent" in body_text(app)
        app.screen.query_one("#menu-button", Button).press()
        await popup(pilot, "Connect GitHub")
        rows = plain(app.screen.query_one(OptionList).options)
        assert "Browser login" in rows and "Access token" in rows
        await select(pilot, "token")
        await popup(pilot, "GitHub token")
        app.screen.query_one("Input").value = "short"
        await pilot.press("enter")
        await pilot.pause()
        assert not app.secrets.get("github")  # refused, the form stays
        app.screen.query_one("Input").value = TOKEN
        await pilot.press("enter")
        await until(pilot, lambda: app.screen.query("#menu-button") and button_label(app) == "Disconnect",
                    "the connected popup")
        text = body_text(app)
        assert "Octo Cat (@octo)" in text and "Builds things." in text and "8 public repos" in text
        assert "3 followers" in text and "Free plan" in text and "repo, workflow" in text
        assert "an access token" in text and TOKEN not in text and "••••" + TOKEN[-4:] in text
        assert stat.S_IMODE(os.stat(app.secrets.path).st_mode) == 0o600
        assert app.secrets.get("github") == TOKEN
        # disconnect
        app.screen.query_one("#menu-button", Button).press()
        await popup(pilot, "Disconnect GitHub?")
        await select(pilot, "yes")
        await until(pilot, lambda: app.screen.query("#menu-button") and button_label(app) == "Connect",
                    "the disconnected popup")
        assert not app.secrets.get("github") and app.github_info is None


async def test_the_project_repository_is_shown_and_given_to_the_agent(project):
    (project / ".git").mkdir()
    (project / ".git" / "config").write_text(
        '[core]\n\tbare = false\n[remote "upstream"]\n\turl = https://github.com/other/thing.git\n'
        '[remote "origin"]\n\turl = git@github.com:octo/hello-world.git\n\tfetch = +refs/heads/*\n')
    assert gh.detect_repo(project) == "octo/hello-world"
    app = make_app(project, [reply("ok")])
    app.secrets.set("github", TOKEN)
    app.fake.github = github_ok
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        await until(pilot, lambda: "Project repository: octo/hello-world" in body_text(app), "the repo line")
        await pilot.press("escape")
        await pilot.press("escape")
        await send(pilot, "hi")
        await finished(pilot)
        assert "GitHub repository is octo/hello-world" in app.fake.requests[-1]["messages"][0]["content"]


def test_remote_addresses_are_parsed_strictly():
    good = {"https://github.com/o/r.git": "o/r", "https://tok@github.com/o/r": "o/r",
            "git@github.com:o/r.git": "o/r", "ssh://git@github.com/o/r.git": "o/r", "https://github.com/o/r/": "o/r"}
    for url, want in good.items():
        assert gh.parse_remote(url) == want, url
    for url in ("https://evil.example/o/r", "https://github.com.evil.example/o/r", "https://github.com/o",
                "git@gitlab.com:o/r.git", "https://github.com/o/r;rm -rf", "", "file:///github.com/o/r"):
        assert gh.parse_remote(url) == "", url
    assert gh.detect_repo("/nonexistent/folder") == ""


async def test_github_permissions_live_in_the_github_popup_not_in_settings(project):
    app = make_app(project)
    app.fake.github = github_ok
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        await select(pilot, "permissions")
        await popup(pilot, "GitHub permissions")
        rows = plain(app.screen.query_one(OptionList).options)
        assert "Read GitHub" in rows and "Change GitHub" in rows and "Delete on GitHub" in rows
        assert "Shell commands may use the token" in rows and "OFF" in rows
        await select(pilot, "github_write")  # ask -> deny
        await select(pilot, "github_delete")  # ask -> deny (never "allow")
        await select(pilot, "github_delete")  # deny -> ask
        policy = app.store.load_settings().permissions
        assert policy["github_write"] == "deny" and policy["github_delete"] == "ask"
        for _ in range(3):  # a delete can only be ask or deny
            await select(pilot, "github_delete")
            assert app.store.load_settings().permissions["github_delete"] in ("ask", "deny")
        await select(pilot, "shell")
        await until(pilot, lambda: app.store.load_settings().github_shell, "the shell switch")
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await select(pilot, "settings")
        await popup(pilot, "Settings")
        await select(pilot, "permissions")
        await popup(pilot, "Permissions")
        rows = plain(app.screen.query_one(OptionList).options)
        assert "Run shell commands" in rows and "GitHub" not in rows.replace("GitHub: see", "")


async def test_a_delete_on_github_can_be_denied_on_its_own(harness):
    h = harness([reply(calls=[("github_api", {"method": "DELETE", "path": "/repos/o/r"})]), reply("x")],
                decision="once")
    h.secrets.set("github", TOKEN)
    h.fake.github = github_ok
    h.configure(permissions=config.load_permissions({"github_delete": "deny", "github_write": "allow"}))
    await h.run()
    assert not h.fake.github_requests and "GitHub → Permissions" in h.of("tool_end")[0]["output"]
    assert config.permission_choices("github_delete") == ("ask", "deny")


def test_gh_deletes_use_the_delete_permission(project, tmp_path):
    assert needs(["repo", "delete", "o/r"], project, tmp_path) == ["github_write", "github_delete"]


# -- browser login -------------------------------------------------------------------
LOGIN_SCRIPT = r'''
case "$1 $2" in
  "auth login")
    echo "args=$*" > "{marker}"
    echo "cfg=$GH_CONFIG_DIR" >> "{marker}"
    echo "gitcfg=$GIT_CONFIG_GLOBAL" >> "{marker}"
    echo "token_env=${{GH_TOKEN:-none}}" >> "{marker}"
    mkdir -p "$GH_CONFIG_DIR"; touch "$GH_CONFIG_DIR/hosts.yml"
    echo "! First copy your one-time code: ABCD-1234"
    echo "Open this URL to continue in your web browser: https://github.com/login/device"
    while [ ! -f "{go}" ]; do sleep 0.05; done
    echo finished >> "{marker}"
    cat "{go}" | grep -q fail && {{ echo "authentication timed out: the device code has expired" >&2; exit 1; }}
    echo "✓ Authentication complete."
    ;;
  "auth token") echo {token} ;;
esac
'''


def login_gh(tmp_path, monkeypatch):
    marker, go = tmp_path / "marker", tmp_path / "go"
    fake_gh(tmp_path, monkeypatch, LOGIN_SCRIPT.format(marker=marker, go=go, token=TOKEN))
    return marker, go


async def start_browser_login(pilot, app):
    await open_github(pilot, app)
    app.screen.query_one("#menu-button", Button).press()
    await popup(pilot, "Connect GitHub")
    await select(pilot, "browser")
    await until(pilot, lambda: isinstance(app.screen, LoginPopup) and app.screen.code, "the one-time code")


async def test_browser_login_answers_gh_questions_shows_the_code_and_saves_the_token(project, tmp_path, monkeypatch):
    marker, go = login_gh(tmp_path, monkeypatch)
    app = make_app(project)
    app.fake.github = github_ok
    async with app.run_test(size=(80, 34)) as pilot:
        await start_browser_login(pilot, app)
        screen = app.screen
        assert screen.code == "ABCD-1234"
        assert str(screen.query_one("#login-code", Static).render()) == "ABCD-1234"
        assert "github.com/login/device" in str(screen.query_one("#login-url", Static).render())
        assert not screen.query_one("#open", Button).disabled and not screen.query_one("#copy", Button).disabled
        screen.query_one("#copy", Button).press()
        await until(pilot, lambda: "copy" in str(screen.query_one("#login-status", Static).render()).lower(), "copy")
        screen.query_one("#open", Button).press()
        await until(pilot, lambda: "browser" in str(screen.query_one("#login-status", Static).render()).lower(),
                    "the browser message")
        # gh got every answer as a flag, in a private folder, and no token
        lines = dict(line.split("=", 1) for line in marker.read_text().splitlines())
        for flag in ("--hostname github.com", "--git-protocol https", "--web", "--skip-ssh-key",
                     "--insecure-storage", "--scopes repo,read:org,workflow,gist"):
            assert flag in lines["args"], flag
        folder = data_dir() / "gh-login"
        assert lines["cfg"].startswith(str(folder)) and lines["gitcfg"].startswith(str(folder))
        assert lines["token_env"] == "none"
        go.write_text("ok")  # the user approves on github.com
        await until(pilot, lambda: not isinstance(app.screen, LoginPopup) and app.secrets.get("github"), "saving")
        assert app.secrets.get("github") == TOKEN and app.store.get("github_via") == "browser"
        assert not folder.exists()  # gh's own copy of the login is gone
        await until(pilot, lambda: app.screen.query("#menu-button") and "Octo Cat" in body_text(app), "the profile")
        assert "browser login" in body_text(app) and button_label(app) == "Disconnect"
        assert TOKEN not in body_text(app)


async def test_browser_login_failure_is_explained_and_nothing_is_saved(project, tmp_path, monkeypatch):
    login_gh(tmp_path, monkeypatch)
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await start_browser_login(pilot, app)
        (tmp_path / "go").write_text("fail")  # the code was not entered in time
        await until(pilot, lambda: not isinstance(app.screen, LoginPopup), "the failure")
        assert not app.secrets.get("github") and not (data_dir() / "gh-login").exists()
        assert any("expired" in str(n.message) for n in app._notifications)


async def test_cancelling_the_login_stops_gh_and_removes_its_folder(project, tmp_path, monkeypatch):
    marker, go = login_gh(tmp_path, monkeypatch)
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await start_browser_login(pilot, app)
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, LoginPopup), "the popup to close")
        await pilot.pause()
        assert not app.secrets.get("github") and not (data_dir() / "gh-login").exists()
        go.write_text("ok")  # a stopped gh would now try to finish: it must not be running
        await asyncio.sleep(0.4)
        assert "finished" not in marker.read_text()


async def test_browser_login_without_gh_says_how_to_install_it(project, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        app.screen.query_one("#menu-button", Button).press()
        await popup(pilot, "Connect GitHub")
        await select(pilot, "browser")
        await until(pilot, lambda: any("pkg install gh" in str(n.message) for n in app._notifications), "the hint")


async def test_the_login_popup_fits_a_phone_held_sideways(project, tmp_path, monkeypatch):
    login_gh(tmp_path, monkeypatch)
    app = make_app(project)
    async with app.run_test(size=(100, 15)) as pilot:
        await start_browser_login(pilot, app)
        await pilot.pause()
        box = app.screen.query_one(".popup-box")
        for name in ("#login-code", "#open", "#copy"):
            region = app.screen.query_one(name).region
            assert region.y >= box.region.y and region.bottom <= box.region.bottom <= app.screen.size.height, name
        await pilot.press("escape")


# -- the top bar ------------------------------------------------------------------------
def tab_texts(app):
    return [str(c.render()) for c in app.main.query("#tab-list .tab")]


def active_tab(app):
    return [str(c.render()) for c in app.main.query("#tab-list .tab.active")]


async def settle(pilot):
    await pilot.pause()
    await pilot.pause()


async def test_the_top_bar_shows_tabs_and_plus_opens_a_new_chat_in_the_same_project(project):
    app = make_app(project, [reply("one"), reply("two")])
    made = app.store.add_project("game", "", str(project))
    async with app.run_test(size=(60, 30)) as pilot:
        app.new_chat(made)
        await settle(pilot)
        assert tab_texts(app) == ["New chat"] and active_tab(app) == ["New chat"]
        assert app.main.query_one("#new-tab").display
        await send(pilot, "first question")
        await finished(pilot)
        await settle(pilot)
        assert tab_texts(app) == ["first question"] and active_tab(app) == ["first question"]
        first = app.session
        await pilot.click("#new-tab")
        await settle(pilot)
        assert app.session is None and app.project.id == made.id
        assert tab_texts(app) == ["first question", "New chat"] and active_tab(app) == ["New chat"]
        await send(pilot, "second question")
        await finished(pilot)
        await settle(pilot)
        assert app.session.id != first.id and app.session.project_id == made.id
        assert tab_texts(app) == ["first question", "second question"]
        # tapping the first tab opens that chat, with its history
        await pilot.click(".tab")
        await settle(pilot)
        assert app.session.id == first.id and active_tab(app) == ["first question"]
        assert [str(m.render()) for m in app.main.query(UserMessage)] == ["first question"]
        # tapping + on an empty chat does not pile up empty chats
        await pilot.click("#new-tab")
        await pilot.click("#new-tab")
        await settle(pilot)
        assert tab_texts(app).count("New chat") == 1


async def test_tabs_only_list_the_chats_of_this_project(project, tmp_path):
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    app = make_app(project, [reply("a"), reply("b")])
    mine = app.store.add_project("mine", "", str(project))
    theirs = app.store.add_project("theirs", "", str(other_dir))
    app.store.create_session(str(other_dir), "build", theirs.id, title="not mine")
    async with app.run_test(size=(60, 30)) as pilot:
        app.new_chat(mine)
        await send(pilot, "in mine")
        await finished(pilot)
        await settle(pilot)
        assert tab_texts(app) == ["in mine"]


async def test_tab_marks_show_working_waiting_and_failed(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 1"})]), reply("done"),
                             error(500, "down"), error(500, "down")])
    settings = app.store.load_settings()
    settings.ai.retry_limit, settings.ai.retry_backoff = 1, 0.1
    app.store.save_settings(settings)  # shell stays on "ask"
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "run it")
        await until(pilot, lambda: app.running and active_tab(app) and active_tab(app)[0].startswith("⚠"),
                    "the waiting mark")
        await pilot.press("down")  # leave the popup on the default and approve once
        app.screen.dismiss("once")
        await until(pilot, lambda: app.running and active_tab(app) and active_tab(app)[0].startswith("●"),
                    "the working mark")
        await finished(pilot)
        await settle(pilot)
        assert active_tab(app) == ["run it"]  # all well: no mark
        await send(pilot, "again")
        await finished(pilot)
        await settle(pilot)
        assert app._outcome == "✗ Failed" and active_tab(app)[0].startswith("✗")


async def test_you_cannot_switch_tabs_while_the_agent_works(project):
    app = make_app(project, [reply("one"), reply(calls=[("shell", {"command": "sleep 20"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "one")
        await finished(pilot)
        first = app.session
        await pilot.click("#new-tab")
        await settle(pilot)
        await send(pilot, "two")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        await pilot.click("#new-tab")
        await pilot.click(".tab")
        await settle(pilot)
        assert app.session.id != first.id and app.running
        app.stop_agent()
        await finished(pilot)


async def test_each_tab_keeps_its_own_unsent_text(project):
    app = make_app(project, [reply("one")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "one")
        await finished(pilot)
        composer = app.main.query_one(Composer)
        composer.text = "half-written thought"
        await pilot.click("#new-tab")
        await settle(pilot)
        assert composer.text == ""  # the new chat starts clean
        composer.text = "something for the new chat"
        await pilot.click(".tab")
        await settle(pilot)
        assert composer.text == "half-written thought"
        await pilot.click("#new-tab")
        await settle(pilot)
        assert composer.text == "something for the new chat"


async def test_the_top_bar_gives_way_on_a_short_screen(project):
    app = make_app(project)
    async with app.run_test(size=(100, 14)) as pilot:
        await settle(pilot)
        assert not app.main.query_one("#tabbar").display


async def test_the_top_bar_fits_a_narrow_phone(project):
    app = make_app(project)
    async with app.run_test(size=(44, 30)) as pilot:
        await settle(pilot)
        bar = app.main.query_one("#tabbar")
        assert bar.display and bar.region.width == 44 and bar.region.height == 1
        assert app.main.query_one("#new-tab").region.right <= 44


async def test_many_tabs_scroll_instead_of_overflowing(project):
    app = make_app(project)
    for number in range(12):
        app.store.create_session(str(project), "build", None, title=f"a long chat title number {number}")
    async with app.run_test(size=(44, 30)) as pilot:
        await settle(pilot)
        assert len(tab_texts(app)) <= 8 + 1  # the most recent ones, plus the new chat
        assert app.main.query_one("#new-tab").region.right <= 44


# -- review findings --------------------------------------------------------------------
import time  # noqa: E402

from zerocode.providers import ProviderError  # noqa: E402


async def test_a_sent_message_does_not_come_back_as_a_draft(project):
    app = make_app(project, [reply("one"), reply("two")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "first")
        await finished(pilot)
        composer = app.main.query_one(Composer)
        await pilot.click("#new-tab")
        await settle(pilot)
        composer.text = "abc"
        await pilot.click(".tab")  # leave with unsent text
        await settle(pilot)
        await pilot.click("#new-tab")
        await settle(pilot)
        assert composer.text == "abc"  # back where it was left
        await pilot.press("enter")
        await finished(pilot)
        await pilot.click("#new-tab")
        await settle(pilot)
        assert composer.text == ""  # sent once, not offered again


async def test_drafts_of_new_chats_are_per_project_and_a_reset_forgets_them(project, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    app = make_app(project)
    one = app.store.add_project("one", "", str(project))
    two = app.store.add_project("two", "", str(other))
    async with app.run_test(size=(60, 30)) as pilot:
        composer = app.main.query_one(Composer)
        app.new_chat(one)
        composer.text = "for one"
        app.new_chat(two)
        await settle(pilot)
        assert composer.text == ""
        composer.text = "for two"
        app.new_chat(one)
        await settle(pilot)
        assert composer.text == "for one"
        app.new_chat(two)
        await settle(pilot)
        assert composer.text == "for two"
        assert app.hard_reset()
        await settle(pilot)
        assert composer.text == "" and not app._drafts


async def test_files_over_the_limit_are_not_queued_silently(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 20"})]), reply("x")])
    allow_shell(app)
    async with app.run_test(size=(70, 30)) as pilot:
        await send(pilot, "first")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        app.pending = ["a", "b", "c"]
        await send(pilot, "one")
        app.pending = ["d", "e", "f"]
        await send(pilot, "two")  # 6 files would not all fit
        assert [t for t, _ in app.queued] == ["one"]
        assert app.main.query_one(Composer).text == "two" and len(app.pending) == 3
        assert any("files can wait" in str(n.message) for n in app._notifications)
        app.stop_agent()
        await finished(pilot)


async def test_a_login_that_breaks_closes_the_popup_with_a_message(project, monkeypatch):
    async def broken(folder, on_code):
        raise OSError("disk trouble")

    monkeypatch.setattr(gh, "browser_login", broken)
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        app.screen.query_one("#menu-button", Button).press()
        await popup(pilot, "Connect GitHub")
        await select(pilot, "browser")
        await until(pilot, lambda: any("login failed" in str(n.message) for n in app._notifications), "the message")
        assert not isinstance(app.screen, LoginPopup)


async def test_a_code_that_arrives_before_the_popup_is_ready_is_still_shown(project):
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        login = LoginPopup(None, None)
        login.set_code("ABCD-1234", "https://github.com/login/device")  # not on screen yet
        await app.push_screen(login)
        await settle(pilot)
        assert str(login.query_one("#login-code", Static).render()) == "ABCD-1234"
        assert not login.query_one("#open", Button).disabled


async def test_the_code_is_shown_before_a_slow_clipboard_helper_and_the_helper_is_stopped(project, tmp_path, monkeypatch):
    login_gh(tmp_path, monkeypatch)
    pid_file = tmp_path / "helper.pid"
    helper = tmp_path / "bin" / "termux-clipboard-set"
    helper.write_text(f"#!{SH}\necho $$ > {pid_file}\nsleep 30\n")
    helper.chmod(0o755)
    app = make_app(project)
    async with app.run_test(size=(80, 34)) as pilot:
        started = time.monotonic()
        await start_browser_login(pilot, app)
        assert time.monotonic() - started < 3  # not held up by the helper
        await until(pilot, lambda: pid_file.exists(), "the helper to start")
        pid = int(pid_file.read_text())
        await pilot.press("escape")
        await until(pilot, lambda: not isinstance(app.screen, LoginPopup), "the popup to close")
        for _ in range(100):  # the helper is stopped with the login
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("the clipboard helper is still running")


async def test_run_quiet_stops_a_helper_that_hangs(tmp_path):
    pid_file = tmp_path / "pid"
    script = tmp_path / "hang"
    script.write_text(f"#!{SH}\necho $$ > {pid_file}\nsleep 30\n")
    script.chmod(0o755)
    assert await gh.run_quiet([str(script)], timeout=0.5) is False
    pid = int(pid_file.read_text())
    await asyncio.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_deny_on_destructive_commands_still_blocks_github_deletes_after_an_upgrade():
    old = {"destructive": "deny", "github_write": "allow"}  # saved before github_delete existed
    assert config.load_permissions(old)["github_delete"] == "deny"
    assert config.load_permissions({"destructive": "deny", "github_delete": "ask"})["github_delete"] == "ask"
    assert config.load_permissions({"destructive": "ask"})["github_delete"] == "ask"
    assert config.load_permissions({"github_delete": "allow"})["github_delete"] == "ask"  # never "allow"


async def test_a_login_folder_left_by_a_crash_is_removed(project, tmp_path, monkeypatch):
    stale = data_dir() / "gh-login" / "config"
    stale.mkdir(parents=True)
    (stale / "hosts.yml").write_text("oauth_token: leftover\n")
    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        await settle(pilot)
        assert not (data_dir() / "gh-login").exists()  # gone when ZeroCode starts
    # and before a new login, and on a hard reset
    stale.mkdir(parents=True)
    (stale / "hosts.yml").write_text("oauth_token: leftover\n")
    marker, go = login_gh(tmp_path, monkeypatch)
    go.write_text("ok")
    assert await gh.browser_login(data_dir() / "gh-login", lambda *a: asyncio.sleep(0)) == TOKEN
    assert not (data_dir() / "gh-login").exists()
    stale.mkdir(parents=True)
    from zerocode import reset

    reset.hard_reset(app.registry)
    assert not (data_dir() / "gh-login").exists()


def test_a_symlinked_login_folder_is_unlinked_not_followed(tmp_path):
    target = tmp_path / "precious"
    target.mkdir()
    (target / "file.txt").write_text("keep")
    base = tmp_path / "data"
    base.mkdir()
    (base / "gh-login").symlink_to(target)
    gh.clean_login_folder(base)
    assert not (base / "gh-login").exists() and (target / "file.txt").read_text() == "keep"


async def test_login_does_not_wait_for_a_helper_holding_gh_output_open(tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, f'''
case "$1 $2" in
  "auth login") echo "! First copy your one-time code: ABCD-1234"; (sleep 20 &) ; echo done ;;
  "auth token") echo {TOKEN} ;;
esac''')
    started = time.monotonic()
    assert await gh.browser_login(data_dir() / "gh-login", lambda *a: asyncio.sleep(0)) == TOKEN
    assert time.monotonic() - started < 6


async def test_a_storage_error_when_opening_a_tab_is_reported_not_fatal(project, monkeypatch):
    app = make_app(project, [reply("one")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "one")
        await finished(pilot)
        await pilot.click("#new-tab")
        await settle(pilot)
        from zerocode.storage import StorageError

        def broken(session_id):
            raise StorageError("database is locked")

        monkeypatch.setattr(app.store, "session", broken)
        await pilot.click(".tab")
        await settle(pilot)
        assert any("Could not open that chat" in str(n.message) for n in app._notifications)
        monkeypatch.setattr(app.store, "sessions", lambda *a, **k: (_ for _ in ()).throw(StorageError("locked")))
        app.refresh_tabs()  # keeps the tabs as they were


async def test_a_rejected_token_is_not_described_as_connected(project):
    app = make_app(project)
    app.secrets.set("github", TOKEN)
    app.fake.github = lambda request: httpx.Response(401, json={"message": "Bad credentials"})
    async with app.run_test(size=(80, 34)) as pilot:
        await open_github(pilot, app)
        text = body_text(app)
        assert "did not return your profile" in text and "Connected," not in text and TOKEN not in text


async def test_login_popup_layout_small_copy_button_by_the_code_and_a_cancel_button(project, tmp_path, monkeypatch):
    login_gh(tmp_path, monkeypatch)
    app = make_app(project)
    async with app.run_test(size=(44, 34)) as pilot:
        await start_browser_login(pilot, app)
        await pilot.pause()
        screen = app.screen
        copy, code = screen.query_one("#copy", Button), screen.query_one("#login-code", Static)
        assert copy.region.width <= 6 and copy.region.right <= code.region.x  # small, left of the code
        assert abs(copy.region.y - code.region.y) <= 1
        texts = [str(w.render()) for w in screen.query(Static)] + [str(b.label) for b in screen.query(Button)]
        assert "esc cancels" not in " ".join(texts) and "Copy code" not in texts  # no extra text
        assert [str(b.label) for b in screen.query(".login-buttons Button")] == ["Open browser", "Cancel"]
        assert any("esc" in str(w.render()) for w in screen.query(".popup-head *"))  # the top "esc" stays
        screen.query_one("#copy", Button).press()
        await until(pilot, lambda: "copy" in str(screen.query_one("#login-status", Static).render()).lower(), "copy")
        screen.query_one("#cancel", Button).press()  # the Cancel button closes it, like esc
        await until(pilot, lambda: not isinstance(app.screen, LoginPopup), "the popup to close")
        assert not app.secrets.get("github") and not (data_dir() / "gh-login").exists()
