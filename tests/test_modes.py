"""Modes, Goal mode, several API keys, attachments, Continue, reset and the chat layout."""

import asyncio
import base64
import json
import os
import shutil
import stat

import pytest
from fake import error, reply
from textual.widgets import Input, Static
from test_ui import finished, make_app, notes, popup, select, send, title, until

from zerocode import attachments, config, reset
from zerocode.agent import prompts
from zerocode.paths import data_dir
from zerocode.providers.base import ModelInfo, sees_images
from zerocode.secrets import Secrets
from zerocode.ui.widgets import ChatLog, Chip, Composer, UserMessage

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200


def last_user(body):
    return [m for m in body["messages"] if m["role"] == "user"][-1]["content"]


def system(body):
    return body["messages"][0]["content"]


# -- the model is told its mode ------------------------------------------------
async def test_each_message_carries_the_mode_it_was_sent_in(harness):
    h = harness([reply("a"), reply("b"), reply("c")], mode="ask")
    await h.run("first")
    h.session.mode = "build"
    await h.run("second")
    h.session.mode = "goal"
    await h.run("third")
    first, second, third = h.fake.requests
    assert last_user(first).endswith(prompts.MODE_TAGS["ask"]) and "Mode: ASK" in system(first)
    assert last_user(second).endswith(prompts.MODE_TAGS["build"]) and "Mode: BUILD" in system(second)
    assert last_user(third).endswith(prompts.MODE_TAGS["goal"]) and "Mode: GOAL" in system(third)
    # Earlier turns keep their own tag, so the switch is visible.
    assert prompts.MODE_TAGS["ask"] in second["messages"][1]["content"]
    # The tag is not stored as part of what the user typed.
    stored = [m.data["content"] for m in h.store.messages(h.session.id) if m.kind == "user"]
    assert stored == ["first", "second", "third"]


# -- goal mode -------------------------------------------------------------------
async def test_goal_mode_never_asks(harness, project):
    (project / "junk").mkdir()
    h = harness([reply(calls=[("shell", {"command": "rm -rf junk"})]), reply("done")],
                mode="goal", decision="deny")
    assert await h.run() == "done"
    assert not h.asked and not (project / "junk").exists()


async def test_build_mode_still_asks_for_the_same_command(harness, project):
    (project / "junk").mkdir()
    h = harness([reply(calls=[("shell", {"command": "rm -rf junk"})]), reply("done")], decision="deny")
    await h.run()
    assert h.asked and (project / "junk").exists()


async def test_goal_mode_keeps_deny_settings_and_protects_keys(harness, project):
    h = harness([reply(calls=[("shell", {"command": "echo hi > made"})]),
                 reply(calls=[("read", {"path": str(data_dir() / "credentials.json")})]),
                 reply("done")], mode="goal")
    h.configure(permissions=config.load_permissions({"shell": "deny"}))
    await h.run()
    results = [m.data for m in h.store.messages(h.session.id) if m.kind == "tool"]
    assert not (project / "made").exists() and "Deny" in results[0]["content"]
    assert "private data" in results[1]["content"]


async def test_goal_mode_retries_without_limit_and_ignores_the_step_limit(harness):
    script = [error(500, "boom")] * 12 + [error(401, "who are you"), error(400, "odd request")]
    script += [reply(calls=[("read", {"path": "app.py"})]) for _ in range(4)] + [reply("goal reached")]
    h = harness(script, mode="goal")
    h.configure(retry_limit=1, max_steps=2)
    assert await h.run() == "done"
    assert len(h.of("retry")) == 14 and h.of("retry")[-1]["limit"] == 0
    assert max(h.sleeps) <= 300 and h.of("step")[-1]["step"] == 5
    assert not h.asked  # not even the repeated-call question
    repeated = [m.data["content"] for m in h.store.messages(h.session.id) if m.kind == "tool"]
    assert "several times" in repeated[-1]


async def test_build_mode_keeps_its_retry_limit(harness):
    h = harness([error(500, "boom")] * 5)
    h.configure(retry_limit=1)
    assert await h.run() == "error"
    assert len(h.of("retry")) == 1


async def test_leaving_goal_mode_mid_run_brings_approvals_back(harness, project):
    (project / "junk").mkdir()

    def switch_then_delete(body):
        h.session.mode = "build"
        return reply(calls=[("shell", {"command": "rm -rf junk"})])

    h = harness([switch_then_delete, reply("done")], mode="goal", decision="deny")
    await h.run()
    assert h.asked and (project / "junk").exists()


