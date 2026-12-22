"""read, write, edit, patch, list, glob and grep."""

from __future__ import annotations

import asyncio
import difflib
import json
import os
import re
import sys
import time
from pathlib import Path

from ..paths import within
from ..projects import ProjectError, read_text, write_text
from .base import Tool, ToolContext, ToolError, ToolResult

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build",
             "target", ".gradle", ".pytest_cache"}
MAX_READ = 2_000_000
MAX_HITS = 200
MAX_SEARCHED = 20_000  # files one grep looks at
GREP_TIMEOUT = 20


def _read(path: Path) -> str:
    try:
        return read_text(path, MAX_READ)
    except ProjectError as error:
        raise ToolError(str(error)) from None


def _write(path: Path, content: str) -> None:
    try:
        write_text(path, content)
    except ProjectError as error:
        raise ToolError(str(error)) from None


def make_diff(before: str, after: str, name: str) -> tuple[str, int, int]:
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(),
                                      f"a/{name}", f"b/{name}", lineterm=""))
    added = sum(1 for line in lines[2:] if line.startswith("+"))
    removed = sum(1 for line in lines[2:] if line.startswith("-"))
    return "\n".join(lines), added, removed


def _changed(ctx: ToolContext, path: Path, before: str | None, after: str | None) -> tuple[str, dict]:
    name = ctx.relative(path)
    diff, added, removed = make_diff(before or "", after or "", name)
    action = "created" if before is None else "deleted" if after is None else "modified"
    return diff, {"path": name, "action": action, "added": added, "removed": removed}


class ReadTool(Tool):
    name = "read"
    description = "Read a text file. Returns numbered lines. Use offset and limit for large files."
    parameters = {"path": {"type": "string"},
                  "offset": {"type": "integer", "description": "First line, starting at 1"},
                  "limit": {"type": "integer", "description": "Number of lines (default 2000)"}}
    required = ("path",)
    read_only = True

    def needs(self, args, ctx):
        return ctx.path_needs("read", ctx.resolve(args["path"]))

    async def run(self, args, ctx):
        path = ctx.resolve(args["path"])
        if path.is_dir():
            raise ToolError("That is a folder. Use the list tool.")
        lines = _read(path).splitlines()
        start = max(args.get("offset", 1), 1)
        limit = max(args.get("limit", 2000), 1)
        chosen = lines[start - 1:start - 1 + limit]
        body = "\n".join(f"{number:>6}\t{line[:2000]}" for number, line in enumerate(chosen, start))
        if not lines:
            body = "(empty file)"
        elif start - 1 + len(chosen) < len(lines):
            body += f"\n… {len(lines) - start + 1 - len(chosen)} more lines (use offset={start + len(chosen)})"
        return ToolResult(True, body, f"read {ctx.relative(path)}")


class WriteTool(Tool):
    name = "write"
    description = "Create a file, or replace a whole file, with the given content."
    parameters = {"path": {"type": "string"}, "content": {"type": "string"}}
    required = ("path", "content")

    def needs(self, args, ctx):
        path = ctx.resolve(args["path"])
        return ctx.path_needs("edit" if path.exists() else "write", path)

    def preview(self, args, ctx):
        path = ctx.resolve(args["path"])
        before = _read(path) if path.is_file() else ""
        return make_diff(before, args["content"], ctx.relative(path))[0]

    async def run(self, args, ctx):
        path = ctx.resolve(args["path"])
        before = _read(path) if path.is_file() else None
        _write(path, args["content"])
        diff, change = _changed(ctx, path, before, args["content"])
        verb = "Created" if before is None else "Replaced"
        return ToolResult(True, f"{verb} {change['path']} ({len(args['content'])} characters).",
                          f"write {change['path']}", diff, [change])


class EditTool(Tool):
    name = "edit"
    description = ("Replace exact text in an existing file. old_string must match exactly once "
                   "(including whitespace) unless replace_all is true.")
    parameters = {"path": {"type": "string"}, "old_string": {"type": "string"},
                  "new_string": {"type": "string"}, "replace_all": {"type": "boolean"}}
    required = ("path", "old_string", "new_string")

    def needs(self, args, ctx):
        return ctx.path_needs("edit", ctx.resolve(args["path"]))

    def _apply(self, args, ctx):
        path = ctx.resolve(args["path"])
        before = _read(path)
        old, new = args["old_string"], args["new_string"]
        if "\r\n" in before:  # match Windows line endings transparently
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        if not old:
            raise ToolError("old_string must not be empty. Use write to create files.")
        if old == new:
            raise ToolError("old_string and new_string are identical.")
        count = before.count(old)
        if count == 0:
            raise ToolError("old_string was not found. Read the file and copy the text exactly.")
        if count > 1 and not args.get("replace_all"):
            raise ToolError(f"old_string matches {count} places. Add context or set replace_all.")
        return path, before, before.replace(old, new)

    def preview(self, args, ctx):
        path, before, after = self._apply(args, ctx)
        return make_diff(before, after, ctx.relative(path))[0]

    async def run(self, args, ctx):
        path, before, after = self._apply(args, ctx)
        _write(path, after)
        diff, change = _changed(ctx, path, before, after)
        return ToolResult(True, f"Edited {change['path']} (+{change['added']} -{change['removed']}).",
                          f"edit {change['path']}", diff, [change])


