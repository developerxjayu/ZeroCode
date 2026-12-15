"""OpenAI-compatible HTTP client: model discovery, streaming chat and retries."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Awaitable, Callable

import httpx

from ..unicode import scrub
from .base import Completion, ModelInfo, Provider, ProviderError, ToolCall, input_kinds

OVERFLOW_HINTS = (
    "context length", "context_length", "maximum context", "context window", "too many tokens",
    "request too large", "reduce the length", "input token count", "exceeds the maximum number of tokens",
    "prompt is too long",
)

Delta = Callable[[str, str], None]  # (kind, text) where kind is "text" or "reasoning"


def _headers(provider: Provider, key: str) -> dict:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if provider.kind == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/developerxjayu/ZeroCode"
        headers["X-Title"] = "ZeroCode"
    return headers


def _error_message(body: str) -> str:
    try:
        data = json.loads(body)
    except ValueError:
        return " ".join(body.split())[:300]
    if isinstance(data, list) and data:
        data = data[0]
    if not isinstance(data, dict):
        return str(data)[:300]
    error = data.get("error", data)
    if isinstance(error, dict):
        message = error.get("message") or error.get("detail") or error.get("title") or json.dumps(error)
        metadata = error.get("metadata")
        if isinstance(metadata, dict) and metadata.get("raw"):
            message = f"{message}: {metadata['raw']}"
    else:
        message = str(error)
    return " ".join(str(message).split())[:400]


def http_error(status: int, body: str, retry_after: str | None = None) -> ProviderError:
    detail = _error_message(body)
    lowered = detail.lower()
    try:
        after = float(retry_after) if retry_after else None
    except ValueError:
        after = None
    if status in (401, 403):
        return ProviderError("auth", f"The provider rejected the API key or access ({status}). {detail}", status)
    if status == 402:
        return ProviderError("credits", f"The account has insufficient credits. {detail}", status)
    if status == 413 or (status == 400 and any(hint in lowered for hint in OVERFLOW_HINTS)):
        return ProviderError("context_overflow", f"The request is too large for this model. {detail}", status)
    if status == 400 and "api key" in lowered:
        return ProviderError("auth", f"The provider rejected the API key. {detail}", status)
    if status == 404:
        return ProviderError("not_found", f"Model or endpoint not found (404). {detail}", status)
    if status == 429:
        return ProviderError("rate_limit", f"Rate limited (429). {detail}", status, True, after)
    if status in (408, 409, 425) or status >= 500:
        return ProviderError("server", f"Provider error ({status}). {detail}", status, True, after)
    if 300 <= status < 400:
        return ProviderError("invalid", f"The endpoint redirected ({status}). Check the base URL.", status)
    return ProviderError("bad_request", f"The provider rejected the request ({status}). {detail}", status)


def _transport_error(error: Exception, timeout: float) -> ProviderError:
    if isinstance(error, httpx.TimeoutException):
        return ProviderError("timeout", f"No response from the provider within {timeout:g}s.", retryable=True)
    if isinstance(error, (httpx.InvalidURL, httpx.UnsupportedProtocol)):
        return ProviderError("invalid", "The base URL is not valid.")
    return ProviderError("network", f"Network error: {error or type(error).__name__}", retryable=True)


# The longest wait between attempts when retrying without limit.
UNLIMITED_MAX_WAIT = 300.0


async def with_retries(operation: Callable[[], Awaitable], limit: int, backoff: float,
                       on_retry: Callable[[int, float, ProviderError], None] | None = None,
                       sleep=asyncio.sleep,
                       forever: Callable[[ProviderError], bool] | None = None):
    """Run ``operation``, retrying transient provider errors with exponential backoff.

    ``forever`` is asked about each error: while it accepts them there is no
    limit, and once it declines the normal limit applies to the attempts so far.
    """
    attempt = 0
    while True:
        try:
            return await operation()
        except ProviderError as error:
            unlimited = forever is not None and forever(error)
            if not unlimited:
                too_long = error.retry_after is not None and error.retry_after > 120
                if not error.retryable or attempt >= limit or too_long:
                    raise
            attempt += 1
            delay = min(backoff * 2 ** min(attempt - 1, 10), 60.0)
            if error.retry_after is not None:
                delay = max(delay, error.retry_after)
            if unlimited:
                delay = min(delay, UNLIMITED_MAX_WAIT)
            if on_retry:
                on_retry(attempt, delay, error)
            await sleep(delay)


class _ThinkSplitter:
    """Route a leading <think>…</think> block in content to the reasoning channel."""

    OPEN, CLOSE = "<think>", "</think>"

    def __init__(self):
        self.state = "start"
        self.buffer = ""

    def feed(self, text: str) -> list[tuple[str, str]]:
        if self.state == "text":
            return [("text", text)]
        self.buffer += text
        if self.state == "start":
            head = self.buffer.lstrip()
            if self.OPEN.startswith(head):
                return []
            if not head.startswith(self.OPEN):
                self.state = "text"
                out, self.buffer = self.buffer, ""
                return [("text", out)]
            self.state = "think"
            self.buffer = head[len(self.OPEN):]
        end = self.buffer.find(self.CLOSE)
        if end >= 0:
            thought, rest = self.buffer[:end], self.buffer[end + len(self.CLOSE):].lstrip("\n")
            self.state, self.buffer = "text", ""
            return [p for p in (("reasoning", thought), ("text", rest)) if p[1]]
        # Hold back a partial closing tag.
        keep = len(self.CLOSE) - 1
        if len(self.buffer) <= keep:
            return []
        thought, self.buffer = self.buffer[:-keep], self.buffer[-keep:]
        return [("reasoning", thought)]

    def flush(self) -> list[tuple[str, str]]:
        out, self.buffer = self.buffer, ""
        if not out:
            return []
        return [("reasoning" if self.state == "think" else "text", out)]


class _Assembler:
    def __init__(self, on_delta: Delta | None):
        self.result = Completion()
        self.on_delta = on_delta
        self.splitter = _ThinkSplitter()
        self.calls: list[dict] = []
        self.slots: dict = {}

    def _emit(self, pieces: list[tuple[str, str]]) -> None:
        for kind, text in pieces:
            if kind == "text":
                self.result.content += text
            else:
                self.result.reasoning += text
            if self.on_delta:
                self.on_delta(kind, text)

    def add(self, chunk: dict) -> None:
        if chunk.get("error"):
            error = http_error(int(chunk["error"].get("code") or 500)
                               if isinstance(chunk["error"], dict) and str(chunk["error"].get("code", "")).isdigit()
                               else 500, json.dumps(chunk))
            raise error
        usage = chunk.get("usage") or (chunk.get("x_groq") or {}).get("usage")
        if usage:
            self.result.usage = usage
        for choice in chunk.get("choices") or []:
            if choice.get("index", 0) != 0:
                continue
            delta = choice.get("delta") or choice.get("message") or {}
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(thought, str) and thought:
                self._emit([("reasoning", thought)])
            if delta.get("reasoning_details"):
                self._merge_details(delta["reasoning_details"])
            content = delta.get("content")
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            if content:
                self._emit(self.splitter.feed(content))
            for position, call in enumerate(delta.get("tool_calls") or []):
                self._add_call(call, position)
            if choice.get("finish_reason"):
                self.result.finish_reason = choice["finish_reason"]

    def _merge_details(self, details: list) -> None:
        """Rejoin streamed reasoning blocks without reordering them."""
        for item in details:
            last = self.result.reasoning_details[-1] if self.result.reasoning_details else None
            if last and last.get("type") == item.get("type") and last.get("index") == item.get("index"):
                for key, value in item.items():
                    if key in ("text", "summary", "data") and isinstance(value, str):
                        last[key] = (last.get(key) or "") + value
                    elif value is not None:
                        last[key] = value
            else:
                self.result.reasoning_details.append(dict(item))

    def _add_call(self, call: dict, position: int) -> None:
        index = call.get("index", position)
        function = call.get("function") or {}
        entry = self.slots.get(index)
        # Some endpoints send parallel calls under one index with different ids.
        if entry is None or (call.get("id") and entry["id"] and call["id"] != entry["id"]):
            entry = {"id": "", "name": "", "arguments": "", "extra": None}
            self.slots[index] = entry
            self.calls.append(entry)
        entry["id"] = entry["id"] or call.get("id") or ""
        name = function.get("name")
        if name and name != entry["name"]:
            entry["name"] += name
        arguments = function.get("arguments")
        if isinstance(arguments, dict):
            entry["arguments"] = json.dumps(arguments)
        elif arguments:
            entry["arguments"] += arguments
        if call.get("extra_content"):
            entry["extra"] = call["extra_content"]

    def finish(self) -> Completion:
        self._emit(self.splitter.flush())
        self.result.tool_calls = [
            ToolCall(c["id"] or f"call_{uuid.uuid4().hex[:12]}", c["name"], c["arguments"], c["extra"])
            for c in self.calls if c["name"]
        ]
        return self.result


class ProviderClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport  # tests inject a mock transport

    def _http(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(30.0, timeout)), transport=self.transport)

    async def _get_json(self, http: httpx.AsyncClient, url: str, headers: dict):
        response = await http.get(url, headers=headers)
        if response.status_code != 200:
            raise http_error(response.status_code, response.text, response.headers.get("retry-after"))
        try:
            return response.json()
        except ValueError:
            raise ProviderError("invalid", "The endpoint did not return JSON. Check the base URL.") from None

    async def list_models(self, provider: Provider, key: str, timeout: float = 30) -> list[ModelInfo]:
        headers = _headers(provider, key)
        try:
            async with self._http(timeout) as http:
                if provider.kind == "openrouter":
                    # /models is public on OpenRouter, so check the key separately.
                    await self._get_json(http, f"{provider.base_url}/key", headers)
                data = await self._get_json(http, f"{provider.base_url}/models", headers)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise _transport_error(error, timeout) from None
        items = data.get("data", data.get("models")) if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ProviderError("invalid", "The endpoint did not return a model list.")
        models = {}
        for item in items:
            item = {"id": item} if isinstance(item, str) else item
            if not isinstance(item, dict) or not item.get("id"):
                continue
            model_id = str(item["id"]).removeprefix("models/")
            top = item.get("top_provider") or {}
            architecture = item.get("architecture")
            inputs = (architecture if isinstance(architecture, dict) else item).get("input_modalities")
            models[model_id] = ModelInfo(
                model_id,
                int(item.get("context_length") or item.get("context_window")
                    or item.get("max_model_len") or 0),
                int(item.get("max_completion_tokens") or top.get("max_completion_tokens") or 0),
                list(item.get("supported_parameters") or []),
                item.get("reasoning") if isinstance(item.get("reasoning"), dict) else None,
                inputs=input_kinds(inputs),
            )
        return sorted(models.values(), key=lambda m: m.id.lower())

    async def chat(self, provider: Provider, key: str, payload: dict, timeout: float,
                   on_delta: Delta | None = None) -> Completion:
        payload = scrub(payload)
        url = f"{provider.base_url}/chat/completions"
        headers = _headers(provider, key)
        assembler = _Assembler(on_delta)
        try:
            async with self._http(timeout) as http:
                if not payload.get("stream"):
                    response = await http.post(url, headers=headers, json=payload)
                    if response.status_code != 200:
                        raise http_error(response.status_code, response.text,
                                         response.headers.get("retry-after"))
                    assembler.add(self._parse(response.text))
                else:
                    await self._stream(http, url, headers, payload, assembler)
        except (httpx.HTTPError, httpx.InvalidURL) as error:
            raise _transport_error(error, timeout) from None
        result = assembler.finish()
        if not result.content and not result.tool_calls and not result.finish_reason:
            raise ProviderError("server", "The provider returned an empty response.", retryable=True)
        return result

    @staticmethod
    def _parse(text: str) -> dict:
        try:
            data = json.loads(text)
        except ValueError:
            raise ProviderError("invalid", "The endpoint returned malformed data.") from None
        if not isinstance(data, dict):
            raise ProviderError("invalid", "The endpoint returned unexpected data.")
        return data

    async def _stream(self, http, url, headers, payload, assembler) -> None:
        async with http.stream("POST", url, headers=headers, json=payload) as response:
            if response.status_code != 200:
                body = (await response.aread()).decode("utf-8", "replace")
                raise http_error(response.status_code, body, response.headers.get("retry-after"))
            if "application/json" in response.headers.get("content-type", ""):
                # The server ignored "stream".
                assembler.add(self._parse((await response.aread()).decode("utf-8", "replace")))
                return
            done = False
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    done = True
                    break
                if data:
                    assembler.add(self._parse(data))
            if not done and not assembler.result.finish_reason:
                raise ProviderError("network", "The response stream ended early.", retryable=True)
