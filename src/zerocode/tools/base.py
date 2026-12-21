"""Tool interface and structured results."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from ..config import AIConfig
from ..paths import within


class ToolError(Exception):
    """An expected failure, reported back to the model."""


@dataclass
class ToolResult:
    ok: bool
    output: str
    title: str = ""
    diff: str = ""
    changes: list = field(default_factory=list)  # {path, action, added, removed}


@dataclass
class ToolContext:
    root: Path
    data_dir: Path
    ai: AIConfig
    delegate: Callable[[str, str], Awaitable[ToolResult]] | None = None
    web_search: str = "auto"  # which search service to use
    tavily_key: str = ""
    redact: Callable[[str], str] = str  # strips saved API keys from anything sent out
    transport: object = None  # tests inject a mock HTTP transport
    github_token: str = ""  # sent only to api.github.com and gh; never shown to the model
    github_shell: bool = False  # also let shell commands use it (git push, gh)
    ask: Callable[[str, list], Awaitable[str | None]] | None = None  # the question tool's way to the user
    get_plan: Callable[[], list] | None = None  # the task checklist of this chat, kept by the app
    set_plan: Callable[[list], None] | None = None
    approve_plan: bool = False  # ask the user before starting on a new plan

    def resolve(self, raw: str) -> Path:
        """Turn a model-supplied path into an absolute one.

        ZeroCode's own data (which holds API keys) is never reachable.
        """
        if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
            raise ToolError("A non-empty path is required.")
        path = Path(os.path.expanduser(raw.strip()))
        if not path.is_absolute():
            path = self.root / path
        path = Path(os.path.normpath(path))
        if within(path, self.data_dir):
            raise ToolError("Access to ZeroCode's private data is blocked.")
        return path

    def relative(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root)) or "."
        except ValueError:
            return str(path)

    def path_needs(self, category: str, path: Path) -> list[tuple[str, str]]:
        needs = [(category, self.relative(path))]
        if not within(path, self.root):
            needs.insert(0, ("external", str(path)))
        return needs


class Tool:
    name = ""
    description = ""
    parameters: dict = {}
    required: tuple = ()
    read_only = False

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description,
            "parameters": {"type": "object", "properties": self.parameters,
                           "required": list(self.required)}}}

    def validate(self, args: dict) -> dict:
        if not isinstance(args, dict):
            raise ToolError("Arguments must be a JSON object.")
        clean = {}
        for name, spec in self.parameters.items():
            value = args.get(name)
            if value is None:
                if name in self.required:
                    raise ToolError(f"Missing required argument “{name}”.")
                continue
            kind = spec.get("type")
            if kind == "integer":
                try:
                    if isinstance(value, bool):
                        raise ValueError
                    value = int(value)
                except (TypeError, ValueError):
                    raise ToolError(f"Argument “{name}” must be an integer.") from None
            elif kind == "boolean":
                if isinstance(value, str) and value.lower() in ("true", "false"):
                    value = value.lower() == "true"
                if not isinstance(value, bool):
                    raise ToolError(f"Argument “{name}” must be true or false.")
            elif kind == "string" and not isinstance(value, str):
                raise ToolError(f"Argument “{name}” must be a string.")
            if "enum" in spec and value not in spec["enum"]:
                raise ToolError(f"Argument “{name}” must be one of: {', '.join(spec['enum'])}.")
            clean[name] = value
        return clean

    def summary(self, args: dict) -> str:
        return f"{self.name} {args.get('path') or args.get('pattern') or ''}".strip()

    def needs(self, args: dict, ctx: ToolContext) -> list[tuple[str, str]]:
        """Permission categories this call requires, with a detail for each."""
        return []

    def preview(self, args: dict, ctx: ToolContext) -> str:
        """What the user sees when asked to approve the call."""
        return ""

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        raise NotImplementedError
