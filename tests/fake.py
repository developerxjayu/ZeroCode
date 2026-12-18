"""A scripted OpenAI-compatible provider used by the tests."""

from __future__ import annotations

import json

import httpx


def sse(chunks: list[dict]) -> str:
    return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def reply(text: str = "", calls: list | None = None, finish: str = "", reasoning: str = "",
          usage: tuple = (100, 20), extra: dict | None = None) -> dict:
    return {"text": text, "calls": calls or [], "finish": finish, "reasoning": reasoning,
            "usage": usage, "extra": extra}


def error(status: int, message: str, headers: dict | None = None) -> dict:
    return {"status": status, "message": message, "headers": headers or {}}


class FakeProvider:
    """Answers chat requests from a script; records every request body."""

    def __init__(self, script: list | None = None, models: list | None = None):
        self.script = list(script or [])
        self.models = models if models is not None else [{"id": "test-model", "context_length": 100_000}]
        self.requests: list[dict] = []
        self.headers: list[dict] = []
        self.counter = 0
        self.catalog: dict = {}  # served as the models.dev catalogue
        self.github = None  # optional handler for api.github.com
        self.github_requests: list = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(dict(request.headers))
        if request.url.host == "api.github.com":
            self.github_requests.append(request)
            if self.github is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return self.github(request)
        if request.url.host == "models.dev":
            return httpx.Response(200, json=self.catalog)
        if request.url.path.endswith("/key"):
            ok = request.headers.get("authorization") == "Bearer good-key-123456"
            return httpx.Response(200 if ok else 401, json={"error": {"message": "bad key"}})
        if request.url.path.endswith("/models"):
            if request.headers.get("authorization") == "Bearer wrong":
                return httpx.Response(401, json={"error": {"message": "Invalid API key"}})
            return httpx.Response(200, json={"data": self.models})
        body = json.loads(request.content)
        self.requests.append(body)
        item = self.script.pop(0) if self.script else reply("(script exhausted)")
        if callable(item):
            item = item(body)
        if isinstance(item, Exception):
            raise item
        if "status" in item:
            return httpx.Response(item["status"], json={"error": {"message": item["message"]}},
                                  headers=item["headers"])
        return self.respond(body, item)

    def respond(self, body: dict, item: dict) -> httpx.Response:
        calls = []
        for index, (name, args) in enumerate(item["calls"]):
            self.counter += 1
            call = {"index": index, "id": f"call_{self.counter}", "type": "function",
                    "function": {"name": name,
                                 "arguments": args if isinstance(args, str) else json.dumps(args)}}
            if item["extra"]:
                call["extra_content"] = item["extra"]
            calls.append(call)
        finish = item["finish"] or ("tool_calls" if calls else "stop")
        usage = {"prompt_tokens": item["usage"][0], "completion_tokens": item["usage"][1]}
        message = {"role": "assistant", "content": item["text"]}
        if item["reasoning"]:
            message["reasoning_content"] = item["reasoning"]
        if calls:
            message["tool_calls"] = calls
        if not body.get("stream"):
            return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": finish}],
                                             "usage": usage})
        chunks = []
        if item["reasoning"]:
            chunks.append({"choices": [{"delta": {"reasoning_content": item["reasoning"]}}]})
        text = item["text"]
        for start in range(0, len(text), 7):
            chunks.append({"choices": [{"delta": {"content": text[start:start + 7]}}]})
        for call in calls:  # split arguments across two chunks, as real servers do
            args = call["function"]["arguments"]
            middle = len(args) // 2
            first = dict(call, function={"name": call["function"]["name"], "arguments": args[:middle]})
            chunks.append({"choices": [{"delta": {"tool_calls": [first]}}]})
            chunks.append({"choices": [{"delta": {"tool_calls": [
                {"index": call["index"], "function": {"arguments": args[middle:]}}]}}]})
        chunks.append({"choices": [{"delta": {}, "finish_reason": finish}]})
        chunks.append({"choices": [], "usage": usage})
        return httpx.Response(200, text=sse(chunks), headers={"content-type": "text/event-stream"})
