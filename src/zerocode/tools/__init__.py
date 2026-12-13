"""Built-in tools. There is no plugin or MCP loading by design."""

from .base import Tool, ToolContext, ToolError, ToolResult
from .delegate import DelegateTool
from .files import EditTool, GlobTool, GrepTool, ListTool, PatchTool, ReadTool, WriteTool
from .shell import ShellTool

ALL_TOOLS: tuple = (ReadTool(), WriteTool(), EditTool(), PatchTool(), ShellTool(),
                    GlobTool(), GrepTool(), ListTool(), DelegateTool())


def tools_for(mode: str, subagent: bool = False) -> dict[str, Tool]:
    """Ask mode and subagents only ever receive read-only tools."""
    chosen = {}
    for tool in ALL_TOOLS:
        if subagent and (not tool.read_only or tool.name == "delegate"):
            continue
        if mode != "build" and not tool.read_only:
            continue
        chosen[tool.name] = tool
    return chosen


__all__ = ["ALL_TOOLS", "Tool", "ToolContext", "ToolError", "ToolResult", "tools_for"]
