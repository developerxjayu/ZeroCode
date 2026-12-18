"""The shell tool, and the classification that decides what needs approval.

The classification is a guard rail, not a sandbox: a determined command can hide
what it does. That is why shell commands ask for approval by default.
"""

from __future__ import annotations

import asyncio
import glob
import itertools
import os
import re
import shlex
import shutil
import signal

from ..paths import within
from .base import Tool, ToolContext, ToolError, ToolResult

_DELETE = re.compile(r"(?<![\w.-])(rm|rmdir|unlink|shred)(?![\w.-])|(?<!\w)-delete(?!\w)|\bgit\s+(clean|rm)\b")
_DESTRUCTIVE = [re.compile(p) for p in (
    r"(?<![\w.-])rm\b[^;&|\n]*\s(-[a-zA-Z]*[rRf][a-zA-Z]*|--recursive|--force)(?![\w-])",
    r"\bgit\s+[^;&|\n]*\b(reset\s+--hard|clean\b|branch\s+-D|checkout\s+(--\s|\.)|restore\b|stash\s+(drop|clear))",
    r"\bgit\s+[^;&|\n]*\bpush\b[^;&|\n]*(\s-f\b|--force|--delete|\s\+\S)",
    r"\bfind\b[^;&|\n]*(-delete|-exec\s+rm)",
    r"(?<![\w.-])(dd|mkfs(\.\w+)?|shred|truncate|reboot|shutdown|kill|pkill|killall|su|sudo|tsu)(?![\w.-])",
    r"\b(chmod|chown)\b[^;&|\n]*\s(-[a-zA-Z]*R|--recursive)",
    r"\b(curl|wget)\b[^\n]*\|\s*(ba|z|da)?sh\b",
    r"\b(pkg|apt|apt-get)\s+[^;&|\n]*\b(uninstall|remove|purge|autoremove)\b",
    r"\b(pip3?|npm)\s+(uninstall|publish)\b",
    r">\s*/dev/(sd|block|mmcblk)",
    r":\(\)\s*\{",
    r"\btermux-(reset|sms-send|telephony-call)\b",
)]
_SAFE_PATHS = ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr")


def _tokens(command: str) -> list[str]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>&|\n")
        lexer.whitespace = " \t\r"  # a newline ends a command, so keep it as a token
        lexer.whitespace_split = True
        lexer.commenters = ""  # "a#1" is a filename, not the start of a comment
        return list(lexer)
    except ValueError:
        return command.split()


def _outside_paths(command: str, ctx: ToolContext, depth: int = 0) -> tuple[list[str], bool]:
    """Path arguments that leave the project, and whether private data is touched."""
    outside, private = [], False
    home = os.path.expanduser("~")
    previous = ""
    tokens = _tokens(command)
    for index, token in enumerate(tokens):
        if token in ("cd", "pushd"):
            target = tokens[index + 1] if index + 1 < len(tokens) else ";"
            # No argument or "-" goes elsewhere; a variable could be anywhere.
            if target == "-" or set(target) <= set("();<>&|\n"):
                outside.append(home)
            elif "$" in target or "`" in target:
                outside.append(target)
        if depth < 3 and previous in ("-c", "-lc") and " " in token:
            more, secret = _outside_paths(token, ctx, depth + 1)
            outside += more
            private = private or secret
        previous = token
        for part in re.split(r"[=:]", token) if "://" not in token else []:
            expanded = part.replace("${HOME}", home).replace("$HOME", home).replace("$PWD", str(ctx.root))
            expanded = os.path.expanduser(expanded)
            if ctx.data_dir.name in expanded.split("/"):
                private = True
            if any(c in expanded for c in "*?["):  # a wildcard may match the private folder
                pattern = expanded if os.path.isabs(expanded) else os.path.join(ctx.root, expanded)
                matches = itertools.islice(glob.iglob(pattern, include_hidden=False), 200)
                private = private or any(within(match, ctx.data_dir) for match in matches)
            looks_like_path = expanded.startswith("/") or ".." in expanded.split("/") or "/." in expanded \
                or expanded.startswith(".")
            if not looks_like_path or expanded in _SAFE_PATHS:
                continue
            target = expanded if os.path.isabs(expanded) else os.path.join(ctx.root, expanded)
            target = os.path.normpath(target.split("*")[0] or "/")
            if within(target, ctx.data_dir):
                private = True
            elif not within(target, ctx.root) and (
                    not os.path.isabs(expanded) or os.path.exists("/" + target.split("/")[1])):
                # (the second test ignores things like awk's '/pattern/')
                # Running a system program is not "accessing files outside the project".
                prefix = os.environ.get("PREFIX", "/usr")
                if not target.startswith((f"{prefix}/bin/", "/bin/", "/usr/bin/")):
                    outside.append(target)
    return outside, private