# -- several keys ------------------------------------------------------------
def test_keys_are_stored_privately_and_redacted(tmp_path):
    secrets = Secrets(tmp_path)
    secrets.set("p", "first-key-1111")
    assert secrets.add("p", "second-key-2222") and not secrets.add("p", "second-key-2222")
    assert stat.S_IMODE(os.stat(secrets.path).st_mode) == 0o600
    assert Secrets(tmp_path).keys("p") == ["first-key-1111", "second-key-2222"]
    assert secrets.redact("first-key-1111 and second-key-2222") == "[redacted] and [redacted]"
    secrets.remove("p", "second-key-2222")
    assert json.loads(secrets.path.read_text()) == {"p": "first-key-1111"}


def test_rotation_rests_the_limited_key(tmp_path):
    now = [0.0]
    secrets = Secrets(tmp_path, clock=lambda: now[0])
    secrets.set("p", "key-a-000000")
    secrets.add("p", "key-b-000000")
    assert secrets.rotate("p", "key-a-000000", 60) == "key-b-000000"
    assert secrets.rotate("p", "key-a-000000", 60) == "key-b-000000"  # a late second report
    assert secrets.rotate("p", "key-b-000000", 30) is None
    assert secrets.get("p") == "key-b-000000"  # the one that will be ready first
    now[0] = 100
    assert secrets.cooling("p", "key-a-000000") == 0


async def test_a_limited_key_hands_over_to_the_next_without_waiting(harness):
    h = harness([error(429, "slow down"), reply("hello")])
    h.secrets.add(h.provider.id, "spare-key-987654")
    assert await h.run() == "done"
    used = [x["authorization"] for x in h.fake.headers if "authorization" in x]
    assert used[-2:] == ["Bearer test-key-123456", "Bearer spare-key-987654"]
    assert not h.sleeps and not h.of("retry")
    notice = h.of("notice")[-1]["text"]
    assert "••••7654" in notice and "spare-key" not in notice


async def test_when_every_key_is_limited_the_usual_retries_apply(harness):
    h = harness([error(429, "slow down")] * 6)
    h.secrets.add(h.provider.id, "spare-key-987654")
    h.configure(retry_limit=1)
    assert await h.run() == "error"
    assert len(h.of("retry")) == 1 and "rate limited" in h.of("error")[0]["text"].lower()


# -- attachments ---------------------------------------------------------------
def test_saved_attachments_stay_inside_the_project(tmp_path, project):
    source = tmp_path / "shot"
    source.write_bytes(PNG)
    first = attachments.save(project, source)
    assert first["kind"] == "image" and first["path"].endswith(".png")
    assert (project / first["path"]).read_bytes() == PNG
    again = attachments.save(project, source, "a.png")
    third = attachments.save(project, source, "a.png")
    assert again["name"] == "a.png" and third["name"] == "a-2.png"

    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    evil = tmp_path / "evil"
    evil.mkdir()
    (evil / "attachments").symlink_to(elsewhere)
    try:
        attachments.save(evil, source)
        raise AssertionError("followed a link out of the project")
    except attachments.AttachError:
        assert not list(elsewhere.iterdir())
    secret = data_dir() / "credentials.json"
    secret.write_text("{}")
    try:
        attachments.save(project, secret)
        raise AssertionError("attached private data")
    except attachments.AttachError:
        pass


def test_a_swapped_attachment_is_not_sent(tmp_path, project):
    source = tmp_path / "shot"
    source.write_bytes(PNG)
    item = attachments.save(project, source)
    history = [{"role": "user", "content": "look", "attachments": [item]}]
    sent = attachments.render(history, project, {}, True, False)
    url = sent[0]["content"][1]["image_url"]["url"]
    assert base64.b64decode(url.split(",")[1]) == PNG
    outside = tmp_path / "private.png"
    outside.write_bytes(PNG + b"secret")
    (project / item["path"]).unlink()
    (project / item["path"]).symlink_to(outside)
    sent = attachments.render(history, project, {}, True, False)
    assert isinstance(sent[0]["content"], str) and "not included" in sent[0]["content"]


