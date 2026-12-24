import asyncio

from fake import error, reply

from zerocode.agent import context
from zerocode.storage import Store


async def test_simple_question(harness):
    h = harness([reply("Hello there.")])
    assert await h.run("hi") == "done"
    assert "".join(e["text"] for e in h.of("text_delta")) == "Hello there."
    assert [m.kind for m in h.store.messages(h.session.id)] == ["user", "assistant", "turn"]
    assert h.session.title == "hi" and h.session.meta["tokens_in"] == 100


async def test_multi_step_read_edit_and_shell(harness, project):
    h = harness([
        reply(calls=[("read", {"path": "app.py"}), ("grep", {"pattern": "greet"})]),
        reply(calls=[("edit", {"path": "app.py", "old_string": "'hello'", "new_string": "'hi'"}),
                     ("write", {"path": "pkg/new.py", "content": "X = 1\n"})]),
        reply(calls=[("shell", {"command": "python3 -c 'import app; print(app.greet())'"})]),
        reply("Done."),
    ])
    assert await h.run() == "done"
    assert (project / "app.py").read_text() == "def greet():\n    return 'hi'\n"
    assert (project / "pkg/new.py").read_text() == "X = 1\n"
    results = h.of("tool_end")
    assert all(r["ok"] for r in results), results
    assert results[-1]["output"].strip() == "hi"
    # Real results go back to the model.
    last = h.fake.requests[-1]["messages"]
    assert last[-1]["role"] == "tool" and last[-1]["content"].strip() == "hi"
    changes = {c["path"]: c["action"] for c in h.of("done")[0]["changes"]}
    assert changes == {"app.py": "modified", "pkg/new.py": "created"}
    assert [r.reasons[0][0] for r in h.asked] == ["Run shell commands"]


async def test_ask_mode_is_read_only(harness, project):
    h = harness([reply(calls=[("write", {"path": "x.txt", "content": "no"}),
                              ("shell", {"command": "touch y"})]),
                 reply("I cannot.")], mode="ask")
    await h.run()
    assert not (project / "x.txt").exists() and not (project / "y").exists()
    offered = {t["function"]["name"] for t in h.fake.requests[0]["tools"]}
    assert offered == {"read", "glob", "grep", "list", "delegate", "web_search", "web_fetch", "question",
                       "github_get", "todo"}
    assert all(not r["ok"] and "Ask mode" in r["output"] for r in h.of("tool_end"))


async def test_failed_tool_then_recovery(harness, project):
    h = harness([reply(calls=[("read", {"path": "missing.py"})]),
                 reply(calls=[("read", "{not json")]),
                 reply(calls=[("read", {"path": "app.py"})]),
                 reply("Recovered.")])
    assert await h.run() == "done"
    assert [r["ok"] for r in h.of("tool_end")] == [False, False, True]


async def test_denied_permission_is_enforced(harness, project):
    h = harness([reply(calls=[("shell", {"command": "rm -rf app.py"})]), reply("ok")], decision="deny")
    await h.run()
    assert (project / "app.py").exists()
    assert "Permission denied" in h.of("tool_end")[0]["output"]
    labels = {label for label, _ in h.asked[0].reasons}
    assert "Potentially destructive commands" in labels and not h.asked[0].can_remember


async def test_policy_deny_never_asks(harness, project):
    h = harness([reply(calls=[("write", {"path": "z", "content": "1"})]), reply("ok")])
    settings = h.store.load_settings()
    settings.permissions["write"] = "deny"
    h.store.save_settings(settings)
    await h.run()
    assert not h.asked and not (project / "z").exists()


async def test_session_grant_is_remembered(harness):
    h = harness([reply(calls=[("shell", {"command": "true"})]),
                 reply(calls=[("shell", {"command": "echo 1"})]), reply("ok")], decision="session")
    await h.run()
    assert len(h.asked) == 1


async def test_retries_transient_errors_with_backoff(harness):
    h = harness([error(500, "boom"), error(429, "slow down", {"retry-after": "7"}), reply("ok")])
    assert await h.run() == "done"
    assert h.sleeps == [2.0, 7.0]
    assert [r["attempt"] for r in h.of("retry")] == [1, 2]


async def test_retry_limit_and_no_retry_on_auth(harness):
    h = harness([error(503, "down")] * 5)
    h.configure(retry_limit=2)
    assert await h.run() == "error"
    assert len(h.fake.requests) == 3
    h.fake.script, h.fake.requests = [error(401, "nope test-key-123456")], []
    assert await h.run() == "error"
    assert len(h.fake.requests) == 1
    assert "test-key-123456" not in h.of("error")[-1]["text"]


async def test_maximum_steps(harness):
    looping = [reply(calls=[("read", {"path": "app.py", "offset": i})]) for i in range(1, 10)]
    h = harness(looping)
    h.configure(max_steps=3)
    assert await h.run() == "max_steps"
    assert len(h.fake.requests) == 3
    assert h.fake.requests[-1]["tool_choice"] == "none"  # the last call only summarises
    assert h.of("step")[-1] == {"step": 3, "limit": 3}