def classify_command(command: str, ctx: ToolContext) -> list[tuple[str, str]]:
    """Permission needs for a command; raises ToolError for forbidden ones."""
    outside, private = _outside_paths(command, ctx)
    if private or "ZEROCODE_HOME" in command or ".zerocode/credentials" in command:
        raise ToolError("Commands may not access ZeroCode's private data.")
    needs = [("shell", command)]
    if _DELETE.search(command):
        needs.append(("delete", command))
    if any(pattern.search(command) for pattern in _DESTRUCTIVE):
        needs.append(("destructive", command))
    if outside:
        needs.append(("external", ", ".join(dict.fromkeys(outside))[:300]))
    return needs


class _Capture:
    """Keep the start and end of long output without holding all of it."""

    def __init__(self, limit: int):
        self.half = max(limit // 2, 1000)
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def add(self, chunk: bytes) -> None:
        room = self.half - len(self.head)
        if room > 0:
            self.head += chunk[:room]
            chunk = chunk[room:]
        self.tail += chunk
        excess = len(self.tail) - self.half
        if excess > 0:
            del self.tail[:excess]
            self.dropped += excess

    def text(self) -> str:
        middle = f"\n… {self.dropped} bytes omitted …\n" if self.dropped else ""
        if not middle:
            return (self.head + self.tail).decode("utf-8", "replace")
        return self.head.decode("utf-8", "replace") + middle + self.tail.decode("utf-8", "replace")


def _kill_group(process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class ShellTool(Tool):
    name = "shell"
    description = ("Run a non-interactive shell command in the project folder. Output combines stdout "
                   "and stderr. Background processes are stopped when the command returns.")
    parameters = {"command": {"type": "string"},
                  "timeout": {"type": "integer", "description": "Seconds (capped by settings)"}}
    required = ("command",)

    def summary(self, args):
        first = args.get("command", "").strip().splitlines()
        return f"$ {first[0][:80] if first else ''}"

    def needs(self, args, ctx):
        return classify_command(args["command"], ctx)

    def preview(self, args, ctx):
        return f"$ {args['command']}"

    async def run(self, args, ctx):
        command = args["command"].strip()
        if not command:
            raise ToolError("The command is empty.")
        timeout = ctx.ai.shell_timeout
        if args.get("timeout", 0) > 0:
            timeout = min(args["timeout"], timeout)
        env = {k: v for k, v in os.environ.items() if not k.startswith("ZEROCODE_")}
        env.update(PAGER="cat", GIT_PAGER="cat", TERM="dumb", GIT_TERMINAL_PROMPT="0")
        if ctx.github_shell and ctx.github_token:  # git push/pull and gh work as the signed-in user
            from .github import git_credentials

            env["GH_TOKEN"] = ctx.github_token
            git_credentials(env)
        shell = shutil.which("bash") or shutil.which("sh") or "/system/bin/sh"
        try:
            process = await asyncio.create_subprocess_exec(
                shell, "-c", command, cwd=ctx.root, env=env, start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
        except OSError as error:
            raise ToolError(f"Could not start the shell: {error.strerror}") from None
        capture = _Capture(ctx.ai.max_tool_output)

        async def pump():
            while chunk := await process.stdout.read(4096):
                capture.add(chunk)

        reader = asyncio.create_task(pump())
        timed_out = False
        try:
            try:
                await asyncio.wait_for(process.wait(), timeout)
            except asyncio.TimeoutError:
                timed_out = True
            # A background child may hold the pipe open; give it a moment only.
            await asyncio.wait({reader}, timeout=0.3)
        finally:
            _kill_group(process)
            if process.returncode is None:
                await process.wait()
            await asyncio.wait({reader}, timeout=1)
            reader.cancel()
        output = capture.text().rstrip() or "(no output)"
        if timed_out:
            return ToolResult(False, f"{output}\n\nTimed out after {timeout}s and was stopped.",
                              self.summary(args))
        code = process.returncode
        status = "" if code == 0 else f"\n\nExit code {code}"
        return ToolResult(code == 0, output + status, self.summary(args))