async def test_picker_waits_for_the_file_android_writes_later(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "termux-storage-get"
    sh = shutil.which("sh")  # Termux has no /bin/sh
    # Like the real one: returns at once, the file appears afterwards.
    script.write_text(f'#!{sh}\n( sleep 0.2; printf "\\211PNG\\r\\n\\032\\nxx" > "$1" ) >/dev/null 2>&1 &\n')
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    assert attachments.picker_available()
    picked = await attachments.pick(settle=0.2, poll=0.05)
    assert picked.read_bytes().startswith(b"\x89PNG")
    picked.unlink()

    script.write_text(f"#!{sh}\nexit 0\n")  # picker closed without choosing
    try:
        await attachments.pick(timeout=0.3, settle=0.2, poll=0.05)
        raise AssertionError("expected no file")
    except attachments.AttachError as problem:
        assert "No file" in str(problem)
    assert not list((data_dir() / "tmp").iterdir())


async def test_images_are_sent_only_to_models_that_see(harness, project):
    (project / "attachments").mkdir()
    (project / "attachments" / "a.png").write_bytes(PNG)
    item = {"path": "attachments/a.png", "name": "a.png", "kind": "image", "mime": "image/png", "size": 208}
    h = harness([reply("seen"), reply("blind")])
    provider = h.registry.get(h.provider.id)
    provider.models[0].inputs = ["image", "text"]
    h.registry.save(provider)
    await h.agent.run(h.session, "what is this", [item])
    content = last_user(h.fake.requests[0])
    assert content[0]["text"].startswith("what is this") and content[1]["type"] == "image_url"
    provider.models[0].inputs = ["text"]
    h.registry.save(provider)
    await h.agent.run(h.session, "and now?")
    first = h.fake.requests[1]["messages"][1]["content"]
    assert isinstance(first, str) and "cannot see images" in first


@pytest.mark.parametrize("mode", ["build", "goal"])
async def test_a_refused_image_does_not_break_the_chat(harness, project, mode):
    (project / "attachments").mkdir()
    (project / "attachments" / "a.png").write_bytes(PNG)
    item = {"path": "attachments/a.png", "name": "a.png", "kind": "image", "mime": "image/png", "size": 208}
    h = harness([error(400, "image input not supported"), reply("ok")], mode=mode)
    provider = h.registry.get(h.provider.id)
    provider.models[0].inputs = ["image"]
    h.registry.save(provider)
    assert await h.agent.run(h.session, "look", [item]) == "done"
    assert isinstance(last_user(h.fake.requests[0]), list)
    assert isinstance(last_user(h.fake.requests[1]), str)
    assert "left out" in h.of("notice")[-1]["text"]


def test_image_support_is_known_or_guessed_from_the_name():
    assert sees_images(ModelInfo("x", inputs=["image", "text"]))
    assert not sees_images(ModelInfo("gemini-3-pro", inputs=["text"]))
    assert sees_images(ModelInfo("google/gemini-3-flash"))
    assert sees_images(ModelInfo("qwen/qwen3-vl-30b"))
    assert not sees_images(ModelInfo("meta/llama-3.3-70b-instruct"))


async def test_the_catalogue_says_which_models_take_images(harness):
    h = harness()
    h.fake.catalog = {"groq": {"models": {"scout": {"modalities": {"input": ["text", "image", "pdf"]}}}}}
    provider = h.registry.get("groq")
    provider.models = [ModelInfo("scout")]
    h.registry.save(provider)
    await h.registry.fetch_model_config("groq", "scout")
    assert h.registry.get("groq").model("scout").inputs == ["file", "image", "text"]


# -- hard reset ------------------------------------------------------------------
async def test_hard_reset_erases_zerocode_but_not_projects(harness, project):
    h = harness([reply("hi")])
    await h.run()
    h.store.add_project("p", "", str(project))
    data = data_dir()
    (data / "AGENTS.md").write_text("rules")
    (data / "logs").mkdir(exist_ok=True)
    (data / "logs" / "zerocode.log").write_text("x")
    (data / "zerocode.db.corrupt-1").write_text("old")
    (data / "not-ours.txt").write_text("keep")
    reset.hard_reset(h.registry)
    assert not h.store.sessions() and not h.store.projects() and not h.secrets.keys(h.provider.id)
    assert all(not p.configured for p in h.registry.providers())
    left = sorted(p.name for p in data.rglob("*") if p.is_file() and not p.name.startswith("zerocode.db"))
    assert left == ["not-ours.txt"] and not (data / "zerocode.db.corrupt-1").exists()
    assert (project / "app.py").exists()
    assert h.store.load_settings().default_model is None


# -- the screen ------------------------------------------------------------------
def button(app, name):
    return app.main.query_one(f"#{name}", Chip)


async def test_continue_appears_only_after_a_stop(project):
    async def slow(body):
        await asyncio.sleep(30)

    app = make_app(project, [error(500, "down"), error(500, "down"), reply("back again")])
    settings = app.store.load_settings()
    settings.ai.retry_limit, settings.ai.retry_backoff = 1, 0.1
    app.store.save_settings(settings)
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause()
        assert not button(app, "continue").display
        await send(pilot, "do the thing")
        await finished(pilot)
        assert app._outcome == "✗ Failed" and button(app, "continue").display
        await pilot.click("#continue")
        await finished(pilot)
        assert not button(app, "continue").display
        shown = [str(m.render()) for m in app.main.query(UserMessage)]
        assert shown == ["do the thing", "▶ Continue"]
        assert last_user(app.fake.requests[-1]).startswith(prompts.CONTINUE)


async def test_continue_after_stopping_by_hand_and_after_reopening(project):
    app = make_app(project, [reply(calls=[("shell", {"command": "sleep 20"})]), reply("resumed")])
    settings = app.store.load_settings()
    settings.permissions["shell"] = "allow"
    app.store.save_settings(settings)
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "wait")
        await until(pilot, lambda: app.running and "sleep" in app._activity, "the command")
        await pilot.press("escape", "escape")
        await finished(pilot)
        assert button(app, "continue").display
        session = app.session
        await pilot.press("ctrl+n")
        await pilot.pause()
        assert not button(app, "continue").display
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert button(app, "continue").display
        await pilot.press("ctrl+r")
        await finished(pilot)
        assert not button(app, "continue").display


