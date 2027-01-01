"""The user's recent work, read on request from where it already lives. No database, no background job, no model call:
the timed check-in (``proactivity``) and the ``work_recent`` tool ask, and get only what ``worklog`` in the settings
lets a model see. Projects that are not on the list appear as a number, never by name."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sentient.folders.notes import heading_day
from sentient.outgoing import secret_text  # the module, because it imports this package itself
from sentient.services import Service
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog import readers

log = logging.getLogger(__name__)

PLUGIN_ID = "worklog"
KINDS = ("commits", "sessions", "open_agents", "given_to_agents", "notes", "joplin", "tasks")
NOTE_CHARS = 240
RELATED_QUERIES = 10  # one search by meaning each, about 60 ms with a local model
QUERY_CHARS = 300  # a longer text is a little like everything
# Any two texts about work are fairly alike, so a match must also stand out from the pieces around it. Measured with
# bge-m3 on real journals: unrelated work reached 0.59, but hardly ever led the nearest pieces by this much.
STANDS_OUT = 0.1
NEAREST, ENOUGH = 20, 8
RELATED_CHARS = 500
RELATED_MAX = 6
OVERVIEW_EVERY_S = 1800
OVERVIEW_PROJECTS = 40
OVERVIEW_DAYS = 45  # projects not worked on for longer are named without a day
OVERVIEW_WAIT_S = 4.0  # reading every repository and transcript takes about a second; a chat never waits longer


class WorkLogService(Service):
    name = "worklog"

    def __init__(self, app: Any):
        super().__init__(app)
        self._worked: tuple[float, dict[str, dict[str, str]]] | None = None
        self._looking: asyncio.Task | None = None

    @property
    def cfg(self) -> Any:
        return self.app.config.worklog

    async def start(self) -> None:
        from sentient.worklog.tools import WorkLogPlugin

        if self.app.registry.plugin(PLUGIN_ID) is None:
            self.app.registry.register(WorkLogPlugin())
        self.app.registry.set_hidden(PLUGIN_ID, not self.cfg.enabled)

    def projects(self) -> readers.Projects:
        """What may be shown, by the settings as they are now."""
        cfg = self.cfg
        readers.learn_secrets(cfg.secret_files)
        return readers.Projects(cfg.roots, cfg.shared_projects, cfg.private_words, cfg.same_project)

    async def _last_worked(self) -> dict[str, dict[str, str]]:
        """When each project was last worked on. Kept for half an hour; an older answer serves while a new one is read."""
        if self._looking is None and (self._worked is None or time.monotonic() - self._worked[0] > OVERVIEW_EVERY_S):
            async def look() -> None:
                try:
                    found = await asyncio.to_thread(readers.last_worked, self.projects(), self.cfg.claude_code_dir)
                    self._worked = (time.monotonic(), found)
                except readers.Unavailable as exc:
                    log.info("the projects couldn't be listed: %s", exc)
                finally:
                    self._looking = None
            self._looking = asyncio.create_task(look(), name="worklog:overview")
        if self._worked is None and self._looking is not None:
            await asyncio.wait({self._looking}, timeout=OVERVIEW_WAIT_S)
        return self._worked[1] if self._worked else {}

    async def overview(self) -> str:
        """What there is to look things up in, for the prompt of a chat: without it a model that remembers little about
        the user says it knows little, although their work stands one tool call away. No model call."""
        if not self.cfg.enabled:
            return ""
        projects, worked = self.projects(), {k: dict(v) for k, v in (await self._last_worked()).items()}
        for r in await self.app.store.fetchall(
                "SELECT d.path, f.rel, f.mtime_ns FROM folder_files f JOIN folders d ON d.id = f.folder_id"):
            project = projects.of(Path(r["path"]) / r["rel"])
            if projects.is_shared(project):
                day = datetime.fromtimestamp(r["mtime_ns"] / 1e9, UTC).astimezone().date().isoformat()
                by = worked.setdefault(project, {})
                by["journal"] = max(day, by.get("journal", ""))
        config = self.app.config
        others = {letters for c in config.signals.clients if (letters := readers._letters(c))}
        newest = sorted(worked, key=lambda p: (max(worked[p].values()), p), reverse=True)[:OVERVIEW_PROJECTS]
        by_day: dict[str, list[str]] = {}
        month_ago = (datetime.now().astimezone() - timedelta(days=OVERVIEW_DAYS)).date().isoformat()
        for p in newest:
            day = max(worked[p].values())
            name = f"{p}*" if any(o in readers._letters(p) for o in others) else p
            by_day.setdefault(day if day >= month_ago else "earlier", []).append(name)
        lines = [f"- {day}: {', '.join(names)}" for day, names in by_day.items()]
        return "\n".join([
            "## Where to look things up about the user",
            "Memories hold only part of what is known. Before you say you don't know something about the user, their work, a "
            "project, a person or a decision, look it up:",
            *(["- find_everywhere: every source at once (mails, phone messages, meetings, files, notes, tasks, commits, calendar, duties, sessions, chats), by "
               "words or by person; open_source then reads the original"] if config.signals.enabled else []),
            "- work_recent: the last 14 days, all projects or one",
            "- sessions_search: coding sessions of any age, by words",
            "- folder_search: project journals and notes of any age, by meaning; a folder called Claude notes (X) holds what a "
            "coding assistant wrote down in X, and a rule in it holds for X only",
            *(["- open_duties: what is open, who waits for whom, and the calendar"] if config.signals.enabled else []),
            "- memory_recall with everywhere=true: decisions and rules kept for one project",
            "A client's wish is not the user's own preference, a rule given for one project holds for that project, and a "
            "proposal of a coding assistant is no decision of the user. Say which source and day an answer rests on, and "
            "what is a conclusion of yours.",
            *(["", "Projects by the day of the last work (* for a client):", *lines] if lines else []),
        ])

    def hide(self, file: str, text: str) -> str:
        """A note of one of the user's projects without secrets. Other notes stay as they are."""
        if not self.cfg.enabled:
            return text
        return secret_text.mask(text) if readers.coding_notes(file) or self.projects().of(file) else text

    def folder_name(self, path: str | Path) -> str:
        """What a folder of Claude Code's notes is called, so that every result says whose notes they are; "" for others.
        Raises ``ValueError`` when the notes belong to a project the user keeps from models."""
        name = readers.coding_notes(path)
        if not name or not self.cfg.enabled:
            return ""
        projects = self.projects()
        project = projects.of(path)
        if project and projects.is_shared(project):
            return f"Claude notes ({project})"
        if not project and name == readers._flat(Path.home()):
            return "Claude notes (general)"
        raise ValueError("These notes belong to a project that isn't on the list of shared projects (worklog.shared_projects).")

    async def recent(self, since: datetime, project: str = "", *, max_chars: int = 0) -> dict:
        """``{since, commits, sessions, open_agents, notes, joplin, tasks, held_back, unavailable}``. ``held_back`` counts what a
        model may not see; ``unavailable`` names each source that couldn't be read, with the reason; ``left_out``
        counts older entries dropped for size."""
        cfg = self.cfg
        projects = self.projects()
        out: dict[str, Any] = {"since": since.astimezone(UTC).isoformat(timespec="seconds"), "commits": [], "sessions": [],
                               "open_agents": [], "given_to_agents": [], "notes": [], "joplin": [], "tasks": [], "held_back": {}, "unavailable": {}}

        async def read(key: str, source: str, reader: Callable, *args: Any) -> None:
            try:
                items, held, *failed = await asyncio.to_thread(reader, projects, *args)
            except readers.Unavailable as exc:
                out["unavailable"][source] = str(exc)
                return
            out[key] = items
            if held:
                out["held_back"][key] = held
            if failed and failed[0]:
                out["unavailable"][source] = f"{failed[0]} repositories couldn't be read."

        reads = [read("commits", "git", readers.commits, since, cfg.max_items)]
        if cfg.claude_code_dir:
            reads.append(read("sessions", "claude_code", readers.sessions, cfg.claude_code_dir, since, cfg.max_items))
        if cfg.herdr:
            reads.append(read("open_agents", "herdr", readers.agents))
        if cfg.joplin_db:
            reads.append(read("joplin", "joplin", readers.joplin, cfg.joplin_db, cfg.joplin_notebooks, since, cfg.max_items))
        if cfg.odoo_database:
            reads.append(read("tasks", "odoo", readers.odoo_tasks, cfg.odoo_database, cfg.odoo_projects, since, cfg.due_days,
                              cfg.max_items))
        await asyncio.gather(*reads, self._notes(out, projects, since))
        if (terminal := getattr(self.app, "terminal", None)) is not None:
            out["given_to_agents"], held = await terminal.handed.listed(since, projects)
            if held:
                out["held_back"]["given_to_agents"] = held
        if project:
            wanted = project.strip().lower()
            for key in KINDS:
                out[key] = [i for i in out[key] if wanted in {(i.get("project") or i.get("notebook", "")).lower(), projects.named(i.get("notebook", "")).lower()}]
        self._fit(out, max_chars)
        return out

    async def sessions(self, words: str, *, days: int = 0, project: str = "", private: bool = False, limit: int = 10, others: Iterable[str] = ()) -> dict:
        """Look ``words`` up in the user's old sessions with Claude Code and Codex, read when asked. ``private`` is only
        for the user's own window. ``others``: the same in other words."""
        from sentient.signals import talks

        since = datetime.now(UTC) - timedelta(days=days) if days else None
        folders = {"claude_code": self.cfg.claude_code_dir, "codex": self.cfg.codex_dir}
        return await asyncio.to_thread(talks.search, self.projects(), folders, words, since=since, project=project, private=private, limit=limit, others=others,
                                       exported=self.exported(), exported_shared=[k for k, on in (
                                           ("chatgpt", self.cfg.chatgpt_shared), ("claude_ai", self.cfg.claude_shared)) if on])

    def exported(self) -> dict[str, str]:
        """The exports of the user's chats elsewhere, by source."""
        return {k: path for k, path in (("chatgpt", self.cfg.chatgpt_export), ("claude_ai", self.cfg.claude_export)) if path}

    async def related(self, queries: list[str], work: dict | None = None) -> list[dict]:
        """What the user noted or told Sentient earlier that matches ``queries``, found by meaning on this computer.
        Entries ``work`` already holds are left out, and so is everything a model may not see."""
        cfg = self.cfg
        projects = self.projects()
        known = {(n["project"], n["heading"]) for n in (work or {}).get("notes", [])}
        found: dict[tuple, dict] = {}
        for query in [q for q in dict.fromkeys(queries) if q.strip()][:RELATED_QUERIES]:
            # every piece with its similarity, not only the first few by fused rank
            notes, by_meaning = await self.app.folders._search(query[:QUERY_CHARS], limit=NEAREST, window=False)
            pieces = [r for r in notes.get("results") or [] if by_meaning and r.get("similarity") is not None]
            # with few notes there is nothing to stand out from: the setting itself has to be passed clearly
            usual = sum(r["similarity"] for r in pieces) / len(pieces) if len(pieces) >= ENOUGH else cfg.related_similarity
            for r in pieces:
                project, heading = projects.of(r["file"]), readers.clean((r.get("heading") or "").split(" > ")[-1], 160)
                if r["similarity"] < max(cfg.related_similarity, usual + STANDS_OUT):
                    continue
                if r.get("clipped_from") or (project, heading) in known:
                    continue
                if projects.is_shared(project) and not projects.mentions_private(r.get("heading") or "", r["text"]):
                    entry = {"project": project, "day": r.get("date"), "heading": heading,
                             "text": readers.clean(r["text"], RELATED_CHARS), "similarity": r["similarity"]}
                    found.setdefault((project, heading, entry["text"]), entry)
            if self.app.memory is not None:
                for f in await self.app.memory.recall(query, top_k=3, min_similarity=cfg.related_similarity, track=False):
                    if not projects.mentions_private(f["content"]):
                        entry = {"remembered": readers.clean(f["content"], RELATED_CHARS), "similarity": round(f.get("similarity") or 0, 3)}
                        found.setdefault((entry["remembered"],), entry)
        return sorted(found.values(), key=lambda e: e["similarity"], reverse=True)[:RELATED_MAX]

    def _fit(self, out: dict, max_chars: int = 0) -> None:
        """A busy day must not make the request too big: a refused check-in would only find more the next time."""
        sizes = {k: [len(json.dumps(i, ensure_ascii=False)) for i in out[k]] for k in KINDS}
        most = min(max_chars, self.cfg.max_chars) if max_chars > 0 else self.cfg.max_chars
        while sum(map(sum, sizes.values())) > most:
            biggest = max(KINDS, key=lambda k: sum(sizes[k]))
            sizes[biggest].pop()
            out[biggest].pop()  # newest first, so this is the oldest
            out["left_out"] = out.get("left_out", 0) + 1

    async def _notes(self, out: dict, projects: readers.Projects, since: datetime) -> None:
        """Dated entries (a journal's ``## 2026-12-30 …``) from that day on, out of the folders already indexed."""
        local = since.astimezone(resolve_tz(self.app.config.assistant.timezone))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        rows = await self.app.store.fetchall(
            "SELECT c.heading, c.text, f.rel, f.clipped, d.path FROM folder_chunks c JOIN folder_files f ON f.id = c.file_id "
            "JOIN folders d ON d.id = c.folder_id WHERE f.mtime_ns >= ? ORDER BY c.file_id, c.ord",
            (int(midnight.timestamp() * 1e9),),
        )
        found: dict[tuple, dict] = {}
        held = set()
        for r in rows:
            day = heading_day(r["heading"])
            if day is None or day < midnight.date().isoformat() or r["clipped"]:
                continue
            path = Path(r["path"]) / r["rel"]
            project, key = projects.of(path), (str(path), r["heading"])
            if not projects.is_shared(project) or projects.mentions_private(r["heading"], r["text"]):
                held.add(key)
            elif key not in found:
                found[key] = {"project": project, "file": r["rel"], "day": day,
                              "heading": readers.clean(r["heading"].split(" > ")[-1], 160),
                              "text": readers.clean(r["text"], NOTE_CHARS)}
        # one private piece keeps the whole entry back
        items = [note for key, note in found.items() if key not in held]
        out["notes"] = sorted(items, key=lambda n: n["day"], reverse=True)[: self.cfg.max_items]
        if held:
            out["held_back"]["notes"] = len(held)
