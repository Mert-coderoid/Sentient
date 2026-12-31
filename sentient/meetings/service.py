"""Texts of the user's meetings, found by meaning and by words, on this computer only.

The index is the one of ordinary folders (``FolderService``) with the same embedding model, but in a database file of its
own. That is the protection: everything that hands folder pieces to a model (``folder_search``, ``folder_read``, the
work log, check-ins, prompt notes, MCP) reads the main database and cannot reach this one. Only the user's own screen asks
this service. It has no tool, writes nothing to the chat history, and refuses an embedding model that is not on this
computer. Ordinary folders leave meeting texts out while this is on (``Without``)."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sentient import paths
from sentient.folders.private import Rules
from sentient.folders.scan import Ignore
from sentient.folders.service import FolderError, FolderService, real_file
from sentient.llm.locality import runs_here
from sentient.meetings.files import MAX_CHARS, Meeting, Only, Survey
from sentient.store.db import Store
from sentient.worklog.readers import Projects, _letters

log = logging.getLogger(__name__)

UNKNOWN = "-"  # the scope of a folder that belongs to no project
RESULTS = 12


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


class MeetingService(FolderService):
    name = "meetings"

    def __init__(self, app: Any):
        self.core = app
        super().__init__(_Here(app, Store(paths.home() / "private" / "meetings.db")))
        self._survey: Survey | None = None
        self._looking = asyncio.Lock()
        self._open = False

    @property
    def cfg(self) -> Any:
        return self.core.config.meetings

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if not self.cfg.enabled:
            return
        file = self.app.store.path
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.parent.chmod(0o700)
        file.touch(mode=0o600)
        await self.app.store.open()
        self._open = True
        self._loops.append(asyncio.create_task(self._work(), name="meetings:worker"))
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

    # ------------------------------------------------------------------ what the user's screen asks
    def _client(self, project: str) -> str | None:
        mine = _letters(project)
        return next((c for c in self.core.config.signals.clients if (n := _letters(c)) and mine and (n in mine or mine in n)), None)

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
        """The meetings that best match, best first, each with the passages that matched."""
        if not self._open:
            return {"results": [], "within": []}
        if self._survey is None:
            await self.look()
        within = [project] if project else [] if everywhere else self.named(query)
        lists = [(await self._search(query, limit=20, scope=p))[0].get("results", []) for p in within or [None]]
        known = {str(m.path): m for m in self._meetings()}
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
        return {"results": list(out.values())[:RESULTS], "within": within}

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