async def test_goal_is_chosen_from_the_menu_with_a_warning_and_is_not_restored(project):
    app = make_app(project, [reply("ok")])
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("tab", "tab")
        assert app.mode == "build"  # tab never reaches Goal
        await pilot.click("#chip-mode")
        await popup(pilot, "Agent")
        await select(pilot, "goal")
        await popup(pilot, "Turn on Goal mode?")
        assert app.mode == "build"
        await select(pilot, "yes")
        await until(pilot, lambda: app.mode == "goal", "goal mode")
        assert "Goal" in str(button(app, "chip-mode").render())
        assert app.main.query_one("#composer-box").has_class("goal")
        await send(pilot, "go")
        await finished(pilot)
        session = app.session
        app.new_chat()
        assert app.mode == "build"
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        assert app.mode == "build" and any("Goal mode" in n for n in notes(app))


async def test_a_new_chat_starts_at_the_top_and_new_requests_slide_up(project):
    long = "\n\n".join(f"line {n}" for n in range(60))
    app = make_app(project, [reply("short answer"), reply("second answer"), reply(long)])
    async with app.run_test(size=(60, 30)) as pilot:
        log = app.main.query_one(ChatLog)

        def first_row(widget):
            return widget.region.y - log.region.y

        await send(pilot, "one")
        await finished(pilot)
        await asyncio.sleep(0.5)
        one = app.main.query(UserMessage)[0]
        assert log.scroll_y == 0 and first_row(one) <= 1
        await send(pilot, "two")
        await finished(pilot)
        two = app.main.query(UserMessage)[1]
        await until(pilot, lambda: first_row(two) <= 1, "the new message at the top")
        await send(pilot, "three")
        await finished(pilot)
        await until(pilot, lambda: log.scroll_y >= log.max_scroll_y > 0, "following the long reply")
        assert str(app.main.query(".assistant")[-1].source).endswith("line 59")


async def test_reopened_short_chat_is_at_the_top(project):
    app = make_app(project, [reply("short")])
    async with app.run_test(size=(60, 30)) as pilot:
        await send(pilot, "hello")
        await finished(pilot)
        session = app.session
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause(0.2)
        log = app.main.query_one(ChatLog)
        assert app.main.query_one(UserMessage).region.y - log.region.y <= 1


