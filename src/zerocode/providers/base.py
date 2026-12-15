"""Types shared by the provider layer."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

# Official OpenAI-compatible endpoints. Users can change them in Settings.
PRESETS = {
    "gemini": ("Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai"),
    "openrouter": ("OpenRouter", "https://openrouter.ai/api/v1"),
    "nvidia": ("NVIDIA", "https://integrate.api.nvidia.com/v1"),
    "groq": ("Groq", "https://api.groq.com/openai/v1"),
}

# How a custom endpoint expects the thinking setting, if at all.
THINKING_STYLES = ("none", "reasoning_effort", "reasoning_object", "chat_template_kwargs")


def input_kinds(value) -> list | None:
    """Normalise a list of input types; model lists say "pdf" or "file" for documents."""
    if not isinstance(value, list):
        return None
    return sorted({"file" if str(v) == "pdf" else str(v) for v in value}) or None


# Used only when neither the provider nor the catalogue says what a model accepts.
_SEES_IMAGES = re.compile(
    r"(?i)(gemini|gemma-3(?!-1b)|gemma-4|gpt-4o|gpt-4\.1|gpt-5|claude|vision|[-/]vl\b|vl-|llava|pixtral"
    r"|llama-4|multimodal|omni)")


def sees_images(model: "ModelInfo") -> bool:
    if model.inputs is not None:
        return "image" in model.inputs
    return bool(_SEES_IMAGES.search(model.id))


@dataclass
class ModelInfo:
    id: str
    context_length: int = 0  # 0 = unknown
    max_output: int = 0
    supported_parameters: list = field(default_factory=list)
    reasoning: dict | None = None
    thinking: dict | None = None  # fetched when the model is selected
    inputs: list | None = None  # "image", "file"…; None = not known

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ModelInfo":
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})


@dataclass
class Provider:
    id: str
    name: str
    kind: str  # gemini | openrouter | nvidia | groq | custom
    base_url: str
    models: list = field(default_factory=list)  # list[ModelInfo]
    enabled: list = field(default_factory=list)  # list[str]
    thinking_style: str = "none"
    configured: bool = False

    def model(self, model_id: str) -> ModelInfo | None:
        return next((m for m in self.models if m.id == model_id), None)

    def to_dict(self) -> dict:
        data = asdict(self)
        data.pop("configured")
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Provider":
        values = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        values["models"] = [ModelInfo.from_dict(m) for m in values.get("models", [])]
        return cls(**values)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: str
    extra: dict | None = None  # provider data to echo back (Gemini thought signatures)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Completion:
    content: str = ""
    reasoning: str = ""
    tool_calls: list = field(default_factory=list)
    finish_reason: str = ""
    usage: dict = field(default_factory=dict)
    reasoning_details: list = field(default_factory=list)


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, status: int = 0,
                 retryable: bool = False, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind  # auth | network | timeout | rate_limit | server | not_found
        self.message = message  # | bad_request | context_overflow | credits | invalid
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after


def validate_base_url(url: str) -> str:
    url = url.strip().rstrip("/")
    # Tolerate a pasted full endpoint.
    for suffix in ("/chat/completions", "/models"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProviderError("invalid", "The base URL must look like https://host/v1")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ProviderError("invalid", "The base URL must not contain credentials or a query.")
    host = parts.hostname
    try:
        address = ipaddress.ip_address(host)
        local = address.is_loopback or address.is_private
    except ValueError:
        local = host == "localhost"  # names such as 10.example.com are not local
    if parts.scheme == "http" and not local:
        raise ProviderError(
            "invalid", "Plain http would send your API key unencrypted. Use https (http is allowed for local hosts).")
    return url
