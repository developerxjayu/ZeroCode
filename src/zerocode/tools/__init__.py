"""Built-in tools. There is no plugin or MCP loading by design."""

from .base import Tool, ToolContext, ToolError, ToolResult
from .delegate import DelegateTool
from .github import GhTool, GithubApiTool, GithubGetTool
from .question import QuestionTool
from .files import EditTool, GlobTool, GrepTool, ListTool, PatchTool, ReadTool, WriteTool
from .shell import ShellTool
from .todo import TodoTool
from .web import WebFetchTool, WebSearchTool

ALL_TOOLS: tuple = (ReadTool(), WriteTool(), EditTool(), PatchTool(), ShellTool(),
                    GlobTool(), GrepTool(), ListTool(), DelegateTool(),
                    WebSearchTool(), WebFetchTool(), QuestionTool(), TodoTool(),
                    GithubGetTool(), GithubApiTool(), GhTool())


def tools_for(mode: str, subagent: bool = False) -> dict[str, Tool]:
    """Ask mode and subagents only ever receive read-only tools."""
    chosen = {}
    for tool in ALL_TOOLS:
        # Subagents study the project itself: no nesting and no web access.
        if subagent and (not tool.read_only or tool.name in ("delegate", "web_search", "web_fetch",
                                                              "question", "github_get", "todo")):
            continue
        if mode == "goal" and tool.name == "question":
            continue  # Goal mode never waits for the user
        if mode == "ask" and not tool.read_only:
            continue
        chosen[tool.name] = tool
    return chosen


__all__ = ["ALL_TOOLS", "Tool", "ToolContext", "ToolError", "ToolResult", "tools_for"]