async def test_unlimited_steps(harness):
    script = [reply(calls=[("read", {"path": "app.py", "offset": i})]) for i in range(1, 61)]
    h = harness(script + [reply("finished")])
    h.configure(max_steps=0)
    assert await h.run() == "done"
    assert h.of("step")[-1] == {"step": 61, "limit": 0}


async def test_repeated_identical_calls_need_approval(harness):
    same = reply(calls=[("read", {"path": "app.py"})])
    h = harness([same, same, same, reply("stop")], decision="deny")
    h.configure(max_steps=0)
    await h.run()
    assert h.asked[0].reasons[0][0] == "Possible loop"
    assert [r["ok"] for r in h.of("tool_end")] == [True, True, False]


async def test_cancel_stops_shell_and_keeps_history_valid(harness, project):
    h = harness([reply(calls=[("shell", {"command": "sleep 30; touch late"}),
                              ("read", {"path": "app.py"})])])
    task = asyncio.create_task(h.run())
    while not h.of("tool_start"):
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert h.of("done")[-1]["status"] == "cancelled"
    tools = [m for m in h.store.messages(h.session.id) if m.kind == "tool"]
    assert len(tools) == 2 and not (project / "late").exists()
    h.fake.script = [reply("resumed")]
    assert await h.run("continue") == "done"


async def test_context_compaction(harness, project):
    (project / "big.txt").write_text("some words here\n" * 4000)
    h = harness()
    h.configure(context_budget=8000, max_output_tokens=1000)
    h.fake.script = [reply(calls=[("read", {"path": "big.txt"})], usage=(2000, 10)),
                     reply("SUMMARY: user wants things", usage=(100, 10)),
                     reply("done")]
    assert await h.run("please remember this goal") == "done"
    assert h.of("compaction")[-1]["state"] == "done"
    final = h.fake.requests[-1]["messages"]
    assert "compacted" in final[1]["content"] and "please remember this goal" in final[1]["content"]
    # The oversized result was cut down to fit the budget.
    assert sum(context.estimate_tokens(m) for m in final) < 8000
    # Every tool result still follows its call.
    for i, message in enumerate(final):
        if message["role"] == "tool":
            assert final[i - 1]["role"] in ("assistant", "tool")


async def test_overflow_error_forces_compaction(harness):
    h = harness([reply("first"), ])
    await h.run("one")
    h.fake.script = [error(400, "maximum context length exceeded"), reply("SUMMARY"), reply("second")]
    assert await h.run("two") == "done"


async def test_session_restores_after_restart(harness, home):
    h = harness([reply("remember 42")])
    await h.run("number?")
    h.store.close()
    store = Store(home / ".zerocode")
    session = store.sessions()[0]
    summary, chat = context.active_messages(store.messages(session.id))
    assert [m["content"] for m in context.build_history(summary, chat)] == ["number?", "remember 42"]


async def test_auto_continue_on_length(harness):
    h = harness([reply("part one ", finish="length"), reply("part two")])
    assert await h.run() == "done"
    assert h.fake.requests[1]["messages"][-1]["content"].startswith("Your reply was cut off")


async def test_subagents_run_read_only_and_respect_limit(harness, project):
    def answer(body):
        system = body["messages"][0]["content"]
        assert "subagent" in system
        names = {t["function"]["name"] for t in body["tools"]}
        assert names == {"read", "glob", "grep", "list"}
        return reply("found it")

    h = harness([reply(calls=[("delegate", {"agent": "explore", "task": "a"}),
                              ("delegate", {"agent": "plan", "task": "b"}),
                              ("delegate", {"agent": "explore", "task": "c"})]),
                 answer, answer, reply("done")])
    h.configure(max_subagents=2)
    assert await h.run() == "done"
    results = h.of("tool_end")
    assert sorted(r["ok"] for r in results) == [False, True, True]


async def test_streaming_off_and_thought_signature_round_trip(harness):
    extra = {"google": {"thought_signature": "sig123"}}
    h = harness([reply(calls=[("read", {"path": "app.py"})], extra=extra), reply("ok")])
    h.configure(streaming=False)
    provider = h.registry.get(h.provider.id)
    provider.kind = "gemini"  # keep the fake URL, use the Gemini adapter
    h.registry.save(provider)
    assert await h.run() == "done"
    assistant = h.fake.requests[1]["messages"][2]
    assert assistant["tool_calls"][0]["extra_content"] == extra
    assert h.fake.requests[0]["stream"] is False


async def test_agents_md_is_loaded(harness, project):
    (project / "AGENTS.md").write_text("Always use tabs.")
    h = harness([reply("ok")])
    await h.run()
    assert "Always use tabs." in h.fake.requests[0]["messages"][0]["content"]


async def test_rejected_parameter_is_reported_and_dropped(harness):
    h = harness([error(400, "Unknown field: stream_options"), reply("ok")])
    assert await h.run() == "done"
    assert "stream_options" not in h.fake.requests[1]
    assert "stream_options" in h.of("notice")[0]["text"]


async def test_no_model_is_reported(harness):
    h = harness()
    h.registry.delete(h.provider.id)
    assert await h.run() == "error"
    assert "No model is set up" in h.of("error")[0]["text"]
