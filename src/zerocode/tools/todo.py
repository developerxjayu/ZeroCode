"""The task checklist tool: the agent plans, ticks steps off, and the user sees it."""

from __future__ import annotations

from .. import plan as plans
from .base import Tool, ToolError, ToolResult

START = "Start"
CHANGE = "Change the plan"


def approval_text(items: list[dict]) -> str:
    lines, used = [], 0
    for number, item in enumerate(items, 1):
        line = f"{number}. {item['text']}"
        if used + len(line) > 480:
            lines.append(f"…and {len(items) - number + 1} more")
            break
        lines.append(line)
        used += len(line) + 1
    return "Start with this plan?\n" + "\n".join(lines)


class TodoTool(Tool):
    name = "todo"
    description = (
        "Keep the task checklist. For a task with three or more distinct steps, call this FIRST with the "
        "steps in order (the first in_progress, the rest pending), then call it again with the WHOLE list "
        "each time a step is finished and checked: mark it done and the next one in_progress. Keep exactly "
        "one item in_progress. Mark done only what really succeeded; use skipped (and say why in the text) "
        "for a step you decide not to do. Pass an empty list to clear it. The user sees the list, and it "
        "is kept even when the conversation is compacted. Do not use it for one or two simple steps.")
    parameters = {
        "items": {"type": "array", "description": "The whole checklist, in order",
                  "items": {"type": "object", "properties": {
                      "text": {"type": "string", "description": "One short step"},
                      "status": {"type": "string", "enum": list(plans.STATUSES)}},
                      "required": ["text", "status"]}},
    }
    required = ("items",)
    read_only = True  # it only changes ZeroCode's own notes, so Ask mode may keep one too

    def summary(self, args):
        items = args.get("items")
        if isinstance(items, list) and items:
            done = sum(isinstance(i, dict) and i.get("status") in ("done", "skipped") for i in items)
            return f"plan: {done}/{len(items)}"
        return "plan"

    async def run(self, args, ctx):
        if ctx.set_plan is None:
            raise ToolError("There is nowhere to keep a plan here.")
        try:
            items, notes = plans.validate(args.get("items"), ctx.redact)
        except plans.PlanError as error:
            raise ToolError(str(error)) from None
        before = ctx.get_plan() if ctx.get_plan else []
        ctx.set_plan(items)
        if not items:
            return ToolResult(True, "The plan was cleared.", "plan cleared")
        text = f"Plan saved: {plans.summary(items)}." + ("".join(f" {n}" for n in notes))
        # Ask when the list holds work the user has not seen: a new plan, or one whose open items
        # differ from the saved ones. Only ticking things off does not ask again.
        seen = {item["text"] for item in before}
        fresh = any(item["text"] not in seen for item in plans.open_items(items))
        if ctx.approve_plan and ctx.ask is not None and fresh:
            answer = await ctx.ask(approval_text(items), [START, CHANGE])
            if answer is None:
                text += (" The user did not approve the plan. Do not start: ask what to change, then update "
                         "the plan.")
            elif answer != START:
                if answer == CHANGE:
                    text += (" The user wants the plan changed but did not say how: ask what to change, then "
                             "update the plan before doing any work.")
                else:
                    text += (f" The user wants changes: {answer[:1000]}. Update the plan with todo, then "
                             "continue.")
            else:
                text += " The user approved the plan. Go ahead."
        return ToolResult(True, text, self.summary({"items": items}))
