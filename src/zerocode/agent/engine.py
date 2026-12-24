"""The loop: ask the model, run the tools it requests, feed results back, repeat."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .. import attachments
from ..config import AIConfig, Settings
from ..paths import data_dir
from ..providers import Completion, ModelInfo, ModelUnavailable, Provider, ProviderError, Registry
from ..providers.adapters import (build_messages, build_payload, rejected_parameter,
                                  thinking_capability)
from ..providers.base import sees_images
from ..providers.client import with_retries
from ..secrets import mask
from ..storage import Session, Store, StorageError
from ..tools import ToolContext, ToolError, ToolResult, github, tools_for
from ..unicode import clean, scrub
from .. import plan as plan_module
from . import context, prompts
from .permissions import Approver, PermissionRequest, Permissions

log = logging.getLogger("zerocode")

MAX_CONTINUATIONS = 3
MAX_GOAL_CONTINUATIONS = 20  # in a row, without doing anything: Goal mode must not loop on its own
MAX_PLAN_NUDGES = 2
LOOP_THRESHOLD = 3
SUBAGENT_STEPS = 25


@dataclass
class Event:
    type: str
    data: dict = field(default_factory=dict)


@dataclass
class _Run:
    session: Session
    settings: Settings
    provider: Provider
    model: ModelInfo
    ctx: ToolContext
    permissions: Permissions
    requests: asyncio.Semaphore
    subagents: asyncio.Semaphore
    thinking: str
    level: str
    mode: str
    images_refused: bool = False
    step: int = 0
    spawned: int = 0
    partial: str = ""
    reasoning: str = ""
    ratio: float = 1.0  # actual / estimated prompt tokens
    changes: dict = field(default_factory=dict)
    recent: list = field(default_factory=list)  # signatures of recent tool calls
    noticed: set = field(default_factory=set)
    plan_touched: bool = False  # the agent saved a checklist during this run
    asked: bool = False  # the request is saved in the chat
    started: float = field(default_factory=time.monotonic)
    tokens_before: tuple = (0, 0)  # the chat's totals when this run began

    @property
    def ai(self) -> AIConfig:
        return self.settings.ai

    @property
    def unattended(self) -> bool:
        """Goal mode. Switching away takes effect at once, so it can rein in a run."""
        return self.mode == "goal" and self.session.mode == "goal"

    @property
    def max_steps(self) -> int:
        return 0 if self.unattended else self.ai.max_steps


class Agent:
    def __init__(self, store: Store, registry: Registry, emit: Callable[[Event], None],
                 approve: Approver | None = None, sleep=asyncio.sleep, ask_user=None):
        self.store = store
        self.registry = registry
        self.emit = emit
        self.approve = approve
        self.sleep = sleep
        self.ask_user = ask_user  # async (question, options) -> answer or None
        self.grants: dict[str, set] = {}

    def _event(self, kind: str, **data) -> None:
        self.emit(Event(kind, data))

    def _notice(self, run: _Run, text: str, once: bool = True, transient: bool = False, **extra) -> None:
        """``transient``: a hiccup being worked around, not worth keeping on screen once it has passed."""
        if once and text in run.noticed:
            return
        run.noticed.add(text)
        self._event("notice", text=self.registry.secrets.redact(text), transient=transient, **extra)

    # -- configuration -----------------------------------------------------
    def context_budget(self, ai: AIConfig, model: ModelInfo) -> int:
        window = model.context_length
        if ai.context_budget:
            return min(ai.context_budget, window) if window else ai.context_budget
        return window or context.DEFAULT_WINDOW

    def effective_config(self, session: Session) -> list[tuple[str, str]]:
        """What would actually be sent, for troubleshooting."""
        settings = self.store.load_settings()
        ai = settings.ai
        try:
            provider, model = self.registry.resolve(session)
        except ModelUnavailable as error:
            return [("Model", str(error))]
        payload, notices = build_payload(
            provider, model, [], [{}], ai,
            session.thinking or settings.thinking, session.level or settings.thinking_level)
        sent = {k: v for k, v in payload.items() if k not in ("messages", "tools", "model")}
        rows = [
            ("Provider", f"{provider.name} ({provider.base_url})"),
            ("Model", model.id),
            ("Model context window", str(model.context_length or f"unknown (assuming {context.DEFAULT_WINDOW})")),
            ("Effective context budget", str(self.context_budget(ai, model))),
            ("Compaction", f"at {ai.compaction_threshold}%" if ai.auto_compaction else "off"),
            ("Maximum agent steps", str(ai.max_steps or "Unlimited")),
            ("Request parameters", json.dumps(sent)),
        ]
        capability = thinking_capability(provider, model)
        offered = ", ".join(capability.levels) or ("on/off" if capability.supported else "none")
        rows.append(("Thinking options", f"{offered} (from {capability.source})"))
        return rows + [("Note", note) for note in notices]

    # -- main loop ----------------------------------------------------------
    async def run(self, session: Session, text: str, files: list | None = None,
                  display: str | None = None) -> str:
        """Carry out one user request. Returns done, max_steps, error or cancelled.

        ``files`` are attachments saved in the project; ``display`` is what the
        chat shows when it differs from the text sent (the Continue button).
        """
        settings = self.store.load_settings()
        try:
            provider, model = self.registry.resolve(session)
        except ModelUnavailable as error:
            self._event("error", text=str(error))
            self._event("done", status="error", changes=[], steps=0, resumable=False)
            return "error"
        root = Path(session.workdir)
        if not root.is_dir():
            self._event("error", text=f"The project folder no longer exists: {root}")
            self._event("done", status="error", changes=[], steps=0, resumable=False)
            return "error"
        mode = session.mode
        run = _Run(
            session=session, settings=settings, provider=provider, model=model, mode=mode,
            ctx=ToolContext(root, data_dir(), settings.ai, web_search=settings.web_search,
                            tavily_key=self.registry.secrets.get("tavily"),
                            github_token=self.registry.secrets.get("github"),
                            github_shell=settings.github_shell,
                            redact=self.registry.secrets.redact,
                            transport=self.registry.client.transport, ask=self.ask_user),
            permissions=Permissions(settings.permissions, self.approve,
                                    self.grants.setdefault(session.id, set()),
                                    lambda: mode == "goal" and session.mode == "goal"),
            requests=asyncio.Semaphore(settings.ai.request_concurrency),
            subagents=asyncio.Semaphore(settings.ai.max_parallel_subagents),
            thinking=session.thinking or settings.thinking,
            level=session.level or settings.thinking_level,
        )
        run.tokens_before = (session.meta.get("tokens_in", 0), session.meta.get("tokens_out", 0))
        run.ctx.delegate = lambda agent, task: self._subagent(run, agent, task)
        run.ctx.get_plan = lambda: self.plan_of(session)
        run.ctx.set_plan = lambda items: self._set_plan(run, items)
        run.ctx.approve_plan = settings.approve_plan and mode != "goal"

        status = "error"
        try:
            text = self.registry.secrets.redact_saved(text)
            display = self.registry.secrets.redact_saved(display) if display else display
            if session.title == "New chat":
                session.title = " ".join(text.split())[:60] or "New chat"
            session.meta["steps"] = 0
            session.meta["status"] = "running"  # stays if the app is killed mid-run
            self.store.save_session(session)
            data = {"role": "user", "content": text, "mode": mode}
            if files:
                data["attachments"] = files
            if display:
                data["display"] = display
            self.store.add_message(session.id, "user", data)
            run.asked = True
            self._event("user_message", text=display or text, files=[f["name"] for f in files or []],
                        continued=display is not None)
            settings.last_model = [provider.id, model.id]
            self.store.save_settings(settings)
            status = await self._loop(run)
        except asyncio.CancelledError:
            status = "cancelled"
            self._save_partial(run)
            raise
        except ProviderError as error:
            self._save_partial(run)
            self._event("error", text=self.registry.secrets.redact(error.message))
        except StorageError as error:
            self._event("error", text=str(error))
        except Exception as error:  # the app must survive any bug in a run
            self._event("error", text=self.registry.secrets.redact(
                f"Unexpected error: {type(error).__name__}: {error}"))
            self._event("log", error=error)
        finally:
            self._finish(run, status)
        return status

    @staticmethod
    def plan_of(session: Session) -> list[dict]:
        """The checklist of a chat, tolerating anything odd in stored data."""
        raw = session.meta.get("plan")
        if not isinstance(raw, list):
            return []
        try:
            return plan_module.validate(raw)[0]
        except plan_module.PlanError:
            return []

    def _set_plan(self, run: _Run, items: list[dict]) -> None:
        before = self.plan_of(run.session)
        if items:
            run.session.meta["plan"] = items
        else:
            run.session.meta.pop("plan", None)
        self.store.save_session(run.session)
        run.plan_touched = True
        was_open, is_open = bool(plan_module.open_items(before)), bool(plan_module.open_items(items))
        self._event("plan", plan=items, fresh=is_open and not was_open,
                    finished=was_open and not is_open and bool(items))

    def _finish(self, run: _Run, status: str) -> None:
        changes = list(run.changes.values())
        try:
            run.session.meta["steps"] = run.step
            run.session.meta["status"] = status
            self.store.save_session(run.session)
            if changes or status in ("cancelled", "max_steps"):
                self.store.add_message(run.session.id, "notice", {"status": status, "changes": changes,
                                                                  "steps": run.step})
        except StorageError as error:
            self._event("error", text=str(error))
        turn = self._turn_record(run, status)
        if run.asked:
            try:  # for the chat view only: it is never part of what the model is sent
                self.store.add_message(run.session.id, "turn", turn)
            except StorageError as error:
                log.warning("could not save the turn summary: %s", error)
        self._event("done", status=status, changes=changes, steps=run.step, turn=turn)

    def _turn_record(self, run: _Run, status: str) -> dict:
        meta = run.session.meta
        before_in, before_out = run.tokens_before
        return {"status": status, "seconds": round(time.monotonic() - run.started, 1), "model": run.model.id,
                "tokens_in": meta.get("tokens_in", 0) - before_in,
                "tokens_out": meta.get("tokens_out", 0) - before_out,
                "estimated": bool(meta.get("estimated")),
                # Finished with the checklist this run worked on still open: offer Continue.
                "plan_open": bool(status == "done" and run.plan_touched and not run.unattended
                                  and plan_module.open_items(self.plan_of(run.session)))}

    def _save_partial(self, run: _Run) -> None:
        if not run.partial or run.ai.interrupt_behavior == "discard":
            run.partial = ""
            return
        content = run.partial + "\n\n*(interrupted)*"
        run.partial = ""
        try:
            self.store.add_message(run.session.id, "assistant", {"role": "assistant", "content": content})
        except StorageError:
            pass

    async def _loop(self, run: _Run) -> str:
        tools = tools_for(run.mode)
        continuations = 0
        empty = 0  # cut-off replies in a row that had no text at all
        nudges = 0
        while True:
            limit = run.max_steps
            if limit and run.step >= limit:
                return "max_steps"
            run.step += 1
            last = bool(limit) and limit > 1 and run.step == limit
            self._event("step", step=run.step, limit=limit)

            completion = await self._next_completion(run, tools, last)
            calls = completion.tool_calls
            data = {"role": "assistant", "content": completion.content,
                    "reasoning": completion.reasoning,
                    "source": {"provider": run.provider.id, "model": run.model.id}}
            if calls:
                data["tool_calls"] = [c.to_dict() for c in calls]
            if completion.reasoning_details:
                data["reasoning_details"] = completion.reasoning_details
            self.store.add_message(run.session.id, "assistant", data)
            run.partial = ""
            self._event("assistant_message", content=completion.content, reasoning=completion.reasoning)

            if calls:
                empty = 0
                if run.unattended:
                    continuations = 0
                await self._run_tools(run, tools, calls, refuse=last)
                if last:
                    return "max_steps"
                continue
            if completion.finish_reason == "length":
                empty = 0 if completion.content.strip() else empty + 1
                allowed = MAX_GOAL_CONTINUATIONS if run.unattended else MAX_CONTINUATIONS
                if (run.unattended or run.ai.auto_continue) and continuations < allowed \
                        and empty < MAX_CONTINUATIONS:
                    continuations += 1
                    self._notice(run, "Reply reached the output limit; continuing.", once=False, transient=True,
                                 joins=True)  # the next text carries on the same answer
                    self.store.add_message(run.session.id, "user", {
                        "role": "user", "hidden": True,
                        "content": prompts.CUT_OFF})
                    continue
                self._notice(run, "The model used its whole output limit without writing an answer. Raise "
                                  "the maximum output tokens or lower the thinking level." if empty else
                                  "The reply was cut off by the output limit.")
            elif completion.finish_reason == "content_filter":
                self._notice(run, "The provider's content filter stopped this reply.")
            open_plan = plan_module.open_items(self.plan_of(run.session))
            # Only a checklist this run worked on holds Goal mode back; an old one left over from an
            # earlier request must not steer a new task.
            if open_plan and not last and run.unattended and run.plan_touched:
                # Goal mode: the run is not over while the checklist still has open items.
                if nudges < MAX_PLAN_NUDGES:
                    nudges += 1
                    # No item text here: it is the model's own (possibly web-derived) wording and must
                    # not be repeated with a user's authority.
                    self.store.add_message(run.session.id, "user", {
                        "role": "user", "hidden": True,
                        "content": f"The task checklist still has {len(open_plan)} open item(s). Carry on "
                                   "only with what the user asked for. If an item is already finished, check "
                                   "it and mark it done; if it was not asked for or cannot be done, mark it "
                                   "skipped and say why. Do not claim anything is done that you did not "
                                   "verify."})
                    continue
                self._notice(run, f"Goal mode stopped with {len(open_plan)} checklist item(s) still open: "
                                  + "; ".join(item["text"] for item in open_plan[:5]) + ".")
            return "max_steps" if last else "done"

    # -- model calls --------------------------------------------------------
    async def _next_completion(self, run: _Run, tools: dict, last: bool) -> Completion:
        project = self.store.project(run.session.project_id)
        system = prompts.system_prompt(run.mode, run.ctx.root, run.ctx.data_dir,
                                       project.description if project else "",
                                       custom=project.instructions if project else "",
                                       repo=github.detect_repo(run.ctx.root))
        if last:
            system += ("\n\nYou have reached the step limit. Do not call tools. Summarise what was done, "
                       "what was verified, and what remains.")
        schemas = [tool.schema() for tool in tools.values()]
        overhead = context.estimate_tokens(system) + context.estimate_tokens(schemas)
        budget = self.context_budget(run.ai, run.model)
        reserve = run.ai.max_output_tokens or min(run.model.max_output or 8192, 16384)
        room = budget - min(reserve, budget // 2)
        trigger = min(room, budget * run.ai.compaction_threshold // 100)

        summary, chat = context.active_messages(self.store.messages(run.session.id))
        history = context.build_history(summary, chat)
        overhead += attachments.extra_tokens(history)
        estimate = overhead + context.estimate_tokens(history)
        if run.ai.auto_compaction and estimate * run.ratio >= trigger:
            history = await self._compact(run, budget)
            estimate = overhead + context.estimate_tokens(history)
        if estimate * run.ratio > room:
            history = context.shrink_old_outputs(history)
            estimate = overhead + context.estimate_tokens(history)
        if estimate * run.ratio > room:
            history = context.cap_outputs(history, int(max(room / run.ratio - overhead, 0) * 0.6))
            estimate = overhead + context.estimate_tokens(history)

        overflowed = False
        while True:
            images = sees_images(run.model) and not run.images_refused
            documents = (run.provider.kind == "openrouter" and "file" in (run.model.inputs or [])
                         and not run.images_refused)
            sent = attachments.render(history, run.ctx.root, prompts.MODE_TAGS, images, documents)
            with_files = any(isinstance(m.get("content"), list) for m in sent)
            messages = [{"role": "system", "content": system}]
            messages += build_messages(run.provider, run.model, sent)
            kept = self.plan_of(run.session)
            if kept and "todo" in tools:
                # At the very end, not in the system prompt: the prompt stays cacheable and the item
                # texts are never given the weight of instructions.
                messages.append({"role": "user", "content": plan_module.note(kept)})
            payload, notices = build_payload(run.provider, run.model, messages, schemas,
                                             run.ai, run.thinking, run.level)
            if last:
                payload["tool_choice"] = "none"
            for note in notices:
                self._notice(run, note)
            try:
                completion = await self._call(run, payload, self._on_delta(run), with_files)
            except ProviderError as error:
                if with_files and error.kind in ("bad_request", "context_overflow", "not_found"):
                    # Otherwise the same file would break every later request.
                    run.images_refused = True
                    self._notice(run, "The provider rejected the attached file, so it was left out. "
                                      f"({error.message[:200]})", once=False)  # kept: the answer lacks the file
                    self._event("stream_reset")
                    run.partial = run.reasoning = ""
                    continue
                if error.kind != "context_overflow" or overflowed or not run.ai.auto_compaction:
                    raise
                overflowed = True
                self._notice(run, "The context was too large; compacting and trying again.", once=False,
                             transient=True)
                self._event("stream_reset")
                run.partial = run.reasoning = ""
                history = context.shrink_old_outputs(await self._compact(run, budget // 2), keep=1)
                estimate = overhead + context.estimate_tokens(history)
                continue
            self._record_usage(run, completion, estimate, budget)
            return completion

    def _on_delta(self, run: _Run):
        def on_delta(kind: str, text: str) -> None:
            if kind == "text":
                run.partial += text
                self._event("text_delta", text=text)
            else:
                run.reasoning += text
                self._event("reasoning_delta", text=text)
        return on_delta

    async def _call(self, run: _Run, payload: dict, on_delta=None, with_files: bool = False) -> Completion:
        """One model request: key rotation, retries and removal of rejected optional parameters."""
        client = self.registry.client
        secrets = self.registry.secrets

        def reset_stream() -> None:
            if on_delta:
                run.partial = run.reasoning = ""
                self._event("stream_reset")

        def on_rotate(old: str, new: str, error: ProviderError) -> None:
            reset_stream()
            self._notice(run, f"Key {mask(old)} could not be used ({error.kind.replace('_', ' ')}); "
                              f"switched to key {mask(new)}.", once=False, transient=True)

        async def attempt():
            async def send(key: str):
                async with run.requests:
                    return await client.chat(run.provider, key, payload, run.ai.request_timeout, on_delta)

            return await self.registry.with_key(run.provider.id, send, on_rotate)

        def on_retry(number: int, delay: float, error: ProviderError):
            reset_stream()
            self._event("retry", attempt=number, limit=0 if run.unattended else run.ai.retry_limit,
                        delay=delay, text=secrets.redact(error.message))

        def keep_trying(error: ProviderError) -> bool:
            """Goal mode retries everything that a later attempt is not certain to repeat."""
            if not run.unattended:  # switched away mid-run: the normal limit applies
                return False
            if error.kind == "context_overflow":
                return False  # handled by compaction
            if error.kind == "bad_request":
                return not with_files and not rejected_parameter(payload, error.message)
            return True

        while True:
            try:
                return await with_retries(attempt, run.ai.retry_limit, run.ai.retry_backoff,
                                          on_retry, self.sleep, keep_trying)
            except ProviderError as error:
                name = rejected_parameter(payload, error.message) if error.kind == "bad_request" else None
                if not name:
                    raise
                del payload[name]
                self._notice(run, f"The provider rejected “{name}”; retrying without it.", transient=True)

    def _record_usage(self, run: _Run, completion: Completion, estimate: int, budget: int) -> None:
        usage = completion.usage or {}
        prompt = usage.get("prompt_tokens") or int(estimate * run.ratio)
        output = usage.get("completion_tokens") or context.estimate_tokens(
            completion.content + completion.reasoning)
        if usage.get("prompt_tokens"):
            run.ratio = min(max(usage["prompt_tokens"] / max(estimate, 1), 0.5), 2.0)
        meta = run.session.meta
        meta["tokens_in"] = meta.get("tokens_in", 0) + prompt
        meta["tokens_out"] = meta.get("tokens_out", 0) + output
        meta["context_tokens"] = prompt
        meta["context_budget"] = budget
        meta["estimated"] = not usage.get("prompt_tokens")
        self.store.save_session(run.session)
        self._event("usage", **{k: meta[k] for k in
                                ("tokens_in", "tokens_out", "context_tokens", "context_budget", "estimated")})

    async def _compact(self, run: _Run, budget: int) -> list[dict]:
        summary, chat = context.active_messages(self.store.messages(run.session.id))
        cut = context.split_point(chat, budget // 4)
        if not cut:
            return context.build_history(summary, chat)
        old, keep = chat[:cut], chat[cut:]
        self._event("compaction", state="start")
        request = [{"role": "system", "content": prompts.SUMMARISE},
                   {"role": "user", "content": context.transcript(summary, old, budget * 2)}]
        payload, _ = build_payload(run.provider, run.model, request, [], run.ai)
        try:
            new_summary = (await self._call(run, payload)).content.strip()
        except ProviderError as error:
            self._notice(run, f"Could not summarise with the model ({error.kind}); kept an outline.")
            new_summary = ""
        new_summary = new_summary or context.mechanical_summary(summary, old)
        # Keep the current request verbatim if it falls inside the summarised part.
        if not any(m.kind == "user" for m in keep):
            asked = [m for m in old if m.kind == "user" and not m.data.get("hidden")]
            if asked:
                new_summary += f"\n\nCurrent request, verbatim:\n{asked[-1].data['content'][:4000]}"
        self.store.add_message(run.session.id, "summary", {"content": new_summary, "covers": old[-1].seq})
        self._event("compaction", state="done", messages=len(old))
        return context.build_history(new_summary, keep)

    # -- tools --------------------------------------------------------------
    async def _run_tools(self, run: _Run, tools: dict, calls: list, refuse: bool) -> None:
        answered: set = set()

        async def one(call):
            if refuse:
                result = ToolResult(False, "Not executed: the step limit was reached.", call.name)
            else:
                result = await self._execute(run, tools, call)
            self._store_result(run, call, result)
            answered.add(call.id)

        try:
            index = 0
            while index < len(calls):
                end = index + 1
                if calls[index].name == "delegate":  # independent and read-only: run together
                    while end < len(calls) and calls[end].name == "delegate":
                        end += 1
                await asyncio.gather(*(one(call) for call in calls[index:end]))
                index = end
        except asyncio.CancelledError:
            for call in calls:
                if call.id not in answered:
                    self._store_result(run, call, ToolResult(
                        False, "Interrupted by the user. It may have partly run.", call.name))
            raise

    async def _execute(self, run: _Run, tools: dict, call, subagent: bool = False) -> ToolResult:
        tool = tools.get(call.name)
        if tool is None:
            why = "is not available in Ask mode" if run.mode == "ask" else "does not exist"
            return ToolResult(False, f"Tool “{call.name}” {why}.", call.name)
        try:
            args = json.loads(call.arguments or "{}")
        except ValueError as error:
            return ToolResult(False, f"Arguments were not valid JSON ({error}). If the reply was cut off, "
                                     "send the call again in smaller pieces.", call.name)
        title = call.name
        try:
            args = tool.validate(args)
            title = self.registry.secrets.redact(tool.summary(args))
            self._event("tool_start", id=call.id, name=call.name, title=title, subagent=subagent)
            signature = (call.name, json.dumps(args, sort_keys=True))
            repeating = False
            if not subagent:
                run.recent = (run.recent + [signature])[-LOOP_THRESHOLD:]
                repeating = run.recent.count(signature) >= LOOP_THRESHOLD
                if repeating and not run.unattended:
                    allowed, _ = await run.permissions.ask(PermissionRequest(
                        title, [("Possible loop", f"The same call was made {LOOP_THRESHOLD} times in a row")],
                        can_remember=False), [])
                    if not allowed:
                        return ToolResult(False, "Stopped: this identical call keeps repeating. "
                                                 "Try a different approach.", title)
                    run.recent.clear()
            needs = tool.needs(args, run.ctx)
            preview = ""
            if any(run.permissions.policy.get(c) == "ask" for c, _ in needs):
                try:
                    preview = tool.preview(args, run.ctx)
                except ToolError:
                    # For outside files the error ("matches 2 places") reveals content,
                    # so it may only be reported once access has been approved.
                    if not any(c == "external" for c, _ in needs):
                        raise
            allowed, reason = await run.permissions.authorize(
                title, [(c, self.registry.secrets.redact(d)) for c, d in needs],
                self.registry.secrets.redact(preview))
            if not allowed:
                return ToolResult(False, f"Permission denied: {reason}", title)
            result = await tool.run(args, run.ctx)
            if repeating and run.unattended:  # nobody to ask: tell the model instead
                result.output += ("\n\n[Note: this exact call has now been made several times. "
                                  "If it is not making progress, try a different approach.]")
            return result
        except ToolError as error:
            return ToolResult(False, str(error), title)
        except OSError as error:
            return ToolResult(False, f"{error.strerror or error}", title)
        except Exception as error:
            self._event("log", error=error)
            return ToolResult(False, f"The tool failed: {type(error).__name__}: {error}", title)

    def _store_result(self, run: _Run, call, result: ToolResult) -> None:
        def redact(text: str) -> str:
            return clean(self.registry.secrets.redact(text))

        output = context.truncate(redact(result.output), run.ai.max_tool_output, run.ai.truncation)
        diff = redact(result.diff)[:60_000]
        title = redact(result.title or call.name)
        for change in scrub(result.changes):
            previous = run.changes.get(change["path"])
            if previous:
                change = dict(change, added=previous["added"] + change["added"],
                              removed=previous["removed"] + change["removed"])
                if previous["action"] == "created" and change["action"] == "modified":
                    change["action"] = "created"
            run.changes[change["path"]] = change
        self.store.add_message(run.session.id, "tool", {
            "role": "tool", "tool_call_id": call.id, "name": call.name, "ok": result.ok,
            "content": output if result.ok else f"[error] {output}", "title": title, "diff": diff})
        self._event("tool_end", id=call.id, name=call.name, title=title, ok=result.ok,
                    output=output, diff=diff)

    # -- subagents ------------------------------------------------------------
    async def _subagent(self, run: _Run, kind: str, task: str) -> ToolResult:
        if run.spawned >= run.ai.max_subagents:
            raise ToolError(f"The subagent limit for this task ({run.ai.max_subagents}) was reached.")
        run.spawned += 1
        title = f"{kind}: {task[:60]}"
        async with run.subagents:
            tools = tools_for("build", subagent=True)
            schemas = [tool.schema() for tool in tools.values()]
            history: list[dict] = [{"role": "user", "content": task}]
            system = prompts.system_prompt("ask", run.ctx.root, run.ctx.data_dir, subagent=kind)
            steps = min(SUBAGENT_STEPS, run.max_steps or SUBAGENT_STEPS)
            budget = self.context_budget(run.ai, run.model)
            for step in range(1, steps + 1):
                final = step == steps and steps > 1
                if context.estimate_tokens(history) > budget // 2:
                    history = context.shrink_old_outputs(history)
                messages = [{"role": "system", "content": system}]
                messages += build_messages(run.provider, run.model, history)
                payload, _ = build_payload(run.provider, run.model, messages, schemas,
                                           run.ai, run.thinking, run.level)
                if final:
                    payload["tool_choice"] = "none"
                try:
                    completion = await self._call(run, payload)
                except ProviderError as error:
                    return ToolResult(False, f"The subagent failed: {error.message}", title)
                usage = completion.usage or {}
                meta = run.session.meta
                meta["tokens_in"] = meta.get("tokens_in", 0) + (
                    usage.get("prompt_tokens") or context.estimate_tokens(messages))
                meta["tokens_out"] = meta.get("tokens_out", 0) + (
                    usage.get("completion_tokens") or context.estimate_tokens(completion.content))
                if not completion.tool_calls or final:
                    return ToolResult(bool(completion.content),
                                      completion.content or "The subagent gave no answer.", title)
                assistant = {"role": "assistant", "content": completion.content,
                             "reasoning": completion.reasoning,
                             "reasoning_details": completion.reasoning_details,
                             "tool_calls": [c.to_dict() for c in completion.tool_calls],
                             "source": {"provider": run.provider.id, "model": run.model.id}}
                history.append(assistant)
                for call in completion.tool_calls:
                    result = await self._execute(run, tools, call, subagent=True)
                    self._event("subagent_step", agent=kind, title=result.title, ok=result.ok)
                    output = context.truncate(self.registry.secrets.redact(result.output),
                                              run.ai.max_tool_output, run.ai.truncation)
                    history.append({"role": "tool", "tool_call_id": call.id,
                                    "content": output if result.ok else f"[error] {output}"})
        return ToolResult(False, "The subagent ran out of steps.", title)
