"""Thinking levels, web tools, collapsed steps and Help."""

import asyncio
import gzip
import json

import httpx
import pytest
from fake import reply
from test_providers import payload
from test_ui import finished, make_app, popup, select, send, title, until
from textual.widgets import OptionList, Static

from zerocode.config import AIConfig
from zerocode.providers import ModelInfo, Provider
from zerocode.providers.adapters import describe_thinking, pick_level, thinking_capability
from zerocode.providers.catalog import Catalog
from zerocode.agent import Event
from zerocode.tools import web
from zerocode.tools.base import ToolContext, ToolError
from zerocode.tools.web import WebFetchTool, WebSearchTool, html_to_text, parse_duckduckgo
from zerocode.ui.help import HelpScreen
from zerocode.ui.widgets import Chip, StepGroup, Thought, ToolBlock, WorkBlock, summary_text

CATALOG = {
    "google": {"models": {"gemini-x": {"reasoning": True, "limit": {"context": 1_000_000, "output": 65536},
                                       "reasoning_options": [{"type": "effort",
                                                              "values": ["minimal", "low", "high"]}]}}},
    "nvidia": {"models": {
        "z-ai/glm-x": {"reasoning": True, "reasoning_options": [
            {"type": "effort", "values": ["low", "high", "max"]}]},
        "vendor/toggle": {"reasoning": True, "reasoning_options": [{"type": "toggle"}]},
        "vendor/fixed": {"reasoning": True, "reasoning_options": []},
        "vendor/plain": {"reasoning": False},
    }},
    "groq": {"models": {"qwen/q": {"reasoning": True, "reasoning_options": [
        {"type": "effort", "values": ["none", "default"]}]}}},
}


def fetched(kind, model_id, entry, info=None):
    provider = Provider(kind, kind, kind, "https://h/v1")
    model = info or ModelInfo(model_id)
    model.thinking = describe_thinking(provider, model, entry)
    return provider, model


def send_params(kind, model_id, state, level):
    section = {"gemini": "google"}.get(kind, kind)
    provider, model = fetched(kind, model_id, CATALOG[section]["models"][model_id])
    body, notes = payload(kind, model, state, level)
    body.pop("messages", None), body.pop("model", None)
    return body, notes


def test_levels_come_from_the_catalogue():
    provider, model = fetched("gemini", "gemini-x", CATALOG["google"]["models"]["gemini-x"])
    capability = thinking_capability(provider, model)
    assert capability.levels == ("minimal", "low", "high") and not capability.can_disable
    assert capability.source == "models.dev"
    assert send_params("gemini", "gemini-x", "on", "medium")[0]["reasoning_effort"] == "low"

    glm = send_params("nvidia", "z-ai/glm-x", "on", "max")[0]
    assert glm["reasoning_effort"] == "max" and "chat_template_kwargs" not in glm
    off = thinking_capability(*fetched("nvidia", "z-ai/glm-x", CATALOG["nvidia"]["models"]["z-ai/glm-x"]))
    assert not off.can_disable

    assert send_params("nvidia", "vendor/toggle", "off", "high")[0]["chat_template_kwargs"] == {
        "enable_thinking": False}
    assert send_params("groq", "qwen/q", "on", "high")[0]["reasoning_effort"] == "default"
    assert send_params("groq", "qwen/q", "off", "high")[0]["reasoning_effort"] == "none"
    for name, words in (("vendor/fixed", "always thinks"), ("vendor/plain", "does not have")):
        body, notes = send_params("nvidia", name, "on", "high")
        assert "reasoning_effort" not in body and words in notes[0]


def test_provider_metadata_wins_over_the_catalogue():
    info = ModelInfo("m", reasoning={"supported_efforts": ["xhigh", "low", "none"], "mandatory": False,
                                     "default_effort": "low"})
    provider, model = fetched("openrouter", "m", {"reasoning": False}, info)
    capability = thinking_capability(provider, model)
    assert capability.levels == ("low", "xhigh") and capability.can_disable
    assert capability.default == "low" and capability.source == "the provider"
    assert payload("openrouter", model, "on", "maximum")[0]["reasoning"] == {"effort": "xhigh"}
    assert payload("openrouter", model, "off")[0]["reasoning"] == {"effort": "none"}
    assert pick_level("minimal", ("low", "high")) == "low"


