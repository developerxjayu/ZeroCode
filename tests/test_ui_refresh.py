"""The "Worked for" block, the answer footer, warnings, copy, touch controls and the light screen."""

import asyncio

from fake import error, reply
from test_ui import finished, make_app, notes, popup, select, send, unfold, until

from zerocode.agent import PermissionRequest
from zerocode.ui import menus, popups
from zerocode.ui.text import clean_diff
from zerocode.ui.widgets import (AnswerText, CodeFence, CopyChip, Note, StepGroup, ToolBlock, TurnFooter,
                                 UserMessage, WorkBlock, duration)


def answers(app):
    """The answer text in view: not what sits inside a "Worked for" block."""
    return [w.source for w in app.main.query_one("#flow").children if isinstance(w, AnswerText)]


def order(app):
    return [type(w).__name__ for w in app.main.query_one("#flow").children]


def footer(app):
    return str(app.main.query_one(".turn-info").render())


def todo(*statuses):
    return ("todo", {"items": [{"text": f"item {n}", "status": s} for n, s in enumerate(statuses)]})


def edit_script():
    return [reply("Let me look first.", calls=[("read", {"path": "app.py"})], reasoning="hm", usage=(1000, 50)),
            reply(calls=[("edit", {"path": "app.py", "old_string": "hello", "new_string": "hey"})],
                  usage=(1500, 60)),
            reply("I changed the greeting.", usage=(2000, 70))]


def allow_edits(app):
    app.update_settings(permissions=dict(app.settings.permissions, edit="allow", shell="allow"))


async def test_finished_work_folds_into_one_block_above_the_answer(project):
    app = make_app(project, edit_script())
    allow_edits(app)
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "change it")
        await finished(pilot)
        assert order(app) == ["UserMessage", "WorkBlock", "AnswerText", "TurnFooter"]
        assert answers(app) == ["I changed the greeting."]
        work = app.main.query_one(WorkBlock)
        assert str(work.header.render()) == "▸ Worked for <1s" and not work.body.children
        assert footer(app) == "test-model · 4.5k in · 180 out"
        await pilot.click(work.header)
        await pilot.pause()
        inner = list(work.body.children)
        assert [type(w) for w in inner] == [StepGroup, AnswerText, StepGroup, Note]
        assert inner[1].source == "Let me look first."
        assert str(inner[-1].render()).startswith("Changed 1 file:") and "app.py" in str(inner[-1].render())
        await unfold(pilot)
        assert len(app.main.query(ToolBlock)) == 2

        # Reopening the chat shows the same thing, tokens included.
        session = app.session
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert order(app) == ["UserMessage", "WorkBlock", "AnswerText", "TurnFooter"]
        assert footer(app) == "test-model · 4.5k in · 180 out"
        app.main.query_one(WorkBlock).set_open(True)
        await pilot.pause()
        assert [type(w) for w in app.main.query_one(WorkBlock).body.children] == [type(w) for w in inner]


async def test_what_the_model_is_sent_is_unchanged_by_the_turn_record(project):
    app = make_app(project, [reply("one"), reply("two")])
    async with app.run_test() as pilot:
        await send(pilot, "first")
        await finished(pilot)
        await send(pilot, "second")
        await finished(pilot)
        sent = app.fake.requests[-1]["messages"]
        assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
        assert "tokens_in" not in str(sent)


async def test_a_plain_answer_has_no_block_and_old_chats_show_no_tokens(project):
    app = make_app(project, [reply("Just an answer.")])
    async with app.run_test() as pilot:
        await send(pilot, "hi")
        await finished(pilot)
        assert order(app) == ["UserMessage", "AnswerText", "TurnFooter"]
        session = app.session
        app.store._execute("DELETE FROM messages WHERE kind='turn'")  # as saved by 1.0.0
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert order(app) == ["UserMessage", "AnswerText", "TurnFooter"] and footer(app) == "test-model"


