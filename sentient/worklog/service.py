"""The user's recent work, read on request from where it already lives. No database, no background job, no model call:
the timed check-in (``proactivity``) and the ``work_recent`` tool ask, and get only what ``worklog`` in the settings
lets a model see. Projects that are not on the list appear as a number, never by name."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient.folders.notes import heading_day
from sentient.services import Service
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog import readers

PLUGIN_ID = "worklog"
NOTE_CHARS = 240


class WorkLogService(Service):
    name = "worklog"

    @property
    def cfg(self) -> Any:
        return self.app.config.worklog

    async def start(self) -> None:
        from sentient.worklog.tools import WorkLogPlugin

        if self.app.registry.plugin(PLUGIN_ID) is None:
            self.app.registry.register(WorkLogPlugin())
        self.app.registry.set_hidden(PLUGIN_ID, not self.cfg.enabled)

    async def recent(self, since: datetime, project: str = "") -> dict:
        """``{since, commits, sessions, open_agents, notes, held_back, unavailable}``. ``held_back`` counts what a
        model may not see; ``unavailable`` names each source that couldn't be read, with the reason; ``left_out``
        counts older entries dropped for size."""
        cfg = self.cfg
        projects = readers.Projects(cfg.roots, cfg.shared_projects, cfg.private_words)
        out: dict[str, Any] = {"since": since.astimezone(UTC).isoformat(timespec="seconds"), "commits": [], "sessions": [],
                               "open_agents": [], "notes": [], "held_back": {}, "unavailable": {}}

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
        await asyncio.gather(*reads, self._notes(out, projects, since))
        if project:
            wanted = project.strip().lower()
            for key in ("commits", "sessions", "open_agents", "notes"):
                out[key] = [i for i in out[key] if i["project"].lower() == wanted]
        self._fit(out)
        return out

    def _fit(self, out: dict) -> None:
        """A busy day must not make the request too big: a refused check-in would only find more the next time."""
        kinds = ("commits", "sessions", "open_agents", "notes")
        sizes = {k: [len(json.dumps(i, ensure_ascii=False)) for i in out[k]] for k in kinds}
        while sum(map(sum, sizes.values())) > self.cfg.max_chars:
            biggest = max(kinds, key=lambda k: sum(sizes[k]))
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