def parse_patch(text: str) -> list[dict]:
    """Parse a unified diff into [{old, new, hunks: [(line_hint, before, after)]}]."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    files, index = [], 0

    def name(header: str) -> str | None:
        value = header[4:].split("\t")[0].strip()
        if value == "/dev/null":
            return None
        return value[2:] if value.startswith(("a/", "b/")) else value

    def is_header(i: int) -> bool:
        return lines[i].startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ ")

    while index < len(lines):
        if not is_header(index):
            index += 1
            continue
        entry = {"old": name(lines[index]), "new": name(lines[index + 1]), "hunks": []}
        index += 2
        while index < len(lines) and lines[index].startswith("@@"):
            match = re.match(r"@@ -(\d+)", lines[index])
            hint = int(match.group(1)) if match else 0
            index += 1
            before, after = [], []
            while index < len(lines) and not lines[index].startswith("@@") and not is_header(index):
                line = lines[index]
                if line.startswith("diff --git "):
                    break
                if line.startswith("+"):
                    after.append(line[1:])
                elif line.startswith("-"):
                    before.append(line[1:])
                elif line.startswith(" ") or not line:
                    before.append(line[1:])
                    after.append(line[1:])
                elif not line.startswith("\\"):
                    raise ToolError(f"Unexpected line in patch: {line[:80]!r}")
                index += 1
            entry["hunks"].append((hint, before, after))
        if not entry["hunks"] and entry["new"] is not None:
            raise ToolError("A file in the patch has no @@ hunks.")
        files.append(entry)
    if not files:
        raise ToolError("Not a unified diff. Start each file with '--- a/path' and '+++ b/path'.")
    return files


def apply_hunks(content: str, hunks: list, name: str) -> str:
    # Convert only when every line ends in CRLF; mixed files keep their "\r"s.
    crlf = "\r\n" in content and content.count("\r\n") == content.count("\n")
    ending = "\r\n" if crlf else "\n"
    trailing = content.endswith("\n") or not content
    lines = (content.replace("\r\n", "\n") if crlf else content).split("\n")
    if content.endswith("\n") or not content:
        lines.pop()
    floor = 0
    for number, (hint, before, after) in enumerate(hunks, 1):
        if not before:
            position = min(max(hint, floor), len(lines))
        else:
            matches = []
            for normalise in (lambda s: s, str.rstrip):
                wanted = [normalise(s) for s in before]
                matches = [i for i in range(floor, len(lines) - len(before) + 1)
                           if [normalise(s) for s in lines[i:i + len(before)]] == wanted]
                if matches:
                    break
            if not matches:
                raise ToolError(f"Hunk {number} does not match {name}. Read the file again.")
            position = min(matches, key=lambda i: abs(i - (hint - 1)))
        lines[position:position + len(before)] = after
        floor = position + len(after)
    result = ending.join(lines)
    return result + ending if trailing and lines else result


class PatchTool(Tool):
    name = "patch"
    description = ("Apply a unified diff to one or more files. Use '--- /dev/null' to create a file "
                   "and '+++ /dev/null' to delete one. All files change or none do.")
    parameters = {"patch": {"type": "string"}}
    required = ("patch",)

    def summary(self, args):
        names = re.findall(r"^\+\+\+ (?:b/)?(\S+)", args.get("patch", ""), re.M)
        return f"patch {', '.join(names[:3])}".strip()

    def needs(self, args, ctx):
        needs = []
        for entry in parse_patch(args["patch"]):
            if entry["new"] is None:
                needs += ctx.path_needs("delete", ctx.resolve(entry["old"]))
                continue
            path = ctx.resolve(entry["new"])
            needs += ctx.path_needs("edit" if path.exists() else "write", path)
            if entry["old"] and entry["old"] != entry["new"]:
                needs += ctx.path_needs("delete", ctx.resolve(entry["old"]))
        return needs

    def preview(self, args, ctx):
        return args["patch"]

    async def run(self, args, ctx):
        planned: dict[Path, list] = {}  # path -> [before, after]

        def current(path: Path) -> str | None:
            if path not in planned:
                before = _read(path) if path.is_file() else None
                planned[path] = [before, before]
            return planned[path][1]

        for entry in parse_patch(args["patch"]):
            old = ctx.resolve(entry["old"]) if entry["old"] else None
            new = ctx.resolve(entry["new"]) if entry["new"] else None
            content = current(old) if old else ""
            if old and content is None:
                raise ToolError(f"{entry['old']} does not exist.")
            if new is None:
                planned[old][1] = None
                continue
            if current(new) is not None and new != old:
                raise ToolError(f"{entry['new']} already exists.")
            planned[new][1] = apply_hunks(content, entry["hunks"], entry["new"])
            if old and old != new:
                planned[old][1] = None

        changes, diffs, done = [], [], []
        try:
            for path, (before, after) in planned.items():
                if before == after:
                    continue
                if after is None:
                    path.unlink()
                else:
                    _write(path, after)
                done.append((path, before))
                diff, change = _changed(ctx, path, before, after)
                diffs.append(diff)
                changes.append(change)
        except (OSError, ToolError) as error:
            for path, before in reversed(done):  # roll back
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    _write(path, before)
            raise ToolError(f"Patch failed and was rolled back: {error}") from None
        if not changes:
            raise ToolError("The patch changes nothing.")
        summary = "\n".join(f"{c['action']} {c['path']} (+{c['added']} -{c['removed']})" for c in changes)
        return ToolResult(True, summary, self.summary(args), "\n".join(diffs), changes)


def glob_regex(pattern: str) -> re.Pattern:
    pattern = re.sub(r"(?:\*\*/){2,}", "**/", pattern)
    # Many wildcards in one name make matching backtrack for a very long time.
    if len(pattern) > 500 or pattern.count("*") > 12 or any(p.count("*") > 4 for p in pattern.split("/")):
        raise ToolError("That file pattern has too many wildcards. Use a simpler one.")
    out, index = [], 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
            continue
        if pattern.startswith("**", index):
            out.append(".*")
            index += 2
            continue
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "{" and "}" in pattern[index:]:
            end = pattern.index("}", index)
            options = pattern[index + 1:end].split(",")
            out.append("(?:" + "|".join(re.escape(o).replace(r"\*", "[^/]*") for o in options) + ")")
            index = end
        else:
            out.append(re.escape(char))
        index += 1
    return re.compile("".join(out) + r"\Z")


def walk_files(base: Path, ctx: ToolContext):
    """Files under ``base``, skipping bulky folders, private data and escaping symlinks."""
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs
                         if d not in SKIP_DIRS and not within(Path(folder) / d, ctx.data_dir))
        for name in sorted(files):
            path = Path(folder) / name
            if path.is_symlink() and (not within(path, base) or within(path, ctx.data_dir)):
                continue
            yield path


class GlobTool(Tool):
    name = "glob"
    description = "Find files by pattern, such as '**/*.py' or 'src/*.{js,ts}'. Newest first."
    parameters = {"pattern": {"type": "string"}, "path": {"type": "string"}}
    required = ("pattern",)
    read_only = True

    def needs(self, args, ctx):
        return ctx.path_needs("read", ctx.resolve(args.get("path", ".")))

    async def run(self, args, ctx):
        base = ctx.resolve(args.get("path", "."))
        if not base.is_dir():
            raise ToolError("path must be an existing folder.")
        regex = glob_regex(args["pattern"])
        by_name = "/" not in args["pattern"]

        def search():
            found, deadline = [], time.monotonic() + 20
            for path in walk_files(base, ctx):
                relative = path.relative_to(base).as_posix()
                if regex.match(path.name if by_name else relative):
                    try:
                        found.append((path.stat().st_mtime, ctx.relative(path)))
                    except OSError:
                        continue
                if time.monotonic() > deadline or len(found) >= 2000:
                    break
            return [name for _, name in sorted(found, reverse=True)]

        names = await asyncio.to_thread(search)
        body = "\n".join(names[:200]) or "No files matched."
        if len(names) > 200:
            body += f"\n… {len(names) - 200} more"
        return ToolResult(True, body, f"glob {args['pattern']} ({len(names)})")


class GrepTool(Tool):
    name = "grep"
    description = "Search file contents with a regular expression."
    parameters = {"pattern": {"type": "string"}, "path": {"type": "string"},
                  "include": {"type": "string", "description": "Only files matching this glob"},
                  "ignore_case": {"type": "boolean"}}
    required = ("pattern",)
    read_only = True

    def needs(self, args, ctx):
        return ctx.path_needs("read", ctx.resolve(args.get("path", ".")))

    async def run(self, args, ctx):
        base = ctx.resolve(args.get("path", "."))
        if not base.exists():
            raise ToolError("path does not exist.")
        try:
            re.compile(args["pattern"])  # a mistake in it is reported here, before the search starts
        except re.error as error:
            raise ToolError(f"Invalid regular expression: {error}") from None
        include = glob_regex(args["include"]) if args.get("include") else None

        def collect():
            files, deadline = [], time.monotonic() + 10
            for path in [base] if base.is_file() else walk_files(base, ctx):
                if time.monotonic() > deadline or len(files) >= MAX_SEARCHED:
                    return files, True
                if include and not (include.match(path.name) or include.match(ctx.relative(path))):
                    continue
                files.append((str(path), ctx.relative(path)))
            return files, False

        files, cut = await asyncio.to_thread(collect)
        hits, skipped, finished = await _search(
            {"pattern": args["pattern"], "ignore_case": bool(args.get("ignore_case")), "files": files,
             "limit": MAX_HITS, "max_bytes": MAX_READ})
        if not finished and not hits:
            raise ToolError(f"The search did not finish within {GREP_TIMEOUT} seconds. Use a simpler "
                            "pattern or a narrower path.")
        reasons = {"large": f"larger than {MAX_READ // 1_000_000} MB", "binary": "binary",
                   "unreadable": "unreadable"}
        missed = [f"{count} {reasons[kind]}" for kind, count in skipped.items() if count]
        if missed and base.is_file():
            raise ToolError(f"{ctx.relative(base)} was not searched: it is {missed[0].split(' ', 1)[1]}.")
        body = "\n".join(hits) or "No matches."
        if len(hits) >= MAX_HITS:
            body += f"\n… stopped at {MAX_HITS} matches; narrow the search"
        if not finished:
            body += f"\n… stopped after {GREP_TIMEOUT} seconds; there may be more matches"
        if cut:
            body += "\n… too many files; only some were searched, so narrow the path"
        if missed:
            body += "\nNot searched (files): " + ", ".join(missed) + "."
        return ToolResult(True, body, f"grep {args['pattern']} ({len(hits)})")


async def _search(job: dict) -> tuple[list[str], dict, bool]:
    """Run grep_worker; returns (hits, skipped counts, finished). Killed if it takes too long."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(Path(__file__).with_name("grep_worker.py")),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        limit=1_000_000)
    hits: list[str] = []
    skipped: dict = {}
    finished = False

    async def talk():
        nonlocal skipped, finished
        process.stdin.write(json.dumps(job).encode())
        await process.stdin.drain()
        process.stdin.close()
        while line := await process.stdout.readline():
            message = json.loads(line)
            if "hit" in message:
                hits.append(message["hit"])
            else:
                skipped, finished = message["skipped"], True

    try:
        await asyncio.wait_for(talk(), GREP_TIMEOUT)
    except asyncio.TimeoutError:
        pass
    except (OSError, ValueError) as error:
        raise ToolError(f"The search failed: {type(error).__name__}") from None
    else:
        if not finished:
            raise ToolError("The search stopped unexpectedly.")
    finally:  # also when the user stops the agent
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
    return hits, skipped, finished


