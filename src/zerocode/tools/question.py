"""Let the agent ask the user a question, with options and a typed answer."""

from __future__ import annotations

from .base import Tool, ToolError, ToolResult

MAX_OPTIONS = 8
MAX_QUESTION = 600
MAX_OPTION = 120
MAX_ANSWER = 4000


class QuestionTool(Tool):
    name = "question"
    description = (
        "Ask the user a question when a decision truly depends on them (a choice between approaches, a "
        "missing requirement). Give 2 to 5 short options, the one you recommend first; the user can "
        "also type their own answer. Do not ask what you can find out with your other tools, and ask "
        "one question at a time.")
    parameters = {
        "question": {"type": "string", "description": "The question, short and specific"},
        "options": {"type": "array", "items": {"type": "string"},
                    "description": "Suggested answers (optional; the user can always type another)"},
    }
    required = ("question",)
    read_only = True  # it changes nothing, so Ask mode may use it too

    def summary(self, args):
        return f"question: {' '.join(str(args.get('question', '')).split())[:60]}"

    async def run(self, args, ctx):
        question = " ".join(str(args["question"]).split())
        if not question:
            raise ToolError("The question is empty.")
        raw = args.get("options") or []
        if not isinstance(raw, list) or not all(isinstance(o, str) for o in raw):
            raise ToolError("“options” must be a list of strings.")
        options = list(dict.fromkeys(" ".join(o.split())[:MAX_OPTION] for o in raw if o.strip()))
        if len(options) > MAX_OPTIONS:
            raise ToolError(f"Give at most {MAX_OPTIONS} options; the user can type anything else.")
        if ctx.ask is None:
            raise ToolError("Nobody is available to answer. Make a reasonable choice and say what you assumed.")
        answer = await ctx.ask(question[:MAX_QUESTION], options)
        if answer is None:
            return ToolResult(True, "The user dismissed the question without answering. Make a reasonable "
                                    "choice and say what you assumed.", self.summary(args))
        return ToolResult(True, f"The user answered: {answer[:MAX_ANSWER]}", self.summary(args))