async def test_plus_shows_for_image_models_and_attaches_a_file(project, tmp_path):
    source = tmp_path / "photo"
    source.write_bytes(PNG)
    app = make_app(project, [reply("nice photo")])
    async with app.run_test(size=(60, 30)) as pilot:
        await pilot.pause()
        assert not button(app, "attach").display
        provider = app.registry.providers()[-1]
        provider.models[0].inputs = ["image", "text"]
        app.registry.save(provider)
        app.refresh_composer()
        await pilot.pause()
        assert button(app, "attach").display
        await pilot.click("#attach")
        await popup(pilot, "Attach")
        await select(pilot, "path")
        await popup(pilot, "Attach a file")
        app.screen.query_one(Input).value = str(source)
        await pilot.press("enter")
        await until(pilot, lambda: app.pending, "the attachment")
        assert "photo" in str(app.main.query_one("#attached", Chip).render())
        assert (project / "attachments" / "photo").read_bytes() == PNG
        app.main.query_one(Composer).focus()
        await pilot.press("enter")  # a file alone can be sent
        await finished(pilot)
        content = last_user(app.fake.requests[-1])
        assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        assert not app.pending and not button(app, "attached").display
        assert "photo" in str(app.main.query_one(UserMessage).render())


async def test_keys_menu_adds_a_second_key(project):
    app = make_app(project)
    async with app.run_test(size=(80, 30)) as pilot:
        from zerocode.ui import menus

        provider = app.registry.providers()[-1]
        app.flow(menus.keys_menu(app, provider.id))
        await popup(pilot, "keys")
        await select(pilot, "add")
        await popup(pilot, "Add API key")
        app.screen.query_one(Input).value = "another-key-222222"
        await pilot.press("enter")
        await popup(pilot, "keys")
        assert app.secrets.keys(provider.id) == ["test-key-123456", "another-key-222222"]
        from io import StringIO

        from rich.console import Console

        out = StringIO()
        for option in app.screen.query_one("OptionList").options:
            Console(file=out, width=100, color_system=None).print(option.prompt)
        assert "another-key" not in out.getvalue() and "••••2222" in out.getvalue()


async def test_hard_reset_from_settings_asks_first(project):
    app = make_app(project, [reply("ok")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "hello")
        await finished(pilot)
        from zerocode.ui import menus

        app.flow(menus.settings_menu(app))
        await popup(pilot, "Settings")
        await select(pilot, "reset")
        await popup(pilot, "Hard reset ZeroCode?")
        await select(pilot, "no")
        assert app.store.sessions()
        await popup(pilot, "Settings")
        await select(pilot, "reset")
        await popup(pilot, "Hard reset ZeroCode?")
        await select(pilot, "yes")
        await until(pilot, lambda: app.screen is app.screen_stack[0] and not app.session, "the home page")
        assert not app.store.sessions() and not app.selected_model()
        assert app.main.has_class("home")


# -- review findings -----------------------------------------------------------
async def test_leaving_goal_mid_retry_restores_the_retry_limit(harness):
    def switch(body):
        h.session.mode = "build"
        return error(500, "boom")

    h = harness([error(500, "boom"), switch] + [error(500, "boom")] * 40, mode="goal")
    h.configure(retry_limit=2)
    assert await h.run() == "error"
    assert len(h.of("retry")) <= 3


async def test_deleting_the_provider_mid_run_keeps_one_session_object(project):
    (project / "junk").mkdir()
    app = None

    def step(body):
        app.provider_removed(app.session.provider_id)
        app.set_mode("build")
        return reply(calls=[("shell", {"command": "rm -rf junk"})])

    app = make_app(project, [step, reply("done")])
    pid = app.registry.providers()[-1].id
    app.set_mode("goal")
    app.set_model(pid, "test-model")
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await until(pilot, lambda: app.screen is not app.screen_stack[0], "an approval question")
        assert (project / "junk").exists()
        await pilot.press("escape")
        await finished(pilot)
        assert (project / "junk").exists()


async def test_hard_reset_in_a_shared_folder_leaves_other_files(harness, project, monkeypatch):
    monkeypatch.setenv("ZEROCODE_HOME", str(project))
    (project / "tmp").mkdir()
    (project / "tmp" / "fixture.dat").write_text("mine")
    (project / "AGENTS.md").write_text("mine")
    h = harness()
    reset.hard_reset(h.registry)
    assert (project / "tmp" / "fixture.dat").exists() and (project / "AGENTS.md").exists()
