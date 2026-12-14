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
    supported: bool  # True when there is something the user can change
    can_disable: bool = False
    levels: tuple = ()  # empty with supported=True means on/off only
    note: str = ""
    default: str = ""  # the model's own default level, when known
    wire: str = ""  # NVIDIA: "effort" or "template"
    source: str = "built-in rules"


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


def _ordered(efforts) -> tuple:
    return tuple(level for level in LEVELS if level in efforts)


def describe_thinking(provider: Provider, model: ModelInfo, entry: dict | None) -> dict | None:
    """What the provider or the catalogue says about this model, or None if neither does."""
    info = model.reasoning if isinstance(model.reasoning, dict) else None
    if info and info.get("supported_efforts"):
        efforts = set(info["supported_efforts"])
        levels = _ordered(efforts)
        can_disable = not info.get("mandatory")
        return {"supported": bool(levels) or can_disable, "can_disable": can_disable,
                "levels": list(levels), "default": str(info.get("default_effort") or ""),
                "wire": "", "source": "the provider", "reasons": True}
    if provider.kind == "custom" or not entry or "reasoning" not in entry:
        return None
    if entry.get("reasoning") and "reasoning_options" not in entry:
        return None  # it thinks, but the catalogue does not say how to control it
    result = {"supported": False, "can_disable": False, "levels": [], "default": "", "wire": "",
              "source": "models.dev", "reasons": bool(entry.get("reasoning"))}
    if not entry.get("reasoning"):
        return result
    options = {item.get("type"): item for item in entry.get("reasoning_options") or []
               if isinstance(item, dict)}
    values = set((options.get("effort") or {}).get("values") or [])
    levels = _ordered(values)
    toggle = "toggle" in options
    budget = options.get("budget_tokens")
    can_disable = toggle or "none" in values or (budget is not None and budget.get("min") == 0)
    if provider.kind == "gemini" and budget is not None and not levels:
        levels = PLAIN_LEVELS  # the OpenAI-compatible endpoint maps levels onto budgets
    wire = ""
    if provider.kind == "nvidia":
        wire = "effort" if levels else "template"
    result.update(supported=bool(levels) or can_disable, can_disable=can_disable,
                  levels=list(levels), wire=wire, none="none" in values)
    return result


def _rules(provider: Provider, model: ModelInfo) -> Thinking:
    """Used until the model's details are fetched, or when nobody publishes them."""
    name = model.id.lower()
    unsupported = Thinking(False, note=f"{model.id} has no known thinking control.")
    if provider.kind == "gemini":
        version = _gemini_version(name)
        if version < 2.5 or any(word in name for word in ("image", "tts", "embedding", "audio")):
            return unsupported
        return Thinking(True, version == 2.5 and "pro" not in name, PLAIN_LEVELS)
    if provider.kind == "openrouter":
        if model.reasoning is None and "reasoning" not in model.supported_parameters:
            return unsupported
        info = model.reasoning or {}
        levels = _ordered(set(info.get("supported_efforts") or ())) or PLAIN_LEVELS
        return Thinking(True, not info.get("mandatory"), levels)
    if provider.kind == "groq":
        if "gpt-oss" in name and "safeguard" not in name:
            return Thinking(True, False, PLAIN_LEVELS)
        if "qwen3" in name:  # the older 32B model only switches on and off
            return Thinking(True, True, () if "qwen3-32b" in name else PLAIN_LEVELS)
        if "muse-spark" in name:
            return Thinking(True, False, LEVELS[:-1])
        return unsupported
    if provider.kind == "nvidia":
        style = _nvidia_style(name)
        if style == "effort":
            return Thinking(True, False, PLAIN_LEVELS, wire="effort")
        if style == "nemotron":
            return Thinking(True, True, ("low", "high"), wire="template")
        if style:
            return Thinking(True, True, (), wire="template")
        return unsupported
    if provider.thinking_style == "none":
        return Thinking(False, note="Set this provider's thinking style under Settings → API Providers.")
    levels = PLAIN_LEVELS if provider.thinking_style != "chat_template_kwargs" else ()
    return Thinking(True, True, levels)


def thinking_capability(provider: Provider, model: ModelInfo) -> Thinking:
    found = model.thinking
    if not isinstance(found, dict) or provider.kind == "custom" and provider.thinking_style == "none":
        return _rules(provider, model)
    note = ""
    if not found.get("supported"):
        note = (f"{model.id} always thinks; the level cannot be changed." if found.get("reasons")
                else f"{model.id} does not have a thinking setting.")
    return Thinking(bool(found.get("supported")), bool(found.get("can_disable")),
                    tuple(found.get("levels") or ()), note, found.get("default") or "",
                    found.get("wire") or "", found.get("source") or "")


def pick_level(level: str, levels: tuple) -> str:
    """The closest level the model offers, preferring the next one down."""
    level = "max" if level == "maximum" else level
    if level in levels or not levels or level not in LEVELS:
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
    level = "max" if level == "maximum" else level
    picked = pick_level(level, capability.levels)
    if on and capability.levels and picked != level:
        notices.append(f"{model.id} does not offer “{level}” thinking; using “{picked}”.")
    has_levels = bool(capability.levels)

    kind = provider.kind
    if kind == "custom":
        style = provider.thinking_style
    elif kind == "openrouter":
        style = "reasoning_object"
    elif kind == "nvidia":
        style = "reasoning_effort" if capability.wire == "effort" else "chat_template_kwargs"
        # A model with levels but no "none" effort is switched off through its template.
        if not on and style == "reasoning_effort" and not (model.thinking or {}).get("none"):
            style = "chat_template_kwargs"
    else:
        style = "reasoning_effort"

    if style == "reasoning_effort":
        payload["reasoning_effort"] = (picked if has_levels else "default") if on else "none"
    elif style == "reasoning_object":
        if not on:
            payload["reasoning"] = {"effort": "none"}
        else:
            payload["reasoning"] = {"effort": picked} if has_levels else {"enabled": True}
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