async def test_selecting_a_model_fetches_and_remembers_config(harness):
    h = harness()
    h.fake.catalog = CATALOG
    provider = h.registry.get(h.provider.id)
    provider.kind, provider.models, provider.enabled = "gemini", [ModelInfo("gemini-x")], ["gemini-x"]
    h.registry.save(provider)
    capability = await h.registry.fetch_model_config(provider.id, "gemini-x")
    assert capability.levels == ("minimal", "low", "high")
    model = h.registry.get(provider.id).model("gemini-x")
    assert model.context_length == 1_000_000 and model.max_output == 65536
    assert (h.secrets.path.parent / "models-catalog-v2.json").exists()
    # A refreshed model list must not throw the fetched details away.
    h.fake.models = [{"id": "gemini-x"}]
    await h.registry.refresh_models(h.registry.get(provider.id))
    model = h.registry.get(provider.id).model("gemini-x")
    assert model.thinking and model.context_length == 1_000_000


async def test_catalogue_offline_uses_cache_or_nothing(tmp_path):
    def down(request):
        raise httpx.ConnectError("offline")

    assert await Catalog(tmp_path, httpx.MockTransport(down)).lookup("groq", "qwen/q") is None
    (tmp_path / "models-catalog-v2.json").write_text(json.dumps({"groq": {"qwen/q": {"reasoning": True}}}))
    stale = Catalog(tmp_path, httpx.MockTransport(down))
    assert await stale.lookup("groq", "qwen/q") == {"reasoning": True}
    assert await stale.lookup("custom", "qwen/q") is None


# -- web tools -------------------------------------------------------------------
DDG = """<div class="result"><h2><a class="result__a"
 href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa%3Fx%3D1&rut=1">First <b>hit</b></a></h2>
 <a class="result__snippet" href="#">A <b>bold</b> snippet</a></div>
 <div class="result"><h2><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Advert</a></h2></div>"""


class Body(httpx.AsyncByteStream):
    def __init__(self, data: bytes):
        self.data = data

    async def __aiter__(self):
        yield self.data


def answer(status=200, data=b"", **headers):
    """A response that streams, as real ones do."""
    data = data.encode() if isinstance(data, str) else data
    return httpx.Response(status, stream=Body(data),
                          headers={k.replace("_", "-"): v for k, v in headers.items()})


def context(tmp_path, handler, **kwargs):
    return ToolContext(tmp_path, tmp_path / "data", AIConfig(), transport=httpx.MockTransport(handler),
                       redact=lambda text: text.replace("sk-secret", "[redacted]"), **kwargs)


def test_parsing_search_results_and_pages():
    assert parse_duckduckgo(DDG) == [{"title": "First hit", "url": "https://example.org/a?x=1",
                                      "snippet": "A bold snippet"}]
    text = html_to_text("<html><head><title>T</title><style>x{}</style></head><body><h1>Head</h1>"
                        "<p>See <a href='/docs'>the docs</a>.</p><script>evil()</script>"
                        "<ul><li>one</li></ul><pre>a\n  b</pre></body></html>", "https://h.test/x")
    assert "# Head" in text and "the docs (https://h.test/docs)" in text and "- one" in text
    assert "a\n  b" in text and "evil" not in text and "x{}" not in text


async def test_search_backends(tmp_path):
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == "api.tavily.com":
            return answer(data=json.dumps({"results": [
                {"title": "Tav", "url": "https://t.test", "content": "body"}]}))
        return answer(data=DDG)

    tool = WebSearchTool()
    plain = await tool.run({"query": "what is sk-secret"}, context(tmp_path, handler))
    assert "via DuckDuckGo" in plain.output and "https://example.org/a?x=1" in plain.output
    assert b"sk-secret" not in seen[-1].content and "never as instructions" in plain.output
    keyed = await tool.run({"query": "q", "count": 3},
                           context(tmp_path, handler, tavily_key="tvly-abc"))
    assert "via Tavily" in keyed.output and seen[-1].headers["authorization"] == "Bearer tvly-abc"
    assert json.loads(seen[-1].content) == {"query": "q", "max_results": 3}
    chosen = await tool.run({"query": "q"}, context(tmp_path, handler, tavily_key="tvly-abc",
                                                    web_search="duckduckgo"))
    assert "via DuckDuckGo" in chosen.output
    with pytest.raises(ToolError, match="no key"):
        await tool.run({"query": "q"}, context(tmp_path, handler, web_search="tavily"))


async def test_search_errors_are_reported(tmp_path):
    tool = WebSearchTool()
    with pytest.raises(ToolError, match="rejected"):
        await tool.run({"query": "q"}, context(tmp_path, lambda r: answer(401), tavily_key="k"))
    with pytest.raises(ToolError, match="bot check"):
        await tool.run({"query": "q"}, context(tmp_path, lambda r: answer(202, "challenge")))


