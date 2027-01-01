"""What the files in a mail say, for the local model that reads the conversation. Nothing here leaves the computer.

A file is read when the conversation it belongs to is read, and once: it is known by its content, whatever mail brings it
again. Only its words are kept, never the file. A child process with little priority, memory and time does the reading,
because a file from outside may be broken on purpose."""

from __future__ import annotations

import asyncio
import email
import email.policy
import hashlib
import io
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sentient.files.extract import IMAGE_SUFFIXES
from sentient.files.local import OFFICE
from sentient.outgoing.secret_text import mask
from sentient.worklog.readers import Unavailable

if TYPE_CHECKING:
    from sentient.signals.readers import Conversation

log = logging.getLogger(__name__)

MAX_MAIL, MAX_FILE = 15_000_000, 8_000_000
FILES_PER_DAY, FILES_PER_MAIL = 40, 5
FILE_S, MEMORY = 45, 2_000_000_000
MIN_WIDTH, MIN_HEIGHT, MAX_PIXELS = 400, 150, 40_000_000  # smaller pictures are logos and icons
KEPT_CHARS, SHOWN_CHARS = 4000, 1200
KINDS = {".pdf", ".docx", ".txt", ".csv", ".md", *OFFICE, *IMAGE_SUFFIXES}


async def attach(app: Any, c: Conversation, now: datetime, most: int = SHOWN_CHARS) -> None:
    """Put the words of a conversation's files beside its messages, the newest first, as far as the day's number goes."""
    left = most
    for m in reversed(c.messages):
        if not m.place or left <= 0:
            continue
        if await app.store.fetchone("SELECT 1 FROM signal_mail_files WHERE mail = ? AND hash = ''", (m.id,)) is None:
            try:
                await _read_mail(app, m, now)
            except Unavailable as exc:  # the mail itself is read all the same; its files are tried again with its next version
                log.info("the files of a mail could not be fetched: %s", exc)
                await app.signals.count("files_unfetched", 1, now)
        for r in await app.store.fetchall(
                "SELECT l.name, f.text FROM signal_mail_files l JOIN signal_files f ON f.hash = l.hash WHERE l.mail = ? AND f.text != ''", (m.id,)):
            text = r["text"][:left]
            m.attached.append((r["name"], text))
            left -= len(text)
            if left <= 0:
                break


async def _read_mail(app: Any, m: Any, now: datetime) -> None:
    store, count, stamp = app.store, app.signals.count, now.isoformat()
    raw = await asyncio.to_thread(app.signals.whole_mail, m, MAX_MAIL)
    if raw is None:
        await count("files_skipped:big_mail", 1, now)
    complete = True
    for name, data in await asyncio.to_thread(files_of, raw) if raw else []:
        key = hashlib.sha256(data).hexdigest()
        if await store.fetchone("SELECT 1 FROM signal_files WHERE hash = ?", (key,)):
            await count("files_known", 1, now)
        else:
            why, text, took = await asyncio.to_thread(unwanted, name, data), "", 0
            if not why:
                if await app.signals._used("files_read", now) >= FILES_PER_DAY:
                    await count("files_skipped:day_is_full", 1, now)
                    complete = False
                    break
                begun = time.monotonic()
                text, why = await asyncio.to_thread(words, name, data)
                took = round(1000 * (time.monotonic() - begun))
                await count("files_read", 1, now)
                await count("ms:files", took, now)
            if why:
                await count(f"files_skipped:{why}", 1, now)
            await store.execute("INSERT OR IGNORE INTO signal_files(hash, kind, size, why, text, ms, at) VALUES(?,?,?,?,?,?,?)",
                                (key, Path(name).suffix.lower()[:10], len(data), why, mask(text).strip()[:KEPT_CHARS], took, stamp))
        await store.execute("INSERT OR IGNORE INTO signal_mail_files(mail, hash, name, at) VALUES(?,?,?,?)", (m.id, key, mask(name)[:80], stamp))
    if complete:  # looked through, also when there was nothing in it
        await store.execute("INSERT OR IGNORE INTO signal_mail_files(mail, hash, name, at) VALUES(?,'','',?)", (m.id, stamp))


def files_of(raw: bytes) -> list[tuple[str, bytes]]:
    """Name and content of each file in a mail, pictures inside the text too."""
    out: list[tuple[str, bytes]] = []
    for part in email.message_from_bytes(raw, policy=email.policy.default).walk():
        try:
            kind, name = part.get_content_type(), part.get_filename() or ""
            if part.is_multipart() or (not name and part.get_content_maintype() != "image"):
                continue
            data = part.get_payload(decode=True)
        except Exception:  # one broken part must not lose the others
            continue
        if data:
            out.append((Path(name).name or f"picture.{kind.split('/')[1]}", data))
    return out


def unwanted(name: str, data: bytes) -> str:
    """Why a file isn't read; "" when it is."""
    kind = Path(name).suffix.lower()
    if kind not in KINDS:
        return "kind"
    if len(data) > MAX_FILE:
        return "big"
    if kind in IMAGE_SUFFIXES:
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as picture:  # reads only the header
                width, height = picture.size
        except Exception:
            return "broken"
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            return "logo"
        if width * height > MAX_PIXELS:
            return "big"
    return ""


def words(name: str, data: bytes, most: int = 20_000, seconds: int = 0) -> tuple[str, str]:
    """``(text, why there is none)``, at most ``most`` characters. Everything the child starts and writes is gone afterwards."""
    seconds = seconds or FILE_S
    with tempfile.TemporaryDirectory(prefix="sentient-file-") as folder:
        path = Path(folder) / f"file{Path(name).suffix.lower()}"
        path.write_bytes(data)
        child = subprocess.Popen(
            [sys.executable, "-m", "sentient.files.local", str(path), str(seconds), str(MEMORY), str(most)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, start_new_session=True, env={**os.environ, "TMPDIR": folder})
        try:
            said = child.communicate(timeout=seconds)[0]
        except subprocess.TimeoutExpired:
            return "", "slow"
        finally:
            if child.poll() is None:
                _stop(child)
        return (said.decode("utf-8", errors="replace"), "") if child.returncode == 0 else ("", "unreadable")


def _stop(child: subprocess.Popen) -> None:
    """The child and the programs it started."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (AttributeError, ProcessLookupError, PermissionError):  # Windows has no groups
        child.kill()
    child.wait()
