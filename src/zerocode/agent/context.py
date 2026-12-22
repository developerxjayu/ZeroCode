"""History assembly, token estimation and compaction helpers."""

from __future__ import annotations

import json

from ..storage import Message

DEFAULT_WINDOW = 128_000
SUMMARY_PREFIX = "[Summary of the earlier conversation, which was compacted to save context]\n"


def estimate_tokens(value) -> int:
    """A provider-neutral approximation: about four characters per token."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return len(text) // 4 + 1


def active_messages(messages: list[Message]) -> tuple[str, list[Message]]:
    """The latest summary (if any) and the chat messages it does not cover."""
    summary, covered = "", 0
    for message in messages:
        if message.kind == "summary":
            summary, covered = message.data["content"], message.data["covers"]
    chat = [m for m in messages if m.kind in ("user", "assistant", "tool") and m.seq > covered]
    return summary, chat


def build_history(summary: str, chat: list[Message]) -> list[dict]:
    """Messages for the model, repaired so every tool call has exactly one result.

    A crash or interruption can leave a call unanswered, which providers reject.
    """
    history: list[dict] = []
    if summary:
        history.append({"role": "user", "content": SUMMARY_PREFIX + summary})
    pending: list[str] = []

    def close():
        for call_id in pending:
            history.append({"role": "tool", "tool_call_id": call_id,
                            "content": "[error] No result: the run was interrupted."})
        pending.clear()

    for message in chat:
        data = message.data
        if message.kind == "tool":
            if data["tool_call_id"] in pending:
                pending.remove(data["tool_call_id"])
                history.append(data)
            continue
        close()
        history.append(data)
        pending.extend(call["id"] for call in data.get("tool_calls") or [])
    close()
    return history


def split_point(chat: list[Message], keep_tokens: int) -> int:
    """Index where the kept tail starts; 0 means there is nothing to summarise.

    The cut never separates a tool result from the call that produced it.
    """
    boundaries = [i for i, m in enumerate(chat) if m.kind != "tool" and i > 0]
    if not boundaries:
        return 0
    for index in boundaries:
        if sum(estimate_tokens(m.data) for m in chat[index:]) <= keep_tokens:
            return index
    return boundaries[-1]


def transcript(summary: str, chat: list[Message], max_chars: int) -> str:
    parts = [f"Earlier summary:\n{summary}"] if summary else []
    for message in chat:
        data = message.data
        if message.kind == "tool":
            parts.append(f"TOOL RESULT ({data.get('name', '')}): {data.get('content', '')[:1500]}")
            continue
        text = (data.get("content") or "")[:4000]
        for item in data.get("attachments") or []:
            text += f"\n[attached {item.get('path')}]"
        for call in data.get("tool_calls") or []:
            text += f"\n[called {call['name']} {call['arguments'][:600]}]"
        parts.append(f"{data['role'].upper()}: {text}")
    result = "\n\n".join(parts)
    if len(result) > max_chars:  # keep the task statement and the latest work
        head = max_chars // 3
        result = result[:head] + "\n…\n" + result[-(max_chars - head):]
    return result


def mechanical_summary(summary: str, chat: list[Message]) -> str:
    """Used when the model cannot produce a summary."""
    lines = [summary] if summary else []
    for message in chat:
        if message.kind == "user":
            lines.append(f"User asked: {message.data.get('content', '')[:600]}")
        elif message.kind == "tool":
            status = "ok" if message.data.get("ok") else "failed"
            lines.append(f"Ran {message.data.get('title', message.data.get('name', 'tool'))} ({status})")
    return "\n".join(lines)[-12000:]


def shrink_old_outputs(history: list[dict], keep: int = 3) -> list[dict]:
    """Blank all but the newest tool results, as a last resort to fit the budget."""
    tool_positions = [i for i, m in enumerate(history) if m["role"] == "tool"]
    old = set(tool_positions[:-keep]) if keep else set(tool_positions)
    return [dict(m, content="[older output removed to save context]") if i in old else m
            for i, m in enumerate(history)]


def cap_outputs(history: list[dict], max_tokens: int) -> list[dict]:
    """Cut tool results so that together they fit in ``max_tokens``."""
    count = sum(1 for m in history if m["role"] == "tool")
    if not count:
        return history
    each = max(max_tokens * 4 // count, 400)
    return [dict(m, content=truncate(m["content"], each, "head_tail")) if m["role"] == "tool" else m
            for m in history]


def truncate(text: str, limit: int, style: str) -> str:
    if len(text) <= limit:
        return text
    note = f"\n… [{len(text) - limit} characters truncated] …\n"
    if style == "head":
        return text[:limit] + note
    if style == "tail":
        return note + text[-limit:]
    return text[:limit // 2] + note + text[-(limit - limit // 2):]