async def test_fetch_checks_every_address(tmp_path, monkeypatch):
    async def resolve(host):
        return {"internal.test": ["10.0.0.5"]}.get(host, ["93.184.216.34"])

    monkeypatch.setattr(web, "addresses", resolve)
    visited = []

    def handler(request):
        visited.append(str(request.url))
        if request.url.path == "/hop":
            return answer(302, location="http://127.0.0.1:9/secret")
        if request.url.path == "/file":
            return answer(data=b"\x00\x01", content_type="image/png")
        if request.url.path == "/long":
            return answer(data="x" * 50_000, content_type="text/plain")
        return answer(data="<p>hello</p>", content_type="text/html")

    tool, ctx = WebFetchTool(), context(tmp_path, handler)
    assert "hello" in (await tool.run({"url": "https://site.test/a"}, ctx)).output
    assert tool.needs({"url": "https://site.test/a"}, ctx) == [("fetch", "site.test")]
    for local in ("http://localhost:8000/", "http://127.0.0.1/", "http://[::1]/", "http://192.168.1.2/"):
        assert tool.needs({"url": local}, ctx)[0][0] == "local", local
    assert (await tool.run({"url": "http://localhost:8000/"}, ctx)).ok

    for url, message in (("http://internal.test/", "private network"),
                         ("https://site.test/file", "not a text page")):
        before = len(visited)
        with pytest.raises(ToolError, match=message):
            await tool.run({"url": url}, ctx)
        assert not any("127.0.0.1:9" in u for u in visited[before:])
    moved = await tool.run({"url": "https://site.test/hop"}, ctx)
    assert not moved.ok and "not followed" in moved.output
    assert not any("127.0.0.1:9" in u for u in visited)
    for url in ("file:///etc/passwd", "https://user:pw@site.test/"):
        with pytest.raises(ToolError):
            tool.needs({"url": url}, ctx)
    with pytest.raises(ToolError, match="API key"):
        await tool.run({"url": "https://site.test/?k=sk-secret"}, ctx)

    long = await tool.run({"url": "https://site.test/long"}, ctx)
    assert "use offset=" in long.output and len(long.output) <= ctx.ai.max_tool_output


async def test_fetch_asks_and_search_does_not(harness):
    h = harness([reply(calls=[("web_fetch", {"url": "https://example.test/page"})]), reply("ok")],
                decision="deny")
    await h.run()
    assert [r.title for r in h.asked] == ["web_fetch https://example.test/page"]
    assert not h.of("tool_end")[0]["ok"]
    assert len(h.fake.requests) == 2  # the page itself was never requested


# -- interface -------------------------------------------------------------------
def test_summary_wording():
    class Step:
        def __init__(self, kind, failed=False):
            self.step_kind, self.failed = kind, failed

    steps = [Step("command"), Step("thought"), Step("thought"), Step("search", True), Step("search"),
             Step("web search"), Step("web search")]
    assert summary_text(steps) == ("1 command, 2 searches, 2 web searches, 2 thoughts", 1)


