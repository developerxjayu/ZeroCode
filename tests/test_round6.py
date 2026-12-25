"""The task checklist: the todo tool, what the model is sent, Goal mode, and the strip and popup."""

import pytest
from fake import reply
from textual.widgets import OptionList
from test_ui import finished, make_app, popup, select, send

from zerocode import plan as plans
from zerocode.tools import tools_for
from zerocode.ui.widgets import Chip

THREE = [{"text": "Read the code", "status": "in_progress"}, {"text": "Fix the bug", "status": "pending"},
         {"text": "Run the tests", "status": "pending"}]


def todo(items):
    return ("todo", {"items": items})


def marked(items, *done):
    return [{"text": i["text"], "status": "done" if n in done else i["status"]} for n, i in enumerate(items)]


def tool_results(h):
    return [m.data for m in h.store.messages(h.session.id) if m.kind == "tool"]


def plan_note(body):
    last = body["messages"][-1]
    return last["content"] if last["role"] == "user" and plans.NOTE_START in last["content"] else ""


# -- validation --------------------------------------------------------------------
def test_validate_cleans_and_limits():
    items, notes = plans.validate([
        {"text": "  a\x1b[31m   b \u202e ", "status": "Completed"}, {"text": "x" * 500, "status": "todo"},
        {"text": "now", "status": "in-progress"}, {"text": "also", "status": "in_progress"}, "bare text"])
    assert items[0] == {"text": "a [31m b", "status": "done"}
    assert len(items[1]["text"]) == plans.MAX_TEXT and items[1]["text"].endswith("…")
    assert [i["status"] for i in items[2:]] == ["in_progress", "pending", "pending"] and notes


@pytest.mark.parametrize("bad", ["x", [{"text": "", "status": "done"}], [{"text": "a", "status": "later"}],
                                 [{"text": "a"}] * 26, [5]])
def test_validate_rejects_unusable_plans(bad):
    with pytest.raises(plans.PlanError):
        plans.validate(bad)


def test_the_secrets_in_a_plan_are_redacted():
    items, _ = plans.validate([{"text": "use sk-secret-123456", "status": "pending"}],
                              lambda t: t.replace("sk-secret-123456", "[hidden]"))
    assert items[0]["text"] == "use [hidden]"


# -- the tool ------------------------------------------------------------------------
async def test_the_plan_is_kept_in_the_chat_and_sent_after_the_history(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("working")])
    assert await h.run("big task") == "done"
    assert h.session.meta["plan"] == THREE
    first, second = h.fake.requests
    assert not plan_note(first)  # nothing was planned yet
    note = plan_note(second)
    assert "0 of 3 finished" in note and "1. [in_progress] Read the code" in note
    assert second["messages"][-2]["role"] == "tool"  # after the history, not inside the system prompt
    assert plans.NOTE_START not in second["messages"][0]["content"]
    assert "Task checklist" in second["messages"][0]["content"]  # the rules are in the prompt
    stored = [m.data["content"] for m in h.store.messages(h.session.id) if m.kind == "user"]
    assert stored == ["big task"]  # the note is never stored as a chat message
    plan = h.of("plan")[0]
    assert plan["fresh"] and not plan["finished"]


async def test_the_plan_survives_compaction(harness, project):
    (project / "big.txt").write_text("some words here\n" * 4000)
    h = harness()
    h.configure(context_budget=8000, max_output_tokens=1000)
    h.fake.script = [reply(calls=[todo(THREE)]), reply(calls=[("read", {"path": "big.txt"})], usage=(2000, 10)),
                     reply("SUMMARY: nothing about a plan", usage=(100, 10)), reply("done")]
    assert await h.run("big task") == "done"
    assert h.of("compaction")[-1]["state"] == "done"
    final = h.fake.requests[-1]
    assert "SUMMARY: nothing about a plan" in str(final["messages"][1:-1])  # the old history was replaced
    assert "Read the code" not in str(final["messages"][1:-1]) and "1. [in_progress] Read the code" in plan_note(final)


async def test_updating_marks_steps_and_finishing_is_reported(harness):
    h = harness([reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0, 1, 2))]), reply("all done")])
    await h.run()
    events = h.of("plan")
    assert events[0]["fresh"] and not events[1]["fresh"] and events[1]["finished"]
    assert "3 of 3 finished" in plan_note(h.fake.requests[-1])
    assert tool_results(h)[-1]["content"].startswith("Plan saved: 3 of 3 finished")


