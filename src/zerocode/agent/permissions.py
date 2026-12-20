"""Permission decisions, enforced by the application before any tool runs."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..config import ALWAYS_ASK, PERMISSIONS


@dataclass
class PermissionRequest:
    title: str
    reasons: list  # [(category label, detail)]
    preview: str = ""
    can_remember: bool = True


# Returns "once", "session" or "deny".
Approver = Callable[[PermissionRequest], Awaitable[str]]


class Permissions:
    def __init__(self, policy: dict, approve: Approver | None, grants: set,
                 unattended: Callable[[], bool] = lambda: False):
        self.unattended = unattended  # Goal mode: nothing is asked
        self.policy = policy
        self.approve = approve
        self.grants = grants  # categories allowed for this session
        self._lock = asyncio.Lock()  # one question on screen at a time

    async def authorize(self, title: str, needs: list, preview: str = "") -> tuple[bool, str]:
        categories = {category for category, _ in needs}
        for category in categories:
            if self.policy.get(category, "ask") == "deny":
                where = "GitHub → Permissions" if category.startswith("github") else "Settings → Permissions"
                return False, f"“{PERMISSIONS[category][0]}” is set to Deny in {where}."
        async with self._lock:
            if self.unattended():
                return True, ""
            pending = [(c, d) for c, d in needs
                       if self.policy.get(c, "ask") == "ask" and (c in ALWAYS_ASK or c not in self.grants)]
            if not pending:
                return True, ""
            reasons = list(dict.fromkeys((PERMISSIONS[c][0], d) for c, d in pending))
            return await self.ask(PermissionRequest(
                title, reasons, preview, all(c not in ALWAYS_ASK for c, _ in pending)),
                [c for c, _ in pending])

    async def ask(self, request: PermissionRequest, categories: list) -> tuple[bool, str]:
        if self.approve is None:
            return False, "Approval is required and nobody is available to give it."
        decision = await self.approve(request)
        if decision == "session" and request.can_remember:
            self.grants.update(categories)
            return True, ""
        if decision in ("once", "session"):
            return True, ""
        return False, "The user denied this action."
