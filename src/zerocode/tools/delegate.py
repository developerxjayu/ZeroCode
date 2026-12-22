"""Hand a self-contained investigation to a read-only subagent."""

from __future__ import annotations

from .base import Tool, ToolError


class DelegateTool(Tool):
    name = "delegate"
    description = ("Give a self-contained task to a read-only subagent with its own context. "
                   "'explore' investigates the codebase; 'plan' produces an implementation plan. "
                   "Several delegate calls in one reply run in parallel.")
    parameters = {"agent": {"type": "string", "enum": ["explore", "plan"]},
                  "task": {"type": "string", "description": "Everything the subagent needs to know"}}
    required = ("agent", "task")
    read_only = True

    def summary(self, args):
        return f"{args.get('agent', 'subagent')}: {args.get('task', '')[:60]}"

    async def run(self, args, ctx):
        if ctx.delegate is None:
            raise ToolError("Subagents are not available here.")
        return await ctx.delegate(args["agent"], args["task"])