async def test_retry_warnings_go_once_the_model_replies(project):
    app = make_app(project, [error(429, "slow down"), error(500, "not responding"), reply("Back again.")])
    go = asyncio.Event()

    async def wait(seconds):  # hold each retry, so that a slow machine cannot miss the warning
        await go.wait()

    app.agent.sleep = wait
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await until(pilot, lambda: any("Retry 1/" in n for n in notes(app)), "the warning")
        go.set()
        await finished(pilot)
        assert not app.main.query(".note-warn") and not app.main.query(WorkBlock)
        assert answers(app) == ["Back again."]


async def test_an_error_stays_until_the_next_message(project):
    app = make_app(project, [error(401, "bad key"), reply("fine now")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        assert app.main.query(".note-error")
        await send(pilot, "again")
        await finished(pilot)
        assert not app.main.query(".note-error") and answers(app) == ["fine now"]


async def test_an_answer_cut_off_by_the_limit_stays_whole(project):
    app = make_app(project, [reply("The first half, ", finish="length"), reply("and the second.")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "explain")
        await finished(pilot)
        assert answers(app) == ["The first half, ", "and the second."]
        session = app.session
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert answers(app) == ["The first half, ", "and the second."]


async def test_unfinished_plan_offers_continue_even_after_reopening(project):
    app = make_app(project, [reply(calls=[todo("in_progress", "pending")]), reply("I stopped early.")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "big task")
        await finished(pilot)
        assert app.action_kind() == "continue" and "Continue" in str(app.main.parts.action.render())
        session = app.session
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert app.action_kind() == "continue"


async def test_opening_and_closing_steps_keeps_following(project):
    app = make_app(project, [reply("\n\n".join(f"line {n}" for n in range(40)),
                                   calls=[("read", {"path": "app.py"})]),
                             reply("done\n\n" * 3)])
    async with app.run_test(size=(50, 16)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        chat = app.main.parts.chat
        await pilot.pause(0.6)  # the slide to the top is over
        chat.follow()
        await pilot.pause()
        block = app.main.query_one(WorkBlock)
        block.toggle()
        await pilot.pause()
        assert not chat.following
        block.toggle()
        await pilot.pause(0.2)
        assert chat.following and chat.scroll_y == chat.max_scroll_y


async def test_latest_appears_after_scrolling_up_and_jumps_back(project):
    app = make_app(project, [reply("\n\n".join(f"line {n}" for n in range(60)))])
    async with app.run_test(size=(50, 20)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        await pilot.pause(0.6)
        chat = app.main.parts.chat
        chat.follow()
        await pilot.pause()
        assert not app.main.parts.latest.display
        chat.release_anchor()
        chat.scroll_to(y=0, animate=False)
        await pilot.pause()
        assert app.main.parts.latest.display
        button, box = app.main.parts.latest.region, app.main.parts.box.region
        assert button.bottom == box.y - 1  # one empty line above the text box
        assert abs(button.x + button.width / 2 - app.size.width / 2) <= 1  # centred
        await pilot.click("#latest")
        await pilot.pause()
        assert chat.scroll_y == chat.max_scroll_y and not app.main.parts.latest.display


async def test_latest_stays_hidden_when_only_empty_room_is_below(project):
    app = make_app(project, [reply("hi"), reply("hello again")])
    async with app.run_test(size=(66, 40)) as pilot:
        for text in ("one", "two"):
            await send(pilot, text)
            await finished(pilot)
            await pilot.pause(0.6)
        chat = app.main.parts.chat
        chat.release_anchor()
        chat.scroll_to(y=0, animate=False)
        await pilot.pause()
        assert chat.max_scroll_y > 0 and not app.main.parts.latest.display


async def test_one_empty_line_around_the_input_and_the_sent_message(project):
    app = make_app(project, [reply("hi")])
    async with app.run_test(size=(66, 40)) as pilot:
        parts = app.main.parts

        def gaps():
            box, row, chips = parts.box.region, parts.composer.parent.region, parts.mode.parent.region
            return row.y - box.y - 1, chips.y - row.bottom, box.bottom - 1 - chips.bottom

        assert gaps() == (1, 1, 0)  # nothing hidden takes up lines on the start screen either
        await send(pilot, "one")
        await finished(pilot)
        assert gaps() == (1, 1, 0)
        assert app.main.query_one(UserMessage).outer_size.height == 3


async def test_copy_for_an_answer_and_for_a_code_block(project, monkeypatch):
    text = "Here:\n\n```python\nprint('hi')\n```\n"
    app = make_app(project, [reply(text)])
    copied = []
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "code please")
        await finished(pilot)
        assert app.main.query_one(CodeFence)
        await pilot.click(".fence-copy")
        await pilot.pause()
        await pilot.click(".turn-copy")
        await pilot.pause()
        assert copied == ["print('hi')", text]


async def test_first_run_offers_to_add_a_key(project):
    app = make_app(project, configured=False)
    async with app.run_test(size=(50, 30)) as pilot:
        await pilot.pause()
        assert app.main.parts.setup.display
        await pilot.click("#setup")
        await popup(pilot, "API Providers")
    ready = make_app(project)
    async with ready.run_test() as pilot:
        await pilot.pause()
        assert not ready.main.parts.setup.display


async def test_narrow_screen_has_less_clutter(project):
    app = make_app(project, [reply("hi")])
    async with app.run_test(size=(46, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        parts = app.main.parts
        assert str(parts.menu.render()) == "☰ Menu"
        assert str(parts.usage.render()).startswith("ctx ") and parts.usage.display
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        assert not app.screen.query_one(".popup-help").display  # keyboard hints only
    assert popups.for_touch("esc denies") == "✕ denies"


async def test_permission_shows_the_command_once_with_a_gap_before_deny(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "echo unique-words"})]), reply("ok")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await popup(pilot, "Permission needed")
        body = app.screen.query_one(".popup-body Static").render()
        text = "\n".join(str(part) for part in getattr(body, "renderables", [])) or str(body)
        listing = app.screen.query_one(".popup-list")
        rows = [listing.get_option_at_index(i) for i in range(listing.option_count)]
        assert [r.id for r in rows] == ["once", "session", None, "deny"]
        screen = app.export_screenshot().replace("&#160;", " ")
        assert screen.count("unique-words") <= 2, text  # the command and the dimmed status line
        await select(pilot, "deny")
        await finished(pilot)


def test_clean_diff_drops_headers_but_no_changed_line():
    diff = ("--- a/x.sql\n+++ b/x.sql\n@@ -1,3 +1,3 @@\n keep\n--- old comment\n+++ new counter\n end\n"
            "@@ -9 +9 @@\n-a\n+b")
    assert clean_diff(diff) == " keep\n--- old comment\n+++ new counter\n end\n⋯\n-a\n+b"
    two = "--- a/one\n+++ b/one\n@@ -1 +1 @@\n-1\n+2\n--- /dev/null\n+++ b/two\n@@ -0,0 +1 @@\n+3"
    assert clean_diff(two) == "  one\n-1\n+2\n  two\n+3"
    lying = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n a\n+not counted"
    assert "+not counted" in clean_diff(lying)


def test_duration_wording():
    assert [duration(s) for s in (0.2, 9, 134, 3725)] == ["<1s", "9s", "2m 14s", "1h 2m"]


async def test_streaming_is_drawn_in_batches_and_loses_nothing(project):
    text = "".join(f"word{n} " for n in range(200))
    app = make_app(project, [reply(text, reasoning="thinking " * 50)])
    async with app.run_test() as pilot:
        await send(pilot, "go")
        await finished(pilot)
        assert answers(app) == [text]
        await unfold(pilot)
        assert "thinking" in str(app.main.query_one(".thinking-body").render())


async def test_a_closed_block_holds_no_widgets_however_long_the_work(project):
    script = [reply(calls=[("read", {"path": "app.py", "offset": n})], reasoning="r")
              for n in range(1, 31)] + [reply("done")]
    app = make_app(project, script)
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        assert len(app.main.query_one("#flow").query("*")) < 15


def test_permission_never_hides_lines_that_are_not_a_file_change():
    shaped = "--- secret-token\n+++ x\n@@ -1 +1 @@\n-a\n+b"

    def shown(title, label):
        popup = menus.approval_popup(PermissionRequest(title, [(label, "detail")], shaped))
        return "".join(getattr(part, "code", str(part)) for part in popup.body.renderables)

    assert "secret-token" in shown("web_search --- secret-token", "Search the web")
    assert "secret-token" not in shown("patch x", "Edit files")
