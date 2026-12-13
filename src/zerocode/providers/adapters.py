"""Per-provider differences: thinking controls, parameters and history replay.

"OpenAI compatible" endpoints disagree about reasoning, token limits and which
extra fields must be echoed back, so every such difference lives here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from ..config import LEVELS, AIConfig
from .base import ModelInfo, Provider

SKIP_SIGNATURE = "skip_thought_signature_validator"
PLAIN_LEVELS = ("low", "medium", "high")


@dataclass(frozen=True)
class Thinking:
    supported: bool
    can_disable: bool = False
    levels: tuple = ()  # empty with supported=True means on/off only
    note: str = ""


def _gemini_version(model_id: str) -> float:
    match = re.search(r"gemini-(\d+(?:\.\d+)?)", model_id)
    return float(match.group(1)) if match else 0.0


def _nvidia_style(model_id: str) -> str:
    name = model_id.lower()
    if "gpt-oss" in name:
        return "effort"
    if "nemotron-3" in name:
        return "nemotron"
    if "deepseek" in name or "kimi" in name:
        return "thinking"
    if "qwen3" in name or "glm" in name:
        return "enable_thinking"
    return ""


def thinking_capability(provider: Provider, model: ModelInfo) -> Thinking:
    name = model.id.lower()
    unsupported = Thinking(False, note=f"{model.id} has no known thinking control.")
    if provider.kind == "gemini":
        version = _gemini_version(name)
        if version < 2.5 or any(word in name for word in ("image", "tts", "embedding", "audio")):
            return unsupported
        can_disable = version == 2.5 and "pro" not in name
        return Thinking(True, can_disable, PLAIN_LEVELS)
    if provider.kind == "openrouter":
        info = model.reasoning
        if info is None and "reasoning" not in model.supported_parameters:
            return unsupported
        info = info or {}
        efforts = set(info.get("supported_efforts") or PLAIN_LEVELS)
        levels = [level for level in PLAIN_LEVELS if level in efforts]
        if efforts & {"max", "xhigh"}:
            levels.append("maximum")
        return Thinking(True, not info.get("mandatory"), tuple(levels))
    if provider.kind == "groq":
        if "gpt-oss" in name and "safeguard" not in name:
            return Thinking(True, False, PLAIN_LEVELS)
        if "qwen3" in name:
            return Thinking(True, True, PLAIN_LEVELS)
        if "muse-spark" in name:
            return Thinking(True, False, LEVELS)
        return unsupported
    if provider.kind == "nvidia":
        style = _nvidia_style(name)
        if style == "effort":
            return Thinking(True, False, PLAIN_LEVELS)
        if style == "nemotron":
            return Thinking(True, True, ("low", "high"))
        if style:
            return Thinking(True, True, ())
        return unsupported
    if provider.thinking_style == "none":
        return Thinking(False, note="Set this provider's thinking style under Settings → API Providers.")
    levels = PLAIN_LEVELS if provider.thinking_style != "chat_template_kwargs" else ()
    return Thinking(True, True, levels)


def _pick_level(level: str, levels: tuple) -> str:
    if level in levels or not levels:
        return level
    wanted = LEVELS.index(level)
    lower = [item for item in levels if LEVELS.index(item) <= wanted]
    return lower[-1] if lower else levels[0]


def _apply_thinking(payload: dict, provider: Provider, model: ModelInfo,
                    thinking: str, level: str, notices: list) -> None:
    if provider.kind == "groq" and "qwen3" in model.id.lower() and payload.get("tools"):
        payload["reasoning_format"] = "parsed"  # "raw" is rejected alongside tools
    if thinking == "auto":
        return
    capability = thinking_capability(provider, model)
    if not capability.supported:
        notices.append(f"Thinking setting not sent: {capability.note}")
        return
    if thinking == "off" and not capability.can_disable:
        notices.append(f"Thinking cannot be turned off for {model.id}.")
        return
    on = thinking == "on"
    picked = _pick_level(level, capability.levels)
    if on and capability.levels and picked != level:
        notices.append(f"{model.id} does not offer “{level}” thinking; using “{picked}”.")

    kind = provider.kind
    if kind == "custom":
        style = provider.thinking_style
    elif kind == "openrouter":
        style = "reasoning_object"
    elif kind == "nvidia":
        family = _nvidia_style(model.id)
        style = {"effort": "reasoning_effort"}.get(family, "chat_template_kwargs")
    else:
        style = "reasoning_effort"

    if style == "reasoning_effort":
        value = "xhigh" if picked == "maximum" else picked
        payload["reasoning_effort"] = value if on else "none"
    elif style == "reasoning_object":
        value = picked
        if picked == "maximum":
            efforts = (model.reasoning or {}).get("supported_efforts") or []
            value = "max" if "max" in efforts else "xhigh"
        payload["reasoning"] = {"effort": value if on else "none"}
    else:
        family = _nvidia_style(model.id) if kind == "nvidia" else "enable_thinking"
        key = "thinking" if family == "thinking" else "enable_thinking"
        kwargs = {key: on}
        if on and family == "nemotron" and picked == "low":
            kwargs["low_effort"] = True
        payload["chat_template_kwargs"] = kwargs


def _valid_arguments(arguments: str) -> str:
    """A cut-off call must not be replayed: providers reject the whole request."""
    try:
        if isinstance(json.loads(arguments or "{}"), dict):
            return arguments or "{}"
    except ValueError:
        pass
    return "{}"


def build_messages(provider: Provider, model: ModelInfo, history: list[dict]) -> list[dict]:
    """Turn stored messages into the wire format this provider accepts."""
    wire = []
    for message in history:
        role = message["role"]
        if role == "tool":
            wire.append({"role": "tool", "tool_call_id": message["tool_call_id"],
                         "content": message.get("content") or ""})
            continue
        if role != "assistant":
            wire.append({"role": role, "content": message.get("content") or ""})
            continue
        source = message.get("source") or {}
        same_provider = source.get("provider") == provider.id
        same_model = same_provider and source.get("model") == model.id
        out = {"role": "assistant", "content": message.get("content") or ""}
        calls = []
        for position, call in enumerate(message.get("tool_calls") or []):
            item = {"id": call["id"], "type": "function",
                    "function": {"name": call["name"], "arguments": _valid_arguments(call["arguments"])}}
            if provider.kind == "gemini":
                if same_provider and call.get("extra"):
                    item["extra_content"] = call["extra"]
                elif position == 0 and _gemini_version(model.id) >= 3:
                    # History produced elsewhere has no signature; Gemini 3 requires one.
                    item["extra_content"] = {"google": {"thought_signature": SKIP_SIGNATURE}}
            calls.append(item)
        if calls:
            out["tool_calls"] = calls
            if same_model and provider.kind == "openrouter" and message.get("reasoning_details"):
                out["reasoning_details"] = message["reasoning_details"]
            if same_model and provider.kind == "nvidia" and message.get("reasoning"):
                out["reasoning_content"] = message["reasoning"]
        elif not out["content"]:
            continue
        wire.append(out)
    return wire


def build_payload(provider: Provider, model: ModelInfo, messages: list[dict], tools: list[dict],
                  ai: AIConfig, thinking: str = "auto", level: str = "medium") -> tuple[dict, list[str]]:
    """The request body for one model call, plus notes about anything not sent."""
    notices: list[str] = []
    payload: dict = {"model": model.id, "messages": messages, "stream": ai.streaming}
    if tools:
        payload["tools"] = tools
    if ai.streaming and provider.kind != "openrouter":
        payload["stream_options"] = {"include_usage": True}
    if ai.max_output_tokens:
        limit = ai.max_output_tokens
        if model.max_output and limit > model.max_output:
            limit = model.max_output
            notices.append(f"Output limit lowered to {limit}, the most {model.id} allows.")
        payload["max_completion_tokens" if provider.kind == "groq" else "max_tokens"] = limit
    for name, value in (("temperature", ai.temperature), ("top_p", ai.top_p)):
        if value is None:
            continue
        if provider.kind == "openrouter" and model.supported_parameters and name not in model.supported_parameters:
            notices.append(f"{name} is not supported by {model.id} and was not sent.")
            continue
        payload[name] = value
    _apply_thinking(payload, provider, model, thinking, level, notices)
    return payload, notices


OPTIONAL_PARAMS = ("stream_options", "reasoning_effort", "reasoning", "reasoning_format",
                   "chat_template_kwargs", "temperature", "top_p", "tool_choice")


def rejected_parameter(payload: dict, message: str) -> str | None:
    """The optional parameter a 400 response complains about, if any."""
    lowered = message.lower()
    for name in OPTIONAL_PARAMS:
        if name in payload and re.search(rf"(?<![a-z_]){name}(?![a-z_])", lowered):
            return name
    return None
