"""The user's files that don't lie on this computer: on the phone and in Google Drive.

Each stays where it is. A new one is brought here once, read like every other document (:mod:`sentient.documents`) and taken away
again; what stays is what was learned, and a small preview of a picture. A file whose content is known already, from any place,
isn't brought at all: it is one document that lies in several places. A source that can't be reached, or that suddenly shows
nothing, makes no file "gone", and since when it wasn't seen is said with every search.

rclone (https://github.com/rclone/rclone) does the listing and the fetching. The phone's folders come from KDE Connect, and the
sign-in to Google from Sentient's own Google Drive connection, whose permission can't change or delete a file that Sentient didn't make."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from sentient import paths
from sentient.documents import survey
from sentient.files.extract import IMAGE_SUFFIXES
from sentient.integrations.base import IntegrationError, NotConnected
from sentient.integrations.google import access_token, get_client
from sentient.worklog.readers import Unavailable

log = logging.getLogger(__name__)

PHONE, DRIVE = "phone", "drive"
SOURCES = (PHONE, DRIVE)
REMOTE = "sentientdrive:"
LIST_S, FETCH_S, ROUND_S = 600, 300, 1500
BATCH, BATCH_BYTES = 25, 200_000_000  # brought here at a time, and gone again before the next ones come
BUSY = 10                             # files of a round while the user works
EMPTY = 20                            # a source that held more and shows nothing at all is broken, not empty


class Missing(Unavailable):
    """The folder isn't there."""


@dataclass(frozen=True)
class Item:
    size: int  # -1: Google's own kinds have none until they are turned into a file
    mtime_ns: int
    sha: str = ""


def source_of(path: str) -> str:
    """"" for a file on this computer."""
    head, _, rest = path.partition(":")
    return head if rest and head in SOURCES else ""


def allowed(rules: Iterable[Any], path: str) -> dict[str, bool]:
    """Reading, keeping, copying to Google and sending to a model elsewhere are four things, and none follows from another."""
    may = {"read": True, "index": True, "to_google": False, "to_claude": True}
    for rule in rules:
        where = os.path.expanduser(rule.where)
        if fnmatch(path, where) or fnmatch(path, f"{where.rstrip('/')}/*"):
            may |= {k: v for k in may if (v := getattr(rule, k)) is not None}
    return may


async def rclone(*args: str, most_s: float, env: dict[str, str] | None = None) -> bytes:
    """Raises :class:`Unavailable`; what rclone says about a mistake can name files, so it isn't passed on."""
    if (program := shutil.which("rclone")) is None:
        raise Unavailable("rclone isn't installed.")
    proc = await asyncio.create_subprocess_exec(
        program, "--config", os.devnull, "--ask-password=false", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={k: v for k, v in os.environ.items() if not k.startswith("RCLONE_")} | (env or {}))
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), most_s)
    except BaseException as exc:
        with suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        if isinstance(exc, TimeoutError):
            raise Unavailable("It took too long.") from None
        raise
    if proc.returncode:
        raise (Missing if proc.returncode == 3 else Unavailable)(f"rclone stopped with {proc.returncode}.")
    return out