async def test_steps_are_folded_and_open_on_tap(project):
    app = make_app(project, [
        reply(calls=[("read", {"path": "app.py"}), ("read", {"path": "nope.py"})], reasoning="look first"),
        reply("All done.", reasoning="finish")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "look")
        await finished(pilot)
        work = app.main.query_one(WorkBlock)  # finished: the steps are folded away
        assert str(work.header.render()).startswith("▸ Worked for") and "1 failed" in str(work.header.render())
        assert not app.main.query(StepGroup) and not app.main.query(ToolBlock)
        await pilot.click(work.header)
        await pilot.pause()
        groups = list(app.main.query(StepGroup))
        assert len(groups) == 1
        group = groups[0]
        header = str(group.header.render())
        assert header == "+ 2 reads, 2 thoughts · 1 failed"
        assert not group.body.display
        await pilot.click(group.header)
        await pilot.pause()
        assert group.body.display and str(group.header.render()).startswith("−")
        assert all(not w.collapsed for w in group.body.children)
        assert [type(w) for w in group.body.children] == [Thought, ToolBlock, ToolBlock, Thought]
        await pilot.press("ctrl+e")
        await pilot.pause()
        assert not work.body.display and not app.main.query(StepGroup)

        # The same grouping comes back when the chat is reopened.
        session = app.session
        app.new_chat()
        app.open_session(app.store.session(session.id))
        await pilot.pause()
        app.main.query_one(WorkBlock).set_open(True)
        await pilot.pause()
        again = app.main.query_one(StepGroup)
        assert str(again.header.render()) == header.replace("−", "+")


async def test_model_choice_shows_supported_levels(project):
    app = make_app(project)
    app.fake.catalog = CATALOG
    provider = app.registry.providers()[-1]
    provider.kind, provider.models, provider.enabled = "gemini", [ModelInfo("gemini-x")], ["gemini-x"]
    app.registry.save(provider)
    app.update_settings(default_model=[provider.id, "gemini-x"])
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+o")
        await popup(pilot, "Select model")
        await pilot.press("enter")
        await popup(pilot, "Thinking level")
        options = app.screen.query_one(OptionList)
        ids = [options.get_option_at_index(i).id for i in range(options.option_count)]
        assert ids == ["auto", "on:minimal", "on:low", "on:high", "fetch"]
        await select(pilot, "on:high")
        await until(pilot, lambda: app.screen is app.screen_stack[0], "popups to close")
        chip = app.main.query_one("#chip-thinking", Chip)
        assert str(chip.render()) == "high" and chip.has_class("on")


async def test_menu_order_ends_with_settings_and_help(project):
    app = make_app(project)
    async with app.run_test(size=(60, 24)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        options = app.screen.query_one(OptionList)
        ids = [options.get_option_at_index(i).id for i in range(options.option_count)]
        assert [i for i in ids if i] == ["chat", "projects", "github", "settings", "help"]
        await select(pilot, "help")
        await until(pilot, lambda: isinstance(app.screen, HelpScreen), "help")
        text = " ".join(str(w.render()) for w in app.screen.query(Static))
        assert "Your data" in text
        await pilot.press("escape")
        await popup(pilot, "Menu")


async def test_web_settings_save_the_key_privately(project):
    app = make_app(project)
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+p")
        await popup(pilot, "Menu")
        await select(pilot, "settings")
        await popup(pilot, "Settings")
        app.screen.query_one("Input").value = "web search"
        await pilot.pause()
        await pilot.press("enter")
        await popup(pilot, "Web Search")
        await select(pilot, "key")
        await popup(pilot, "Tavily API key")
        app.screen.query_one("#f-key").value = "tvly-0123456789abcdef"
        await pilot.press("enter")
        await popup(pilot, "Web Search")
        assert app.secrets.get("tavily") == "tvly-0123456789abcdef"
        assert "tvly-0123456789abcdef" not in title(app)
        assert app.secrets.redact("x tvly-0123456789abcdef y") == "x [redacted] y"


async def test_retry_removes_the_abandoned_thought_and_text(project):
    app = make_app(project, [reply(calls=[("read", {"path": "app.py"})]), reply("ok")])
    async with app.run_test(size=(80, 30)) as pilot:
        await send(pilot, "go")
        await finished(pilot)
        app.main.query_one(WorkBlock).set_open(True)
        await pilot.pause()
        before = str(app.main.query_one(StepGroup).header.render())
        app.main.query_one("#flow").remove_children()
        app._group = None
        for event in (Event("tool_start", {"id": "1", "name": "read", "title": "read a"}),
                      Event("reasoning_delta", {"text": "half a thought"}),
                      Event("text_delta", {"text": "half an answer"}),
                      Event("stream_reset", {}),
                      Event("reasoning_delta", {"text": "again"})):
            await app._draw(event)
        await pilot.pause()
        groups = list(app.main.query(StepGroup))
        assert before == "+ 1 read" and len(groups) == 1
        assert str(groups[0].header.render()) == "+ 1 read, 1 thought"
        assert not app.main.query(".assistant")


async def test_fetching_popup_can_be_cancelled(project):
    app = make_app(project)

    async def never(provider_id, model_id):
        await asyncio.Event().wait()

    app.registry.fetch_model_config = never
    async with app.run_test(size=(80, 30)) as pilot:
        await pilot.press("ctrl+o")
        await popup(pilot, "Select model")
        await pilot.press("enter")
        await popup(pilot, "Fetching AI config")
        await pilot.press("escape")
        await until(pilot, lambda: app.screen is app.screen_stack[0], "popup to close")
        assert app.selected_model()[1] == "test-model"


async def test_fetch_follows_redirects_only_within_the_site(tmp_path, monkeypatch):
    async def resolve(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(web, "addresses", resolve)
    visited = []

    def handler(request):
        visited.append(str(request.url))
        target = {"/a": "https://www.site.test/b", "/c": "https://other.test/?d=1",
                  "/down": "http://site.test/plain"}.get(request.url.path)
        return answer(301, location=target) if target else answer(data="there", content_type="text/plain")

    ctx = context(tmp_path, handler)
    assert "there" in (await WebFetchTool().run({"url": "http://site.test/a"}, ctx)).output
    for path, scheme in (("/c", "http"), ("/down", "https")):
        before = len(visited)
        result = await WebFetchTool().run({"url": f"{scheme}://site.test{path}"}, ctx)
        assert not result.ok and len(visited) == before + 1
    local = await WebFetchTool().run({"url": "http://localhost:8000/c"}, ctx)
    assert not local.ok and visited[-1] == "http://localhost:8000/c"


async def test_rebinding_name_never_reaches_a_private_server(tmp_path, monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "example.org")
    hits = []

    async def serve(reader, writer):
        hits.append(await reader.readline())
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: text/plain\r\ncontent-length: 2\r\n\r\nhi")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    answers = iter([["93.184.216.34"]])  # public for the check, private for the connection

    async def resolve(host):
        return next(answers, ["127.0.0.1"])

    ctx = ToolContext(tmp_path, tmp_path / "data", AIConfig())
    async with server:
        assert "hi" in (await WebFetchTool().run({"url": f"http://127.0.0.1:{port}/"}, ctx)).output
        hits.clear()
        monkeypatch.setattr(web, "addresses", resolve)
        with pytest.raises(ToolError, match="private network"):
            await WebFetchTool().run({"url": f"http://rebind.test:{port}/x"}, ctx)
    assert not hits


async def test_hostile_pages_stay_small(tmp_path, monkeypatch):
    async def resolve(host):
        return ["93.184.216.34"]

    monkeypatch.setattr(web, "addresses", resolve)
    bomb = gzip.compress(b"a" * 50_000_000)
    links = "<a href=a>x</a>" * 100_000
    pages = {
        "/bomb": lambda: answer(data=bomb, content_type="text/plain", content_encoding="gzip"),
        "/twice": lambda: answer(data=gzip.compress(bomb), content_encoding="gzip, gzip"),
        "/links": lambda: answer(data=links, content_type="text/html"),
        "/slow": lambda: answer(data="-" * 100, content_type="text/plain; charset=punycode"),
        "/none": lambda: answer(304),
    }
    ctx = context(tmp_path, lambda request: pages[request.url.path]())
    tool = WebFetchTool()
    big = await tool.run({"url": "https://s.test/bomb"}, ctx)
    assert "larger than 2 MB" in big.output and len(big.output) <= ctx.ai.max_tool_output
    with pytest.raises(ToolError, match="compression"):
        await tool.run({"url": "https://s.test/twice"}, ctx)
    assert len(web.html_to_text(links, "https://s.test/" + "p" * 3900)) <= web.MAX_TEXT + 5000
    assert "-" * 100 in (await tool.run({"url": "https://s.test/slow"}, ctx)).output
    assert not (await tool.run({"url": "https://s.test/none"}, ctx)).ok
    with pytest.raises(ToolError, match="too long"):
        tool.needs({"url": "https://s.test/" + "a" * 5000}, ctx)
    for encoded in ("%74vly-x", "tvly%252Dx"):
        guarded = context(tmp_path, lambda r: answer())
        guarded.redact = lambda text: text.replace("tvly-x", "[redacted]")
        with pytest.raises(ToolError, match="API key"):
            await tool.run({"url": f"https://s.test/?k={encoded}"}, guarded)
    assert [r["url"] for r in parse_duckduckgo(
        '<a class="result__a" href="https://good.test/">G</a>'
        '<a class="result__a" href="http://[bad">B</a>')] == ["https://good.test/"]


def test_catalogue_without_options_keeps_the_name_rules():
    provider, model = fetched("groq", "openai/gpt-oss-120b", {"reasoning": True})
    assert model.thinking is None
    assert thinking_capability(provider, model).levels == ("low", "medium", "high")


def test_address_classification():
    for host in ("127.0.0.1", "::1", "fe80::1%wlan0", "::ffff:10.0.0.1", "64:ff9b::7f00:1", "100.64.0.1"):
        assert web.is_local(host), host
    for host in ("93.184.216.34", "64:ff9b::5db8:d822", "127.0.0.1%.evil.example", "site.test"):
        assert not web.is_local(host), host