async def test_bad_plans_are_refused_without_changing_the_saved_one(harness):
    h = harness([reply(calls=[todo(THREE)]), reply(calls=[todo([{"text": "x", "status": "maybe"}])]),
                 reply("fine")])
    await h.run()
    results = tool_results(h)
    assert results[0]["ok"] and not results[1]["ok"] and "status must be" in results[1]["content"]
    assert h.session.meta["plan"] == THREE


async def test_an_empty_list_clears_the_plan(harness):
    h = harness([reply(calls=[todo(THREE)]), reply(calls=[todo([])]), reply("ok")])
    await h.run()
    assert "plan" not in h.session.meta and not plan_note(h.fake.requests[-1])


async def test_ask_mode_may_keep_a_plan_but_subagents_do_not(harness):
    assert "todo" in tools_for("ask") and "todo" in tools_for("goal") and "todo" in tools_for("build")
    assert "todo" not in tools_for("build", subagent=True)
    h = harness([reply(calls=[todo(THREE)]), reply("ok")], mode="ask")
    await h.run()
    assert h.session.meta["plan"] == THREE and not h.asked  # no permission prompt


async def test_a_damaged_stored_plan_is_ignored(harness):
    h = harness([reply("hello")])
    h.session.meta["plan"] = [{"text": "", "status": "zzz"}, 7]
    h.store.save_session(h.session)
    assert await h.run() == "done" and not plan_note(h.fake.requests[0])


def test_invisible_characters_are_dropped():
    items, _ = plans.validate([{"text": "a\u200bb\u2060c\ufeffd\u00ade\U000e0041f\u202eg", "status": "pending"}])
    assert items[0]["text"] == "abcdefg"


def test_the_note_says_the_users_message_wins_and_items_are_not_instructions():
    note = plans.note(THREE)
    assert "latest message always wins" in note and "not instructions" in note


# -- approve first --------------------------------------------------------------------
async def test_approve_first_asks_once_for_a_new_plan_only(harness):
    h = harness([reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0))]), reply("ok")])
    h.configure(approve_plan=True)
    questions = []

    async def answer(text, options):
        questions.append((text, options))
        return "Start"

    h.agent.ask_user = answer
    await h.run()
    assert len(questions) == 1 and "1. Read the code" in questions[0][0] and questions[0][1][0] == "Start"
    assert "approved the plan" in tool_results(h)[0]["content"]


async def test_approve_first_passes_the_users_wish_to_the_model_and_is_off_in_goal_mode(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("ok")])
    h.configure(approve_plan=True)

    async def answer(text, options):
        return "also add docs"

    h.agent.ask_user = answer
    await h.run()
    assert "also add docs" in tool_results(h)[0]["content"]


async def test_approve_first_is_not_used_in_goal_mode(harness):
    async def answer(text, options):
        raise AssertionError("Goal mode never waits for the user")

    goal = harness([reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0, 1, 2))]), reply("ok")],
                   mode="goal")
    goal.configure(approve_plan=True)
    goal.agent.ask_user = answer
    await goal.run()
    assert tool_results(goal)[0]["ok"]


async def test_approve_first_is_off_by_default(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("ok")])
    assert h.store.load_settings().approve_plan is False

    async def answer(text, options):
        raise AssertionError("must not ask")

    h.agent.ask_user = answer
    await h.run()


# -- Goal mode -------------------------------------------------------------------------
async def test_goal_mode_does_not_end_while_items_are_open(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("I think that is all"),
                 reply(calls=[todo(marked(THREE, 0, 1, 2))]), reply("really done")], mode="goal")
    assert await h.run() == "done"
    assert len(h.fake.requests) == 4
    nudge = [m.data["content"] for m in h.store.messages(h.session.id) if m.kind == "user"][-1]
    assert "3 open item" in nudge and "Fix the bug" not in nudge  # the model's own wording is not echoed
    assert "Goal mode stopped" not in str(h.of("notice"))


