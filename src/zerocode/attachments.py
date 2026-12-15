"""Files the user attaches to a message.

A picked file is copied into the project's ``attachments`` folder. Images (and,
where the provider reads them, PDFs) are sent with the message; small text files
are quoted in it; anything else is only named, for the agent to open with tools.
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import io
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

from .paths import data_dir, within

FOLDER = "attachments"
MAX_IMAGE = 8 * 1024 * 1024
MAX_FILE = 25 * 1024 * 1024
MAX_INLINE_TEXT = 30_000
MAX_SENT_FILES = 4  # only the newest images/PDFs are re-sent with history
IMAGE_TOKENS = 1200  # rough cost of one image in the context estimate
PICKER = "termux-storage-get"

_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "image", "image/png", "png"),
    (b"\xff\xd8\xff", "image", "image/jpeg", "jpg"),
    (b"GIF87a", "image", "image/gif", "gif"),
    (b"GIF89a", "image", "image/gif", "gif"),
    (b"%PDF-", "pdf", "application/pdf", "pdf"),
)


class AttachError(Exception):
    pass


def sniff(data: bytes) -> tuple[str, str, str]:
    """(kind, MIME type, extension) judged by content: the picker gives no name."""
    for magic, kind, mime, ext in _MAGIC:
        if data.startswith(magic):
            return kind, mime, ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image", "image/webp", "webp"
    if data.startswith(b"PK\x03\x04"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
        except (zipfile.BadZipFile, OSError, ValueError):
            names = []
        for folder, ext in (("word/", "docx"), ("xl/", "xlsx"), ("ppt/", "pptx")):
            if any(n.startswith(folder) for n in names):
                return "file", "application/octet-stream", ext
        return "file", "application/zip", "zip"
    if b"\x00" not in data:
        try:
            data.decode("utf-8")
            return "text", "text/plain", "txt"
        except UnicodeDecodeError:
            pass
    return "file", "application/octet-stream", "bin"


def describe_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    return f"{max(size // 1024, 1)} KB"


def save(root: Path, source: Path, name: str = "", redact=str) -> dict:
    """Copy ``source`` into the project and describe it."""
    source = Path(source)
    if within(source, data_dir()) and not within(source, data_dir() / "tmp"):
        raise AttachError("ZeroCode's private data cannot be attached.")
    try:
        if not source.is_file():
            raise AttachError(f"Not a file: {source}")
        if source.stat().st_size > MAX_FILE:
            raise AttachError(f"That file is larger than {describe_size(MAX_FILE)}.")
        data = source.read_bytes()
    except OSError as error:
        raise AttachError(f"Cannot read the file: {error.strerror or error}") from None
    if not data:
        raise AttachError("That file is empty.")
    kind, mime, ext = sniff(data)
    if kind == "image" and len(data) > MAX_IMAGE:
        raise AttachError(f"Images may be up to {describe_size(MAX_IMAGE)}; this one is "
                          f"{describe_size(len(data))}.")
    folder = Path(root) / FOLDER
    try:
        folder.mkdir(exist_ok=True)
        if not within(folder, root) or within(folder, data_dir()):
            raise AttachError(f"“{FOLDER}” points outside the project.")
        wanted = Path(name).name if name else ""
        if wanted in ("", ".", ".."):
            stem = {"image": "image", "pdf": "document"}.get(kind, "file")
            wanted = f"{stem}-{datetime.datetime.now():%Y%m%d-%H%M%S}.{ext}"
        target = folder / wanted
        number = 1
        while True:
            try:  # "x" never overwrites, and does not follow an existing link
                with open(target, "xb") as handle:
                    handle.write(data)
                break
            except FileExistsError:
                number += 1
                target = folder / f"{Path(wanted).stem}-{number}{Path(wanted).suffix}"
    except OSError as error:
        raise AttachError(f"Cannot save the file: {error.strerror or error}") from None
    found = {"path": f"{FOLDER}/{target.name}", "name": target.name, "kind": kind,
             "mime": mime, "size": len(data)}
    if kind == "text":
        text = data.decode("utf-8")
        if len(text) <= MAX_INLINE_TEXT:
            found["text"] = redact(text)
    return found


def picker_available() -> bool:
    return shutil.which(PICKER) is not None


async def pick(timeout: float = 300.0, settle: float = 2.0, poll: float = 0.3) -> Path:
    """Open Android's file picker and wait for the chosen file.

    ``termux-storage-get`` returns as soon as the picker is open and writes the
    file later, so the destination is watched until it stops growing. Nothing is
    reported if the picker is closed, so the caller must allow cancelling.
    Returns a temporary file the caller removes.
    """
    program = shutil.which(PICKER)
    if not program:
        raise AttachError("The picker needs the Termux:API app and `pkg install termux-api`.")
    folder = data_dir() / "tmp"
    folder.mkdir(mode=0o700, exist_ok=True)
    for stale in folder.glob("pick-*"):  # chosen after an earlier wait was cancelled
        stale.unlink(missing_ok=True)
    handle, name = tempfile.mkstemp(dir=folder, prefix="pick-")
    os.close(handle)
    target = Path(name)
    target.unlink()  # its reappearance shows that a file was chosen
    done = False
    try:
        try:
            process = await asyncio.create_subprocess_exec(
                program, str(target), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        except OSError as error:
            raise AttachError(f"Could not start the picker: {error.strerror}") from None
        try:
            output, _ = await asyncio.wait_for(process.communicate(), 20)
        except asyncio.TimeoutError:
            process.kill()
            raise AttachError("Termux:API did not answer. Install the Termux:API app from the same "
                              "source as Termux, and open it once.") from None
        message = output.decode("utf-8", "replace").strip()
        if process.returncode or "ERROR" in message:
            raise AttachError(f"The picker failed: {message[:200] or process.returncode}")
        loop = asyncio.get_running_loop()
        deadline, size, since = loop.time() + timeout, -1, 0.0
        while True:
            await asyncio.sleep(poll)
            now = loop.time()
            current = target.stat().st_size if target.exists() else -1
            if current != size:
                size, since = current, now
            elif current > 0 and now - since >= settle:
                done = True
                return target
            elif current == 0 and now - since >= max(settle * 8, 15):
                raise AttachError("The chosen file is empty.")
            if current > MAX_FILE:
                raise AttachError(f"That file is larger than {describe_size(MAX_FILE)}.")
            if current < 0 and now > deadline:
                raise AttachError("No file was chosen.")
    finally:
        if not done:
            target.unlink(missing_ok=True)


def _data_url(root: Path, item: dict) -> str | None:
    """The attached file as a data URL, if it is still what was attached."""
    path = Path(root) / item.get("path", "")
    # The project can change after attaching: never follow a link out of it,
    # and only send bytes that still look like the kind of file attached.
    if not within(path, root) or within(path, data_dir()):
        return None
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    kind, mime, _ = sniff(data)
    if kind != item.get("kind") or (kind == "image" and len(data) > MAX_IMAGE):
        return None
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def sendable(item: dict, images: bool, documents: bool) -> bool:
    return (item.get("kind") == "image" and images) or (item.get("kind") == "pdf" and documents)


def render(history: list[dict], root: Path, tags: dict, images: bool, documents: bool) -> list[dict]:
    """Turn stored user messages into what the model is sent.

    Adds the mode line and the attachments. Only the newest few files are sent
    as data; the others are just named.
    """
    embed = [(i, n) for i, message in enumerate(history) if message.get("role") == "user"
             for n, item in enumerate(message.get("attachments") or [])
             if sendable(item, images, documents)][-MAX_SENT_FILES:]
    result = []
    for index, message in enumerate(history):
        tag = tags.get(message.get("mode"))
        attached = message.get("attachments") or []
        if message.get("role") != "user" or not (tag or attached):
            result.append(message)
            continue
        text = message.get("content") or ""
        parts = []
        for number, item in enumerate(attached):
            label = f"[Attached {item.get('kind', 'file')}: {item.get('path')} ({describe_size(item.get('size', 0))})"
            url = _data_url(root, item) if (index, number) in embed else None
            if url and item["kind"] == "image":
                text += f"\n\n{label}, shown below]"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            elif url:
                text += f"\n\n{label}, included below]"
                parts.append({"type": "file", "file": {"filename": item.get("name", "document.pdf"),
                                                       "file_data": url}})
            elif "text" in item:
                text += (f"\n\n{label}. Its content follows]\n<attached_file>\n{item['text']}\n"
                         "</attached_file>")
            elif item.get("kind") == "image" and not images:
                text += f"\n\n{label}. This model cannot see images]"
            else:
                text += f"\n\n{label}. The content is not included; open it with your tools]"
        if tag:
            text += f"\n\n{tag}"
        content = [{"type": "text", "text": text}] + parts if parts else text
        result.append({"role": "user", "content": content})
    return result


def extra_tokens(history: list[dict]) -> int:
    """What attached images add to the context estimate."""
    count = sum(1 for m in history for a in m.get("attachments") or [] if a.get("kind") in ("image", "pdf"))
    return min(count, MAX_SENT_FILES) * IMAGE_TOKENS