class Elsewhere:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._busy = asyncio.Lock()
        self.last: dict[str, dict[str, Any]] = {}

    @property
    def cfg(self) -> Any:
        return self.app.config.documents

    @property
    def store(self) -> Any:
        return self.app.store

    def on(self) -> list[str]:
        return [s for s in SOURCES if getattr(self.cfg, s)]

    # ------------------------------------------------------------------ reaching them
    async def _said(self, *command: str) -> str:
        if (program := shutil.which(command[0])) is None:
            raise Unavailable(f"{command[0]} isn't installed.")
        proc = await asyncio.create_subprocess_exec(program, *command[1:], stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise Unavailable("It took too long.") from None
        if proc.returncode:
            raise Unavailable(f"{command[0]} stopped with {proc.returncode}.")
        return out.decode("utf-8", "replace").strip()

    async def _phone(self) -> str:
        device = self.app.config.handset.device
        if not device or device not in (await self._said("kdeconnect-cli", "-a", "--id-only")).split():
            raise Unavailable("The phone isn't in reach.")
        await self._said("kdeconnect-cli", "-d", device, "--mount")
        mounted = Path(await self._said("kdeconnect-cli", "-d", device, "--get-mount-point") or "/nowhere")
        store = mounted / "storage/emulated/0"
        for _ in range(20):
            if await asyncio.to_thread(store.is_dir):
                return str(store)
            await asyncio.sleep(0.5)
        raise Unavailable("The phone doesn't let its files be read.")

    async def drive_env(self) -> dict[str, str]:
        """Sentient's own sign-in, lent to one run of rclone. Nothing of it is written to a file."""
        mgr = self.app.integrations
        try:
            token = await access_token(mgr, "gdrive")
            rec = await mgr.get_credentials("gdrive") or {}
        except (NotConnected, IntegrationError) as exc:
            raise Unavailable("Google Drive isn't connected." if isinstance(exc, NotConnected) else str(exc)) from None
        client, name = get_client() or {}, f"RCLONE_CONFIG_{REMOTE[:-1].upper()}_"
        until = datetime.fromtimestamp(float(rec.get("expires_at", 0)), UTC).isoformat()
        return {name + "TYPE": "drive", name + "SCOPE": "drive.readonly,drive.file", name + "CLIENT_ID": client.get("client_id", ""), name + "CLIENT_SECRET": client.get("client_secret", ""),
                name + "TOKEN": json.dumps({"access_token": token, "token_type": "Bearer", "refresh_token": rec.get("refresh_token", ""), "expiry": until}), name + "SKIP_SHORTCUTS": "true"}

    async def _open(self, source: str) -> tuple[str, list[str], dict[str, str]]:
        """Where rclone finds it, the folders in it, and the sign-in."""
        if source == PHONE:
            return f"{await self._phone()}/", [f.strip("/") for f in self.cfg.phone_folders if f.strip("/")], {}
        return REMOTE, [""], await self.drive_env()

    async def listing(self, source: str, base: str, folders: list[str], env: dict[str, str]) -> dict[str, Item]:
        """All of it or :class:`Unavailable`: half a list would make the other half look gone."""
        out: dict[str, Item] = {}
        left_out = {n.strip().lower().strip("/") for n in self.cfg.leave_out if n.strip()}
        for folder in folders:
            if source == PHONE and not await asyncio.to_thread(Path(base, folder).is_dir):
                continue
            hashes = ["--hash-type", "sha256"] if source == DRIVE else []
            found = json.loads(await rclone("lsjson", "-R", "--fast-list", "--files-only", "--no-mimetype", "--exclude", ".*", "--exclude", ".*/**", *hashes, f"{base}{folder}", most_s=LIST_S, env=env) or b"[]")
            programs = {p.parent for f in found if (p := Path(f["Path"])).name.lower() in survey.PROGRAM and len(p.parts) > 1}  # the files of a program or a website are no papers
            for f in found:
                at = f"{folder}/{f['Path']}".strip("/")
                path, parts = f"{source}:{at}", at.split("/")
                if (Path(at).suffix.lower() not in survey.KINDS or not f["Size"] or {p.lower() for p in parts} & left_out or self.app.photos.left_out(at)
                        or not programs.isdisjoint(Path(f["Path"]).parents)
                        or (source == DRIVE and parts[0] == self.cfg.archive_folder) or not allowed(self.cfg.rules, path)["read"]):
                    continue
                out[path] = Item(f["Size"], int(datetime.fromisoformat(f["ModTime"]).timestamp()) * 1_000_000_000, (f.get("Hashes") or {}).get("sha256", ""))
        return out

    # ------------------------------------------------------------------ one round
    async def round(self) -> None:
        for source in self.on():
            try:
                await self.look(source)
            except Unavailable as exc:
                self.last[source] = self.last.get(source, {}) | {"why": str(exc)}
            except Exception:
                log.exception("the files on %s couldn't be looked at", source)
                self.last[source] = self.last.get(source, {}) | {"why": "Something went wrong."}
        await self.app.photos.tidy_previews()
        if self.cfg.archive:
            try:
                self.last["archive"] = await self.app.documents.archive.send()
            except Unavailable as exc:
                self.last["archive"] = {"why": str(exc)}

    async def look(self, source: str) -> dict[str, Any]:
        """Find what is new, moved, changed or gone there, and read what is new."""
        docs = self.app.documents
        async with self._busy:
            began = time.monotonic()
            base, folders, env = await self._open(source)
            there = await self.listing(source, base, folders, env)
            known = {r["path"]: r for r in await self.store.fetchall("SELECT path, doc, hash, size, mtime_ns FROM document_places WHERE source = ?", (source,))}
            if not there and len(known) > EMPTY:
                raise Unavailable("It shows no files at all, which can't be right.")
            gone = set(known) - set(there)
            unseen = await self.app.photos.without_preview(source) | await docs.unread_there(source)
            new = [p for p, i in there.items() if p not in known or (i.sha != known[p]["hash"] if i.sha else (i.size, i.mtime_ns) != (known[p]["size"], known[p]["mtime_ns"])) or p in unseen]
            new.sort(key=lambda p: there[p].mtime_ns, reverse=True)
            same = await self._known_already(new, there, unseen)
            async with docs._looking:
                await docs.settle_there(source, same, there, gone)
            wait, brought = [p for p in new if p not in same], 0
            most = self.cfg.max_file_mb * 1_000_000
            too_big = [p for p in wait if there[p].size > most]
            wait = [p for p in wait if there[p].size <= most]
            while wait and time.monotonic() - began < ROUND_S and not self.app.stopped:
                busy = not self.app.signals.user_away
                if busy and brought >= BUSY:
                    break
                batch, size = [], 0
                while wait and len(batch) < (BUSY if busy else BATCH) and (not batch or size + max(0, there[wait[0]].size) <= BATCH_BYTES):
                    size += max(0, there[wait[0]].size)
                    batch.append(wait.pop(0))
                brought += await self._bring(source, base, env, batch, there, gone)
            async with docs._looking:
                await docs.forget_places(gone)
            at = datetime.now(UTC).isoformat()
            await self.store.set_meta(f"documents.seen.{source}", at)
            self.last[source] = {"files": len(there), "known_already": len(same), "read": brought, "waiting": len(wait), "too_big": len(too_big), "gone": len(gone), "why": "",
                                 "seconds": round(time.monotonic() - began, 1)}
            return self.last[source]

    async def _known_already(self, new: list[str], there: dict[str, Item], unseen: set[str]) -> dict[str, str]:
        """``{path: hash}`` of files whose content is known without bringing them: by the hash Drive gives, or by name, size and second
        of change all being those of a file known from somewhere else, which is how rsync tells it too."""
        hashes = {r["hash"] for r in await self.store.fetchall("SELECT DISTINCT hash FROM document_versions")}
        places = {(Path(r["path"]).name, r["size"], r["mtime_ns"] // 1_000_000_000): r["hash"] for r in await self.store.fetchall("SELECT path, hash, size, mtime_ns FROM document_places")}
        out = {}
        for p in new:
            if p in unseen:
                continue
            if (sha := there[p].sha) in hashes:
                out[p] = sha
            elif not sha and there[p].size > 0 and (digest := places.get((Path(p).name, there[p].size, there[p].mtime_ns // 1_000_000_000))):
                out[p] = digest
        return out

    async def _bring(self, source: str, base: str, env: dict[str, str], batch: list[str], there: dict[str, Item], gone: set[str]) -> int:
        """Bring some files here, learn what they hold, and take the copies away, whatever happens."""
        docs, photos, most = self.app.documents, self.app.photos, int(self.cfg.max_file_mb)
        place = self.cache()
        with tempfile.TemporaryDirectory(dir=place) as folder:
            here: dict[str, tuple[str, Path]] = {}  # document -> (path there, copy here)
            for n, path in enumerate(batch):
                copy = Path(folder) / str(n) / Path(path).name
                try:
                    await rclone("copyto", "--max-transfer", f"{most}M", "--cutoff-mode", "hard", "--retries", "2", f"{base}{path.partition(':')[2]}", str(copy), most_s=FETCH_S, env=env)
                    digest = await asyncio.to_thread(survey.fingerprint, str(copy))
                except (Unavailable, OSError) as exc:
                    log.info("a file on %s couldn't be brought: %s", source, type(exc).__name__)
                    continue  # no place is written, so the next round tries again
                if there[path].sha and there[path].sha != digest:
                    continue  # it changed on the way
                async with docs._looking:
                    here[(await docs.settle_there(source, {path: digest}, there, gone))[path]] = (path, copy)
            async with docs._looking:
                await photos.keep_previews({doc: copy for doc, (_, copy) in here.items() if copy.suffix.lower() in IMAGE_SUFFIXES})
                await docs.read_copies(here)
        return len(here)

    async def original(self, doc: str) -> tuple[str, bytes] | None:
        """The file itself, for the user who opens it. Raises :class:`Unavailable`."""
        for r in await self.store.fetchall("SELECT path, source FROM document_places WHERE doc = ? AND source != '' AND size <= ?", (doc, self.cfg.max_file_mb * 1_000_000)):
            base, _, env = await self._open(r["source"])
            with tempfile.TemporaryDirectory(dir=self.cache()) as folder:
                copy = Path(folder) / Path(r["path"]).name
                await rclone("copyto", f"{base}{r['path'].partition(':')[2]}", str(copy), most_s=FETCH_S, env=env)
                return copy.name, await asyncio.to_thread(copy.read_bytes)
        return None

    def cache(self) -> Path:
        place = paths.home() / "cache" / "elsewhere"
        place.mkdir(mode=0o700, parents=True, exist_ok=True)
        return place

    def clear(self) -> None:
        """Copies that a crash left behind. Only Sentient writes here."""
        for left in self.cache().iterdir():
            shutil.rmtree(left, ignore_errors=True)

    async def state(self) -> dict[str, dict[str, Any]]:
        """What each source is worth now: since when it wasn't seen, and why."""
        out = {}
        for s in self.on():
            n = (await self.store.fetchone("SELECT COUNT(*) AS n FROM document_places WHERE source = ?", (s,)))["n"]
            out[s] = {**self.last.get(s, {}), "files_known": n, "seen_at": await self.store.get_meta(f"documents.seen.{s}") or ""}
        return out

    async def stale(self) -> dict[str, str]:
        """Sources whose files may not all be known now. What isn't found there isn't known to be missing."""
        out = {}
        for s, now in (await self.state()).items():
            seen = now["seen_at"]
            if now.get("why") or not seen or datetime.now(UTC) - datetime.fromisoformat(seen) > 2 * timedelta(minutes=self.cfg.elsewhere_minutes):
                name = "the files on the phone" if s == PHONE else "Google Drive"
                out[name] = f"{now.get('why') or 'Not looked at for a while.'} " + (f"Last seen {seen[:16]}; what came later isn't known." if seen else "Never seen yet.")
            elif now.get("waiting"):
                out["the files on the phone" if s == PHONE else "Google Drive"] = f"{now['waiting']} files there weren't read yet."
        return out
