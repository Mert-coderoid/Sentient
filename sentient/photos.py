"""The user's photos on this computer, found by what they show, and the way to the same question in Google Photos.

The looking is done by rclip (https://github.com/yurijmikhalevich/rclip), a program the user installs: it keeps its own index,
reads the pictures where they lie and sends nothing anywhere. It understands English only, so a question is asked in English:
in the wording the chat's model gives along, or translated on this computer. Google lets no program search a whole library, so for
Google Photos there is only the address its own app and page open; the user presses it and nobody reads what it shows."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import re
import shutil
import time
from contextlib import suppress
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from PIL import Image, ImageOps

from sentient import paths
from sentient.documents.details import keep_out
from sentient.services import Service
from sentient.signals.judge import ModelAway, NotJudged, translate
from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool
from sentient.worklog.readers import Unavailable

log = logging.getLogger(__name__)

GOOGLE = "https://photos.google.com/search/"
SHOWN = "CREATE TABLE IF NOT EXISTS photos_shown (id TEXT PRIMARY KEY, path TEXT NOT NULL)"
SEARCH_S, INDEX_S, TRANSLATE_S = 40, 3600, 8
ASKED, ASKED_BY_DAY, MOST = 60, 3000, 12  # rclip's answers looked at: many more when only some days count
THUMB, BIG = 360, 1600
TAKEN, TAKEN_IFD = 36867, 0x8769
SAME_SHOT = 2.5  # of 255: a smaller copy of a photo stays under 2, two different ones over 5 (measured on 600 photos and a real archive)
IN_NAME = re.compile(r"(?<!\d)(20[0-4]\d)[-_]?(0[1-9]|1[0-2])[-_]?(0[1-9]|[12]\d|3[01])(?!\d)")


def plain(query: str) -> str:
    """Only words: rclip takes a path, an address, a weight or an option in the same place."""
    return " ".join(re.sub(r"[^\w\s']|_", " ", query).split())[:300]


def google_link(query: str) -> str:
    return GOOGLE + quote(plain(query), safe="")


def day_of(path: Path) -> str:
    """The day a photo was taken: as the camera wrote it, else as its name says, else when the file was last changed."""
    with suppress(Exception), Image.open(path) as im:
        said = str(im.getexif().get_ifd(TAKEN_IFD).get(TAKEN) or "")[:10].replace(":", "-")
        return date.fromisoformat(said).isoformat()
    if m := IN_NAME.search(path.name):
        with suppress(ValueError):
            return date(*map(int, m.groups())).isoformat()
    return datetime.fromtimestamp(path.stat().st_mtime, UTC).astimezone().date().isoformat()


def small(path: Path, most: int) -> bytes:
    """The picture for the screen, without the place and the other things its file holds."""
    with Image.open(path) as im:
        im.draft("RGB", (most, most))
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((most, most))
        out = io.BytesIO()
        im.save(out, "JPEG", quality=82)
    return out.getvalue()


def glance(path: Path) -> list[int]:
    """The picture as 24 by 24 dots, which is the same for a smaller or harder packed copy."""
    with Image.open(path) as im:
        im.draft("RGB", (256, 256))
        return list(ImageOps.exif_transpose(im).convert("RGB").resize((24, 24), Image.Resampling.BOX).tobytes())


class PhotoService(Service):
    name = "photos"

    def __init__(self, app: Any):
        super().__init__(app)
        self._indexing = asyncio.Lock()
        self.last: dict[str, Any] = {}

    @property
    def cfg(self) -> Any:
        return self.app.config.photos

    def roots(self) -> list[Path]:
        return [p.resolve() for f in self.cfg.folders if (p := Path(f).expanduser()).is_dir()]

    async def start(self) -> None:
        await self.app.store.db.execute(SHOWN)
        await self.app.store.db.commit()
        if self.app.registry.plugin(PhotosPlugin.id) is None:
            self.app.registry.register(PhotosPlugin())
        self.app.registry.set_hidden(PhotosPlugin.id, not (self.cfg.enabled or self.cfg.google_photos))
        if self.cfg.enabled and self.app.enable_background:
            self.run_every(self.cfg.look_minutes * 60, self._index_while_away, name="index", initial_delay=300)

    # ------------------------------------------------------------------ rclip
    async def _run(self, root: Path, *args: str, most_s: float) -> bytes:
        program = shutil.which(os.path.expanduser(self.cfg.program))
        if program is None:
            raise Unavailable("The program that looks at photos (rclip) isn't installed.")
        home = paths.home() / "photos"  # not in private/: the index and its model are large and can be made again, so no backup takes them
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        nice = [n, "-n", "19"] if args[0] == "--index-only" and (n := shutil.which("nice")) else []
        left_out = [a for p in self.cfg.leave_out for a in ("--exclude", p)]
        proc = await asyncio.create_subprocess_exec(*nice, program, *left_out, *args, cwd=root, env={**os.environ, "RCLIP_DATADIR": str(home)}, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), most_s)
        except BaseException as exc:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            if isinstance(exc, TimeoutError):
                raise Unavailable("Looking at the photos took too long.") from None
            raise
        if proc.returncode:
            raise Unavailable(f"The program that looks at photos stopped with {proc.returncode}.")
        return out

    async def _index_while_away(self) -> None:
        if self.app.signals.user_away:
            await self.index()

    async def index(self) -> dict[str, Any]:
        """Let rclip look at what is new. Pictures it knows are not opened again."""
        async with self._indexing:
            began = time.monotonic()
            for root in self.roots():
                await self._run(root, "--index-only", most_s=INDEX_S)
            self.last = {"at": datetime.now(UTC).isoformat(), "seconds": round(time.monotonic() - began, 1)}
            return self.last

    # ------------------------------------------------------------------ asking
    async def in_english(self, query: str) -> str:
        cfg = self.app.config.signals
        if cfg.translator_url:
            with suppress(TimeoutError, ModelAway, NotJudged, Unavailable):
                async with asyncio.timeout(TRANSLATE_S), httpx.AsyncClient(trust_env=False) as client:
                    return await translate(client, self.app.signals._here(cfg.translator_url), query, "English")
        return query

    async def search(self, query: str, *, english: str = "", since: str = "", until: str = "", limit: int = MOST) -> list[dict]:
        """``[{id, name, day, score}]``, the best first, each picture once however many copies of it there are."""
        words, asked = plain(query), plain(english)
        if not self.cfg.enabled or not (words or asked):
            return []
        asked = asked or plain(await self.in_english(words)) or words
        hits: list[tuple[float, Path]] = []
        for root in self.roots():
            out = await self._run(root, "--no-indexing", "--json", "--top", str(ASKED_BY_DAY if since or until else ASKED), "--", asked, most_s=SEARCH_S)
            hits += [(float(h["score"]), Path(h["filepath"])) for h in json.loads(out or b"[]")]
        found = await asyncio.to_thread(self._once, sorted((h for h in hits if h[0] >= self.cfg.least_likeness), key=lambda h: -h[0]), since, until, limit)
        if found:
            await self.app.store.db.executemany("INSERT OR IGNORE INTO photos_shown(id, path) VALUES(?,?)", [(f["id"], f.pop("path")) for f in found])
            await self.app.store.db.commit()
        return found

    def _once(self, hits: list[tuple[float, Path]], since: str, until: str, limit: int) -> list[dict]:
        out: list[dict] = []
        seen: set[bytes] = set()
        looks: list[list[int]] = []
        for score, path in hits:
            if len(out) >= limit:
                break
            try:
                if keep_out(path.name, "") or ((day := day_of(path)) < since) or (until and day > until):
                    continue
                with path.open("rb") as f:
                    same = hashlib.file_digest(f, "sha256").digest()
                if same in seen:
                    continue
                seen.add(same)
                look = glance(path)
            except (OSError, ValueError, Image.DecompressionBombError):
                continue  # moved since rclip saw it, or nothing the screen could show
            if all(sum(abs(a - b) for a, b in zip(look, other, strict=True)) / len(look) >= SAME_SHOT for other in looks):
                looks.append(look)
                out.append({"id": hashlib.sha256(str(path).encode()).hexdigest()[:24], "name": path.name, "day": day, "score": round(score, 4), "path": str(path)})
        return out

    async def picture(self, photo: str, big: bool = False) -> bytes | None:
        r = await self.app.store.fetchone("SELECT path FROM photos_shown WHERE id = ?", (photo,))
        path = Path(r["path"]) if r else None
        if path is None or path.is_symlink() or not path.is_file() or not any(path.resolve().is_relative_to(root) for root in self.roots()):
            return None
        try:
            return await asyncio.to_thread(small, path, BIG if big else THUMB)
        except (OSError, ValueError, Image.DecompressionBombError):
            return None


@tool("find_photos", risk=Risk.read, untrusted_output=False)  # only numbers and days come back, no text of anybody
async def find_photos(ctx: ToolContext, words: str, english: str = "", since: str = "", until: str = "") -> dict:
    """Find the user's photos by what they show ("a cat on a sofa", "a boat on a lake", "a dinner with friends"). `words`: what to look
    for in the user's language, short. `english`: the same in English; always give it. `since`, `until`: YYYY-MM-DD. The photos on this
    computer are shown to the user under your answer; you can't see them, so never describe them or say that they fit. `google_photos` is a
    button that opens the same search in the user's own Google Photos: Google lets nobody else look, so you never learn what it finds.
    Say in a sentence or two how many photos are shown and that the button searches Google Photos."""
    service = getattr((ctx.extra or {}).get("app"), "photos", None) if ctx.origin == "user" and ctx.channel != "mcp" else None
    if service is None:
        return {"error": "Only the user's own question in a chat may look through their photos."}
    if not plain(words):
        return {"error": "Say what the photo shows."}
    try:
        since, until = (date.fromisoformat(d).isoformat() if d else "" for d in (since, until))
    except ValueError:
        return {"error": "Days must be written like 2027-01-31."}
    out: dict[str, Any] = {"asked": plain(words), "photos": []}
    if service.cfg.google_photos:
        out["google_photos"] = google_link(words)
    if not service.cfg.enabled:
        out["off"] = "Photos on this computer are turned off in the settings."
        return out
    try:
        out["photos"] = [{k: p[k] for k in ("id", "day")} for p in await service.search(words, english=english, since=since, until=until)]
    except Unavailable as exc:
        out["unavailable"] = str(exc)
    return out


class PhotosPlugin(ToolPlugin):
    id = "photos"
    display_name = "Your photos"
    description = "Find your photos by what they show: those on this computer, and a button for the same search in Google Photos."
    category = "core"
    icon = "IconPhoto"
    selection_hint = "photos, pictures, images the user took, what a photo shows, Google Photos, fotoğraf, fotoğraflarım, resim, Fotos, Bilder"
    tools = [find_photos]