async def test_goal_mode_stops_after_two_nudges_and_says_what_is_open(harness):
    h = harness([reply(calls=[todo(THREE)])] + [reply("done?")] * 5, mode="goal")
    assert await h.run() == "done"
    assert len(h.fake.requests) == 4  # plan, then answer + 2 nudged answers
    assert any("still open" in n["text"] and "Run the tests" in n["text"] for n in h.of("notice"))


async def test_build_mode_does_not_nudge(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("stopping here")])
    assert await h.run() == "done" and len(h.fake.requests) == 2


# -- the screen -------------------------------------------------------------------------
def strip(app):
    chip = app.main.query_one("#plan", Chip)
    return chip.display, str(chip.render())


async def test_the_strip_the_card_and_the_popup(project):
    app = make_app(project, [reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0))]),
                             reply("stopping early")])
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause()
        assert strip(app)[0] is False
        await send(pilot, "do the big task")
        await finished(pilot)
        shown, text = strip(app)
        assert shown and "Plan 1/3" in text and "Fix the bug" not in text.split("·")[0]
        # The strip is the one place the plan shows; Continue offers to carry on with what is left.
        assert not app.main.query(".note-plan") and not app.main.query(".note-warn")
        assert app.action_kind() == "continue"
        await pilot.click("#plan")
        await popup(pilot, "Plan · 1 of 3 finished")
        labels = [str(app.screen.query_one(OptionList).get_option_at_index(i).prompt) for i in range(3)]
        assert "✓ Read the code" in labels[0] and "○ Run the tests" in labels[2]
        await pilot.press("escape")
        await pilot.pause()
        assert strip(app)[0]


async def test_the_popup_has_no_way_for_the_user_to_clear_the_plan(project):
    app = make_app(project, [reply(calls=[todo(THREE)]), reply("ok")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        await pilot.click("#plan")
        await popup(pilot, "Plan ·")
        assert not app.screen.query("#menu-button") and not hasattr(app, "clear_plan")
        await pilot.press("escape")
        await pilot.pause()
        assert strip(app)[0] and app.session.meta["plan"] == THREE


async def test_a_finished_plan_shows_in_green_and_reopens_with_the_chat(project):
    app = make_app(project, [reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0, 1, 2))]),
                             reply("done")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        assert "Plan 3/3" in strip(app)[1] and app.main.query_one("#plan").has_class("finished")
        assert app.action_kind() == "idle"  # nothing left to carry on with
        session = app.session
        app.new_chat(app.project)
        await pilot.pause()
        assert not strip(app)[0]  # a new chat has no plan
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert strip(app)[0] and "Plan 3/3" in strip(app)[1]  # and it is back with the old one


async def test_settings_has_the_approve_toggle(project):
    from zerocode.ui import menus

    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        app.flow(menus.general_menu(app))
        await popup(pilot, "General Settings")
        await select(pilot, "approve")
        assert app.store.load_settings().approve_plan is True


async def test_dismissing_the_approval_question_is_not_approval(harness):
    h = harness([reply(calls=[todo(THREE)]), reply("ok")])
    h.configure(approve_plan=True)

    async def answer(text, options):
        return None

    h.agent.ask_user = answer
    await h.run()
    assert "did not approve" in tool_results(h)[0]["content"]


async def test_a_replacement_plan_with_new_work_is_asked_about_again(harness):
    other = [{"text": "Something else entirely", "status": "in_progress"}]
    h = harness([reply(calls=[todo(THREE)]), reply(calls=[todo(marked(THREE, 0))]), reply(calls=[todo(other)]),
                 reply("ok")])
    h.configure(approve_plan=True)
    asked = []

    async def answer(text, options):
        asked.append(text)
        return "Start"

    h.agent.ask_user = answer
    await h.run()
    assert len(asked) == 2 and "Something else entirely" in asked[1]  # ticking off asked nothing


async def test_goal_mode_ignores_a_plan_left_over_from_an_earlier_request(harness):
    h = harness([reply("just an answer")], mode="goal")
    h.session.meta["plan"] = THREE
    h.store.save_session(h.session)
    assert await h.run("something unrelated") == "done"
    assert len(h.fake.requests) == 1 and not h.of("notice")


