"""Persistent settings: AI Config, permissions and general preferences."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any

MODES = ("build", "ask", "goal")
# Goal mode removes every approval, so it is chosen per chat and never a default.
DEFAULT_MODES = ("build", "ask")
THINKING = ("auto", "on", "off")
LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
WEB_SEARCH = ("auto", "tavily", "duckduckgo")
PERMISSION_VALUES = ("allow", "ask", "deny")


@dataclass
class AIConfig:
    max_output_tokens: int = 0  # 0 = Auto
    context_budget: int = 0  # 0 = Auto
    compaction_threshold: int = 80
    auto_compaction: bool = True
    max_steps: int = 50  # 0 = Unlimited
    retry_limit: int = 3
    retry_backoff: float = 2.0
    request_timeout: int = 120
    shell_timeout: int = 120
    max_tool_output: int = 30000
    truncation: str = "head_tail"
    max_parallel_subagents: int = 2
    max_subagents: int = 8
    request_concurrency: int = 3
    streaming: bool = True
    temperature: float | None = None
    top_p: float | None = None
    auto_continue: bool = True
    interrupt_behavior: str = "keep"


@dataclass(frozen=True)
class FieldSpec:
    label: str
    help: str
    kind: str  # int | float | bool | choice | optfloat
    minimum: float = 0
    maximum: float = 0
    zero_label: str = ""
    choices: tuple = ()
    presets: tuple = ()


AI_FIELDS: dict[str, FieldSpec] = {
    "max_output_tokens": FieldSpec(
        "Maximum output tokens", "Most tokens the model may generate per call. This is not the context window.",
        "int", 256, 1_000_000, zero_label="Auto", presets=(0, 4096, 8192, 16384, 32768)),
    "context_budget": FieldSpec(
        "Context budget", "Most input context to send. Auto uses the selected model's window.",
        "int", 4000, 4_000_000, zero_label="Auto", presets=(0, 32000, 128000, 200000, 1000000)),
    "compaction_threshold": FieldSpec(
        "Compaction threshold %", "Summarise older history once the context reaches this share of the budget.",
        "int", 40, 95, presets=(60, 70, 80, 90)),
    "auto_compaction": FieldSpec("Automatic compaction", "Compact context automatically.", "bool"),
    "max_steps": FieldSpec(
        "Maximum agent steps", "Model calls allowed per task. Unlimited still obeys cancel and permissions.",
        "int", 1, 100_000, zero_label="Unlimited", presets=(10, 25, 50, 100, 200, 0)),
    "retry_limit": FieldSpec(
        "Retry limit", "Retries for network errors, rate limits and server errors.",
        "int", 0, 10, presets=(0, 1, 3, 5)),
    "retry_backoff": FieldSpec("Retry backoff (s)", "First retry delay; it doubles each time.", "float", 0.1, 60),
    "request_timeout": FieldSpec(
        "Request timeout (s)", "Give up if the provider sends nothing for this long.", "int", 10, 900),
    "shell_timeout": FieldSpec("Shell timeout (s)", "Kill shell commands that run longer.", "int", 1, 3600),
    "max_tool_output": FieldSpec(
        "Max tool output (chars)", "Longer tool results are truncated before the model sees them.",
        "int", 2000, 200_000),
    "truncation": FieldSpec(
        "Truncation style", "Which part of a long tool result to keep.", "choice",
        choices=("head_tail", "head", "tail")),
    "max_parallel_subagents": FieldSpec(
        "Parallel subagents", "Subagents that may run at the same time.", "int", 1, 6),
    "max_subagents": FieldSpec(
        "Subagents per task", "Total subagents one task may start (0 disables them).", "int", 0, 50),
    "request_concurrency": FieldSpec(
        "Request concurrency", "Model requests in flight at once.", "int", 1, 8),
    "streaming": FieldSpec("Streaming responses", "Show replies as they are generated.", "bool"),
    "temperature": FieldSpec(
        "Temperature", "Empty leaves the model default. Sent only where supported.", "optfloat", 0, 2),
    "top_p": FieldSpec("Top P", "Empty leaves the model default. Sent only where supported.", "optfloat", 0, 1),
    "auto_continue": FieldSpec(
        "Automatic continuation", "Continue a reply cut off by the output limit (up to 3 times).", "bool"),
    "interrupt_behavior": FieldSpec(
        "On interrupt", "Keep or discard the half-written reply when you stop the agent.", "choice",
        choices=("keep", "discard")),
}


class ConfigError(ValueError):
    pass


def format_value(name: str, value: Any) -> str:
    spec = AI_FIELDS[name]
    if spec.kind == "bool":
        return "ON" if value else "OFF"
    if value is None:
        return "Default"
    if spec.zero_label and value == 0:
        return spec.zero_label
    return str(value)


def parse_value(name: str, text: str) -> Any:
    """Validate user input for one AI Config field."""
    spec = AI_FIELDS[name]
    text = str(text).strip()
    if spec.kind == "bool":
        return text.lower() in ("1", "true", "on", "yes")
    if spec.kind == "choice":
        if text not in spec.choices:
            raise ConfigError(f"{spec.label}: choose one of {', '.join(spec.choices)}")
        return text
    if spec.kind == "optfloat" and text.lower() in ("", "default", "auto", "none"):
        return None
    if spec.zero_label and text.lower() in (spec.zero_label.lower(), "0"):
        return 0
    try:
        value = int(text.replace(",", "").replace("_", "")) if spec.kind == "int" else float(text)
    except ValueError:
        raise ConfigError(f"{spec.label}: enter a number") from None
    if not spec.minimum <= value <= spec.maximum:
        extra = f" or {spec.zero_label}" if spec.zero_label else ""
        raise ConfigError(f"{spec.label}: must be {spec.minimum:g} to {spec.maximum:g}{extra}")
    return value


def validate_ai(config: AIConfig) -> None:
    if config.context_budget and config.max_output_tokens >= config.context_budget:
        raise ConfigError("Maximum output tokens must be smaller than the context budget.")


def load_ai(data: dict | None) -> AIConfig:
    """Build an AIConfig from stored data, dropping anything invalid."""
    config = AIConfig()
    for item in fields(AIConfig):
        if not data or item.name not in data:
            continue
        value = data[item.name]
        try:
            if value is not None:
                value = parse_value(item.name, str(value))
            elif AI_FIELDS[item.name].kind != "optfloat":
                continue
        except ConfigError:
            continue
        setattr(config, item.name, value)
    return config


PERMISSIONS = {
    "read": ("Read project files", "allow"),
    "write": ("Create files", "allow"),
    "edit": ("Edit existing files", "allow"),
    "shell": ("Run shell commands", "ask"),
    "delete": ("Delete files", "ask"),
    "external": ("Access outside the project", "ask"),
    "destructive": ("Potentially destructive commands", "ask"),
    "github_read": ("Read GitHub (issues, PRs, repos)", "allow"),
    "github_write": ("Change GitHub (create, edit, merge)", "ask"),
    "github_delete": ("Delete on GitHub", "ask"),
    "search": ("Search the web", "allow"),
    "fetch": ("Fetch web pages", "ask"),
    "local": ("Fetch local network addresses", "ask"),
}


# Never blanket-approved: they ask every time, or are denied.
ALWAYS_ASK = ("destructive", "github_delete")


def permission_choices(category: str) -> tuple:
    return ("ask", "deny") if category in ALWAYS_ASK else PERMISSION_VALUES


def load_permissions(data: dict | None) -> dict[str, str]:
    result = {name: default for name, (_, default) in PERMISSIONS.items()}
    for name, value in (data or {}).items():
        if name in result and value in permission_choices(name):
            result[name] = value
    if data and "github_delete" not in data and data.get("destructive") == "deny":
        result["github_delete"] = "deny"  # settings from before it existed: a Deny on deletes still holds
    return result


@dataclass
class Settings:
    ai: AIConfig = field(default_factory=AIConfig)
    permissions: dict[str, str] = field(default_factory=lambda: load_permissions(None))
    default_mode: str = "build"
    default_model: list | None = None  # [provider_id, model_id]
    last_model: list | None = None
    thinking: str = "auto"
    thinking_level: str = "medium"
    workspace: str = "~/Projects"
    mouse: bool = True
    show_reasoning: bool = True
    menu_key: str = "ctrl+p"
    web_search: str = "auto"
    approve_plan: bool = False  # pause after a new checklist until the user says go
    github_shell: bool = False  # shell commands may use the saved GitHub token (off: they can read it)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "Settings":
        data = data or {}
        settings = cls(ai=load_ai(data.get("ai")), permissions=load_permissions(data.get("permissions")))
        for item in fields(cls):
            if item.name in ("ai", "permissions") or item.name not in data:
                continue
            value, default = data[item.name], getattr(settings, item.name)
            if default is None or isinstance(value, type(default)):
                setattr(settings, item.name, value)
        if settings.default_mode not in DEFAULT_MODES:
            settings.default_mode = "build"
        if settings.thinking not in THINKING:
            settings.thinking = "auto"
        if settings.thinking_level == "maximum":  # the name used by earlier versions
            settings.thinking_level = "max"
        if settings.thinking_level not in LEVELS:
            settings.thinking_level = "medium"
        if settings.web_search not in WEB_SEARCH:
            settings.web_search = "auto"
        return settings