class ListTool(Tool):
    name = "list"
    description = "List a folder. depth (1-4) controls how far to recurse."
    parameters = {"path": {"type": "string"}, "depth": {"type": "integer"}}
    read_only = True

    def needs(self, args, ctx):
        return ctx.path_needs("read", ctx.resolve(args.get("path", ".")))

    async def run(self, args, ctx):
        base = ctx.resolve(args.get("path", "."))
        if not base.is_dir():
            raise ToolError("That folder does not exist.")
        depth = min(max(args.get("depth", 1), 1), 4)
        return ToolResult(True, tree(base, ctx.data_dir, depth) or "(empty folder)",
                          f"list {ctx.relative(base)}")


def tree(base: Path, private: Path, depth: int, limit: int = 300) -> str:
    lines: list[str] = []

    def visit(folder: Path, level: int):
        try:
            entries = sorted(os.scandir(folder), key=lambda e: (not e.is_dir(), e.name.lower()))
        except OSError as error:
            lines.append("  " * level + f"({error.strerror})")
            return
        for entry in entries:
            if len(lines) >= limit:
                return
            if entry.name == ".git" or within(Path(entry.path), private):
                continue
            is_dir = entry.is_dir(follow_symlinks=False)
            lines.append("  " * level + entry.name + ("/" if is_dir else ""))
            if is_dir and level + 1 < depth and entry.name not in SKIP_DIRS:
                visit(Path(entry.path), level + 1)

    visit(base, 0)
    if len(lines) >= limit:
        lines.append("… (truncated)")
    return "\n".join(lines)