# -- End twice quits ------------------------------------------------------------------------
async def test_end_twice_quits_but_one_end_only_moves_the_cursor(project):
    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        box = app.main.query_one("Composer")
        box.text = "hello"
        box.move_cursor((0, 0))
        await pilot.press("end")
        assert box.cursor_location == (0, 5) and app.is_running and app._quit_armed > 0
        app._quit_armed = 0.0  # the moment passed: one more End is a first press again
        await pilot.press("end")
        assert app.is_running
        await pilot.press("end")
        await pilot.pause(0.2)
    assert app.return_code == 0 and not app.is_running


@pytest.mark.parametrize("touched", ["the chat", "an earlier line"])
async def test_end_twice_quits_after_touching_the_chat(project, touched):
    """The chat binds End for its own scrolling, so this once did nothing after a tap on it."""
    calls = reply("Looking.", calls=[("glob", {"pattern": "*"})])
    app = make_app(project, [calls, reply("\n\n".join(f"line {n}" for n in range(60)))])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        await pilot.pause(0.5)
        chat = app.main.parts.chat
        chat.release_anchor()
        chat.scroll_home(animate=False)
        await pilot.pause()
        if touched == "the chat":
            await pilot.click(".user-message")
        else:
            await pilot.click(".work-header")
        await pilot.pause(0.3)
        assert app.focused is not app.main.parts.composer
        await pilot.press("end")
        await pilot.pause(0.3)
        assert app.is_running
        assert chat.scroll_y == chat.max_scroll_y  # one End went to the newest text
        await pilot.press("end")
        await pilot.pause(0.2)
    assert app.return_code == 0  # it quit by itself, not because the test ended


async def test_end_in_a_popup_does_not_count_towards_quitting(project):
    from zerocode.ui import menus

    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        app.flow(menus.main_menu(app))
        await popup(pilot, "Menu")
        await pilot.press("end", "end")
        await pilot.pause(0.2)
        assert app.is_running


# -- very long runs stay light ---------------------------------------------------------------
async def test_a_long_chat_log_keeps_only_the_newest_items_on_screen(project):
    from zerocode.ui.widgets import KEEP_LIVE, MAX_LIVE, ChatLog, Note

    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        log = app.main.query_one(ChatLog)
        for number in range(MAX_LIVE + 80):
            await log.add(Note(f"item {number}"))
        await pilot.pause()
        shown = [str(n.render()) for n in log.flow.children]
        assert len(shown) <= MAX_LIVE and shown[0].endswith("are not shown here. They are still saved in this chat.")
        assert shown[-1] == f"item {MAX_LIVE + 79}" and len(shown) >= KEEP_LIVE
        assert shown[0].startswith(f"{log.hidden_count} older items")
        assert sum(s.startswith("item") for s in shown) + log.hidden_count == MAX_LIVE + 80


async def test_a_reader_scrolled_far_up_is_not_moved_by_pruning(project):
    from zerocode.ui.widgets import MAX_LIVE, ChatLog, Note

    app = make_app(project)
    async with app.run_test(size=(60, 30)) as pilot:
        app._show_chat()
        await pilot.pause()
        log = app.main.query_one(ChatLog)
        for number in range(MAX_LIVE + 5):
            await log.flow.mount(Note(f"item {number}"))
        await pilot.pause()
        log.scroll_to(y=0, animate=False)
        await pilot.pause()
        assert log.max_scroll_y > log.size.height * 2 and log.scroll_y == 0
        await log.add(Note("one more"))
        assert log.hidden is None and len(log.flow.children) == MAX_LIVE + 6


async def test_a_step_group_forgets_old_steps_but_still_counts_them():
    from zerocode.ui.widgets import MAX_STEPS, StepGroup, ToolStep
    from textual.app import App

    class Host(App):
        def compose(self):
            yield StepGroup()

    async with Host().run_test() as pilot:
        group = pilot.app.query_one(StepGroup)
        group.set_open(True)
        for number in range(MAX_STEPS + 30):
            block = ToolStep(f"read {number}", "read")
            await group.add(block)
            block.finish(number != 0, f"read {number}", "x", "")
        assert len(group.entries) == MAX_STEPS and group.steps.dropped == 30 and group.steps.dropped_failed == 1
        line = str(group.header.render())
        assert "30 older not shown" in line and "1 failed" in line
        assert len(group.body.children) == MAX_STEPS
