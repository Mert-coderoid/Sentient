"""Texts of the user's meetings, found by meaning and by words, on this computer only.

The index is the one of ordinary folders (``FolderService``) with the same embedding model, but in a database file of its
own. That is the protection: everything that hands folder pieces to a model (``folder_search``, ``folder_read``, the
work log, check-ins, prompt notes, MCP) reads the main database and cannot reach this one. Only the user's own screen asks
this service. It has no tool, writes nothing to the chat history, and refuses an embedding model that is not on this
computer. Ordinary folders leave meeting texts out while this is on (``Without``)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sentient import paths
from sentient.folders.private import Rules
from sentient.folders.scan import Ignore
from sentient.folders.service import FolderError, FolderService, real_file
from sentient.llm.locality import runs_here
from sentient.meeting_texts import points
from sentient.meeting_texts.files import MAX_CHARS, Meeting, Only, Survey
from sentient.store.db import Store
from sentient.worklog.readers import Projects, _letters

log = logging.getLogger(__name__)

UNKNOWN = "-"  # the scope of a folder that belongs to no project
RESULTS = 12   # notes, and as many transcripts
PASSAGES = 2   # of one file, so that twenty passages are of ten files or more
POINTS = """
CREATE TABLE IF NOT EXISTS meeting_read (
    file TEXT NOT NULL, part TEXT NOT NULL, at TEXT NOT NULL, tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (file, part)
);
CREATE TABLE IF NOT EXISTS meeting_points (
    file TEXT NOT NULL, part TEXT NOT NULL, n INTEGER NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, heading TEXT NOT NULL,
    who TEXT NOT NULL, owner TEXT NOT NULL, project TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (file, part, n)
);
"""
# found in time, and the version that was read to the end: empty while it waits for the first time
DUE = "CREATE TABLE IF NOT EXISTS meeting_due (file TEXT PRIMARY KEY, done TEXT NOT NULL DEFAULT '');"
SETTLES = 600  # seconds an emptied file is given: programs that save may empty it first
READ_AGAIN = 3  # unusable answers about one part, then it is left out


def _version(m: Meeting) -> str:
    return f"{m.size}:{m.mtime_ns}"


class NotLocal(RuntimeError):
    """The embedding model is somewhere else, so meeting texts are not sent to it."""


class _LocalModel:
    """The embedding model, only while it runs on this computer. Checked on every call: settings can change."""

    def __init__(self, app: Any):
        self.app = app

    def model_for(self, role: str) -> str:
        return self.app.llm.model_for(role)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        model = self.model_for("embedding")
        if not runs_here(self.app.config, model):
            raise NotLocal("The embedding model is not on this computer.")
        return await self.app.llm.embed(texts, model=model)


class _Here:
    """What the folder index needs of the app: its own store, a local model, and nobody told about its work."""

    enable_background = False

    def __init__(self, app: Any, store: Store):
        self._app, self.store, self.llm = app, store, _LocalModel(app)
        self.bus = SimpleNamespace(publish=lambda *_: None)

    @property
    def config(self) -> Any:
        return self._app.config

    @property
    def stopped(self) -> bool:
        return self._app.stopped


def rules(cfg: Any) -> Rules:
    return Rules(cfg.folder_names, cfg.file_words, cfg.leave_out)


class MeetingTextService(FolderService):
    name = "meeting_texts"

    def __init__(self, app: Any):
        self.core = app
        super().__init__(_Here(app, Store(paths.home() / "private" / "meetings.db")))
        self._survey: Survey | None = None
        self._looking = asyncio.Lock()
        self._open = False

    @property
    def cfg(self) -> Any:
        return self.core.config.meeting_texts

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if not self.cfg.enabled:
            return
        file = self.app.store.path
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.parent.chmod(0o700)
        file.touch(mode=0o600)
        await self.app.store.open()
        await self.app.store.db.executescript(POINTS + DUE)
        await self.app.store.ensure_column("meeting_due", "done", "TEXT NOT NULL DEFAULT ''")
        self._open = True
        self._loops.append(asyncio.create_task(self._work(), name="meeting_texts:worker"))
        if self.core.enable_background:
            self.run_every(self.core.config.folders.rescan_minutes * 60, self.look, name="look", initial_delay=10)

    async def stop(self) -> None:
        await super().stop()
        if self._open:
            self._open = False
            await self.app.store.close()

    async def _apply_visibility(self) -> None:
        """No tool belongs to this index."""

    def _ignore(self, row: dict, root: Path) -> Ignore:
        return Only(m.rel for m in self._meetings() if m.base == root)

    # ------------------------------------------------------------------ finding the files
    def _meetings(self) -> list[Meeting]:
        return self._survey.meetings if self._survey else []

    async def files(self) -> list[Path]:
        """Every meeting text there is now, copies too: also right after the start, and one that was just saved."""
        projects, survey = self._projects(), Survey(rules(self.cfg))
        survey._read = dict(self._survey._read) if self._survey else {}
        survey.meetings = self._meetings()
        await asyncio.to_thread(survey.look, [r for r in projects.roots if r.is_dir()], self._more(), projects.of)
        return [p for m in survey.meetings for p in (m.path, *m.also)]

    def _more(self) -> list[Path]:
        return [p for f in self.cfg.more_folders if (p := Path(os.path.realpath(Path(f).expanduser()))).is_dir()]

    def _projects(self) -> Projects:
        cfg = self.core.config.worklog
        return Projects(cfg.roots, [], [], cfg.same_project)

    async def look(self) -> None:
        """Find the meeting texts again and index what is new. Files that did not change are not read."""
        async with self._looking:
            projects = self._projects()
            if missing := [r for r in projects.roots if not r.is_dir()]:
                log.info("meeting texts: %d project folder(s) aren't there, nothing is forgotten", len(missing))
                return
            survey = self._survey or Survey(rules(self.cfg))
            changed = await asyncio.to_thread(survey.look, projects.roots, self._more(), projects.of)
            self._survey = survey
            rows = {Path(r["path"]): r for r in await self._rows()}
            wanted = {m.base: m.project for m in survey.meetings}
            for base in rows.keys() - wanted.keys():
                await self.remove(rows[base]["id"])
            for base in sorted(wanted.keys() - rows.keys()):
                try:
                    await self.add(str(base), scope=wanted[base] or UNKNOWN)
                except FolderError as exc:
                    log.warning("a folder with meeting texts is left out: %s", exc)
            if changed:
                for base in rows.keys() & wanted.keys():
                    self.enqueue(rows[base]["id"])
            await self._note_due(date.today())

    # ------------------------------------------------------------------ what the user's screen asks
    def _client(self, project: str) -> str | None:
        """The client a project belongs to, by its name: the same one, or a whole word of it, or else its beginning. None when two are as
        likely: a name somewhere inside another word means nothing."""
        def words(name: str) -> str:
            return f" {' '.join(re.findall(r'[^\W_]+', name.lower()))} "

        def alike(client: str) -> int:
            a, b = sorted((_letters(client), _letters(project)), key=len)
            return 3 if a == b else 2 if words(client) in words(project) or words(project) in words(client) else 1 if len(a) >= 4 and b.startswith(a) else 0

        best = max(likely := {c: alike(c) for c in self.core.config.signals.clients if _letters(c) and _letters(project)}.items(), key=lambda x: x[1], default=("", 0))
        return best[0] if best[1] and sum(n == best[1] for _, n in likely) == 1 else None

    def _shown(self, m: Meeting) -> dict:
        copies = [*m.also, *(o.path for o in self._meetings() if o.group == m.group and o.path != m.path)]
        projects = dict.fromkeys(p for p in (m.project, *(o.project for o in self._meetings() if o.group == m.group)) if p)
        return {
            "file": str(m.path), "name": m.path.name, "day": m.day, "spoken": m.spoken, "projects": list(projects),
            "client": self._client(m.project), "saved": datetime.fromtimestamp(m.mtime_ns / 1e9, UTC).astimezone().date().isoformat(),
            "copies": [str(p) for p in copies],
        }

    async def list(self) -> dict:
        if not self._open:
            return {"enabled": False, "meetings": [], "projects": [], "pieces": 0, "ready": 0, "problem": None}
        if self._survey is None:
            await self.look()
        row = await self.app.store.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(embedded), 0) AS e FROM folder_chunks")
        shown = [self._shown(m) for m in self._meetings() if m.path == m.group]
        return {
            "enabled": True, "meetings": shown, "projects": sorted({p for m in shown for p in m["projects"]}, key=str.lower),
            "pieces": int(row["n"]), "ready": int(row["e"]), "problem": self._embed_error or None,
        }

    def named(self, query: str) -> list[str]:
        """The projects a question names, so "what did we agree with Acme" looks at Acme's meetings."""
        words = {_letters(w) for w in query.split()}
        words = {w for w in words if len(w) >= 4}
        out = []
        for project in sorted({m.project for m in self._meetings() if m.project}):
            names = [project, self._client(project) or "", *self.core.config.worklog.same_project.get(project, [])]
            starts = {_letters(part) for n in names for part in (n, n.replace("-", " ").replace("_", " ").split(" ")[0])}
            if any(len(s) >= 4 and w.startswith(s) for s in starts for w in words):
                out.append(project)
        return out

    async def find(self, query: str, project: str = "", everywhere: bool = False) -> dict:
        """The meetings that best match, each with the passages that matched: notes first, then what was said, best first
        in each. They are ranked apart, because short notes on a matter always beat an hour of talk about it."""
        if not self._open:
            return {"results": [], "within": []}
        if self._survey is None:
            await self.look()
        within = [project] if project else [] if everywhere else self.named(query)
        known = {str(m.path): m for m in self._meetings()}
        ids = {f"{r['path']}/{r['rel']}": r["id"] for r in await self.app.store.fetchall(
            "SELECT f.id, f.rel, d.path FROM folder_files f JOIN folders d ON d.id = f.folder_id")}
        results = []
        for spoken in (False, True):
            files = {ids[p] for p, m in known.items() if m.spoken is spoken and p in ids}
            lists = [(await self._search(query, limit=20, scope=p, files=files, per_file=PASSAGES))[0].get("results", []) for p in within or [None]] if files else [[]]
            results += self._best(lists, known, bool(within))
        return {"results": results, "within": within}

    def _best(self, lists: list[list[dict]], known: dict[str, Meeting], within: bool) -> list[dict]:
        out: dict[Path, dict] = {}
        # the best of each project in turn, because the scores of two searches don't compare
        for piece in (one[i] for i in range(max(map(len, lists))) for one in lists if i < len(one)):
            m = known.get(piece["file"])
            if m is None:
                continue
            one = m if within else known[str(m.group)]  # the copies hold the same words
            item = out.setdefault(m.group, {**self._shown(one), "passages": []})
            if (passage := {"text": piece["text"], "heading": piece.get("heading")}) not in item["passages"]:
                item["passages"].append(passage)
        return list(out.values())[:RESULTS]

    # ------------------------------------------------------------------ what was agreed
    async def read_so_far(self) -> tuple[int, int]:
        """How many notes are to be read, and how many of them were read to the end."""
        if not self._open:
            return 0, 0
        r = await self.app.store.fetchone("SELECT COUNT(*) AS n, COALESCE(SUM(done != ''), 0) AS done FROM meeting_due")
        return r["n"], r["done"]

    async def read_since(self, first: date) -> list[tuple[str, str, str]]:
        """``(file, project, day)`` of the notes of meetings since ``first`` that were read to the end, newest first."""
        if not self._open:
            return []
        return [(r["file"], r["project"], r["day"]) for r in await self.app.store.fetchall(
            "SELECT DISTINCT p.file, p.project, p.day FROM meeting_points p JOIN meeting_due d ON d.file = p.file WHERE p.day >= ? AND d.done != '' ORDER BY p.day DESC, p.file", (first.isoformat(),))]

    async def _note_due(self, today: date) -> dict[str, str]:
        """The notes to read, each with the version that was read to the end. ``points_days`` says which meetings are new
        enough to begin with; one that was found in time stays on the list, also when it is changed long after."""
        store, notes = self.app.store, {str(m.path): m.day for m in self._notes()}
        if not self.cfg.points_days:
            return {}
        first = (today - timedelta(days=self.cfg.points_days)).isoformat()
        new = [(f,) for f, day in notes.items() if first <= day <= today.isoformat()]
        await store.db.executemany("INSERT OR IGNORE INTO meeting_due(file) VALUES(?)", new)
        await store.db.execute("INSERT OR IGNORE INTO meeting_due(file) SELECT DISTINCT file FROM meeting_read")
        await store.db.commit()
        return {r["file"]: r["done"] for r in await store.fetchall("SELECT file, done FROM meeting_due") if r["file"] in notes}

    def _notes(self) -> list[Meeting]:
        return [m for m in self._meetings() if m.path == m.group and not m.spoken and m.day]

    async def unread(self, today: date, rank: Callable[[Meeting], Any] | None = None) -> tuple[Meeting, str, list[points.NoteLine]] | None:
        """The next stretch of meeting notes the local model hasn't read: lowest ``rank`` first, or the newest meeting."""
        if not self._open or not self.cfg.points_days or self._survey is None:
            return None
        store, due = self.app.store, await self._note_due(today)
        for m in sorted(self._notes(), key=rank) if rank else self._notes():  # newest first
            file = str(m.path)
            if due.get(file, _version(m)) == _version(m) or (lines := await self._lines(m)) is None:
                continue
            here = {self._part(p): p for p in points.parts(lines)}
            done = {r["part"] for r in await store.fetchall("SELECT part FROM meeting_read WHERE file = ? AND (tries = 0 OR tries >= ?)", (file, READ_AGAIN))}
            for part in here.keys() - done:
                if await self._read_elsewhere(m, part):
                    done.add(part)
            if new := next((k for k in here if k not in done), None):
                return m, new, here[new]
        return None

    async def parts_to_read(self, today: date) -> tuple[int, str]:
        """How many stretches of meeting notes wait for the local model, and the day of the oldest meeting among them."""
        if not self._open or not self.cfg.points_days or self._survey is None:
            return 0, ""
        due, count, oldest = await self._note_due(today), 0, ""
        for m in self._notes():
            if due.get(str(m.path), _version(m)) == _version(m) or (lines := await self._lines(m)) is None:
                continue
            done = {r["part"] for r in await self.app.store.fetchall(
                "SELECT part FROM meeting_read WHERE file = ? AND (tries = 0 OR tries >= ?)", (str(m.path), READ_AGAIN))}
            if left := len({self._part(p) for p in points.parts(lines)} - done):
                count, oldest = count + left, min(oldest or m.day, m.day)
        return count, oldest

    async def read_to_end(self, today: date) -> tuple[Meeting, set[str]] | None:
        """Notes of which every stretch is read, with the lines they hold now, until ``settle`` says it was noted."""
        if not self._open or self._survey is None:
            return None
        due = await self._note_due(today)
        for m in self._notes():
            if due.get(str(m.path), _version(m)) == _version(m) or (lines := await self._lines(m)) is None:
                continue
            done = {r["part"] for r in await self.app.store.fetchall(
                "SELECT part FROM meeting_read WHERE file = ? AND (tries = 0 OR tries >= ?)", (str(m.path), READ_AGAIN))}
            if {self._part(p) for p in points.parts(lines)} <= done:
                return m, {n.text for n in lines}
        return None

    async def settle(self, m: Meeting) -> bool:
        """This version is read to the end: what only an earlier one said no longer counts."""
        if (lines := await self._lines(m)) is None:
            return False
        store, file, here = self.app.store, str(m.path), {self._part(p) for p in points.parts(lines)}
        for r in await store.fetchall("SELECT part FROM meeting_read WHERE file = ?", (file,)):
            if r["part"] not in here:
                for table in ("meeting_read", "meeting_points"):
                    await store.execute(f"DELETE FROM {table} WHERE file = ? AND part = ?", (file, r["part"]))
        await store.execute("UPDATE meeting_due SET done = ? WHERE file = ?", (_version(m), file))
        return True

    async def lines_of(self, m: Meeting) -> set[str]:
        return {n.text for n in await self._lines(m) or []}

    async def _lines(self, m: Meeting) -> list[points.NoteLine] | None:
        """None while the file can't be read or isn't the version that was found: that says nothing about its content."""
        text = await self.text(str(m.path))
        try:
            now = m.path.stat()
        except OSError:
            return None
        if text is None or (now.st_size, now.st_mtime_ns) != (m.size, m.mtime_ns):
            return None
        if not text.strip() and time.time() - now.st_mtime < SETTLES:
            return None
        return points.lines(text)

    async def _read_elsewhere(self, m: Meeting, part: str) -> bool:
        """The same words were read in another file: a copy, or these notes before they were moved."""
        store, file = self.app.store, str(m.path)
        other = await store.fetchone("SELECT file FROM meeting_read WHERE part = ? AND file != ? AND tries = 0", (part, file))
        if other is None:
            return False
        await store.execute("INSERT OR REPLACE INTO meeting_points(file, part, n, kind, text, heading, who, owner, project, day)"
                            " SELECT ?, part, n, kind, text, heading, who, owner, ?, ? FROM meeting_points WHERE file = ? AND part = ?",
                            (file, m.project, m.day, other["file"], part))
        await store.execute("INSERT OR REPLACE INTO meeting_read(file, part, at, tries) SELECT ?, part, at, 0 FROM meeting_read WHERE file = ? AND part = ?",
                            (file, other["file"], part))
        if not Path(other["file"]).exists() and Path(other["file"]).parent.is_dir():
            for table in ("meeting_read", "meeting_points", "meeting_due"):
                await store.execute(f"DELETE FROM {table} WHERE file = ?" + ("" if table == "meeting_due" else " AND part = ?"),
                                    (other["file"],) if table == "meeting_due" else (other["file"], part))
        return True

    @staticmethod
    def _part(lines: list[points.NoteLine]) -> str:
        return hashlib.sha256("\n".join(f"{n.heading}|{n.text}" for n in lines).encode()).hexdigest()[:16]

    async def keep_points(self, m: Meeting, part: str, found: list[points.Point] | None) -> None:
        """``None``: the model gave no usable answer, so it is asked again another time."""
        store = self.app.store
        await store.execute("INSERT INTO meeting_read(file, part, at, tries) VALUES(?, ?, ?, ?) ON CONFLICT(file, part) DO UPDATE SET at = excluded.at,"
                            " tries = CASE WHEN excluded.tries = 0 THEN 0 ELSE tries + 1 END",
                            (str(m.path), part, datetime.now(UTC).isoformat(), int(found is None)))
        for n, p in enumerate(found or []):
            await store.execute("INSERT OR REPLACE INTO meeting_points(file, part, n, kind, text, heading, who, owner, project, day) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                (str(m.path), part, n, p.kind, p.text, p.heading, p.who, p.owner, m.project, m.day))

    async def agreed(self, *, file: str = "", project: str = "", since: str = "") -> list[dict]:
        """What was picked out of one meeting, or of a project's meetings since a day. For the user's own eyes."""
        if not self._open or not (file or project):
            return []
        where, value = ("file = ?", file) if file else ("project = ?", project)
        rows = await self.app.store.fetchall(f"SELECT * FROM meeting_points WHERE {where} AND day >= ? ORDER BY day DESC, file, rowid", (value, since))
        return [points.as_dict(r) | {"day": r["day"], "file": r["file"]} for r in rows]

    async def text(self, file: str) -> str | None:
        """The whole text of one meeting file, read now. None when it isn't one."""
        m = next((m for m in self._meetings() if str(m.path) == file), None)
        if m is None:
            return None
        from sentient.files.extract import extract_text

        try:
            return await asyncio.to_thread(lambda: extract_text(real_file(m.base, m.rel), MAX_CHARS))
        except (OSError, ValueError):
            return None
