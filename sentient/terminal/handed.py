"""Work given to a coding agent, kept from the moment before it is given until somebody has looked at the result.

An agent that stops says nothing about whether its work is right, so "ended" and "looked at" are two states, and what the
repository itself shows since then stands beside the agent's word. No model is called."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sentient.store.db import now_iso
from sentient.worklog import readers

GIVING, WORKING, WAITS, ENDED, NOT_GIVEN, UNKNOWN = "being_given", "working", "waits_for_the_user", "ended", "not_given", "unknown"
OPEN = (GIVING, WORKING, WAITS, UNKNOWN)
TABLE = """CREATE TABLE IF NOT EXISTS handed_work (
    id INTEGER PRIMARY KEY, agent TEXT NOT NULL, session_id TEXT, task TEXT NOT NULL, folder TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
    begun_at TEXT NOT NULL, ended_at TEXT, proof TEXT NOT NULL DEFAULT '{}', looked_at TEXT)"""
MEANS = {
    GIVING: "Sentient stopped while giving it: look whether the agent has it before giving it again", WORKING: "the agent is at work", WAITS: "the agent waits for the user's answer",
    ENDED: "the agent stopped; nobody has checked the result yet", NOT_GIVEN: "the command failed, the agent never got it", UNKNOWN: "it couldn't be followed to its end: ask the agent",
}
TASK_CHARS, COMMITS, KEPT = 600, 10, timedelta(days=180)


class Handed:
    def __init__(self, app: Any):
        self.app, self.store = app, app.store

    async def start(self) -> None:
        await self.store.execute(TABLE)
        await self.store.execute("DELETE FROM handed_work WHERE begun_at < ?", ((datetime.now(UTC) - KEPT).isoformat(),))

    async def give(self, agent: str, task: str, session_id: str | None, since: str = "") -> int:
        """Written before the command runs, so that a stop in the middle leaves a trace. What the agent had before is over."""
        await self.store.execute("UPDATE handed_work SET state = ?, ended_at = ? WHERE agent = ? AND state IN (?, ?)", (UNKNOWN, now_iso(), agent, WORKING, WAITS))
        await self.store.execute("INSERT INTO handed_work(agent, session_id, task, state, begun_at) VALUES(?,?,?,?,?)", (agent, session_id, task[:TASK_CHARS], GIVING, since or now_iso()))
        return int((await self.store.fetchone("SELECT MAX(id) AS id FROM handed_work"))["id"])

    async def now(self, ident: int, state: str, folder: str = "") -> None:
        row = await self.store.fetchone("SELECT begun_at FROM handed_work WHERE id = ?", (ident,))
        if row is None:
            return
        proof = await asyncio.to_thread(seen_since, folder, row["begun_at"]) if folder and state in (ENDED, WAITS) else {}
        await self.store.execute(
            "UPDATE handed_work SET state = ?, folder = CASE WHEN ? != '' THEN ? ELSE folder END, proof = ?, ended_at = CASE WHEN ? THEN ? END WHERE id = ?",
            (state, folder, folder, json.dumps(proof), state in (ENDED, NOT_GIVEN, UNKNOWN), now_iso(), ident))

    async def open(self) -> list[dict]:
        return [dict(r) for r in await self.store.fetchall(f"SELECT * FROM handed_work WHERE state IN ({','.join('?' * len(OPEN))}) ORDER BY id", OPEN)]

    async def listed(self, since: datetime, projects: readers.Projects) -> tuple[list[dict], int]:
        """Newest first: ``(items, held back)``. Older ones that aren't over are in it too."""
        items, held = [], 0
        for r in await self.store.fetchall(
                f"SELECT * FROM handed_work WHERE begun_at >= ? OR state IN ({','.join('?' * len(OPEN))}) ORDER BY id DESC LIMIT 30", (since.astimezone(UTC).isoformat(), *OPEN)):
            project = projects.of(r["folder"]) if r["folder"] else ""
            if (project and not projects.is_shared(project)) or projects.mentions_private(r["task"]):
                held += 1
                continue
            proof = json.loads(r["proof"])
            items.append({k: v for k, v in {
                "key": f"given:{r['id']}", "project": project, "agent": r["agent"], "task": readers.clean(r["task"], 300), "state": r["state"], "means": "" if r["looked_at"] else MEANS[r["state"]],
                "given_at": r["begun_at"], "ended_at": r["ended_at"], "looked_at": r["looked_at"], "commits_since": [c for c in proof.get("commits", []) if not projects.mentions_private(c)],
                "changed_files_not_committed": proof.get("changed")}.items() if v not in (None, "", [])})
        return items, held


    async def looked_at(self, key: str) -> bool:
        """The user says the result was checked. Only what has ended can be."""
        done = await self.store.execute("UPDATE handed_work SET looked_at = ? WHERE id = ? AND state = ?", (now_iso(), key.removeprefix("given:"), ENDED))
        return done.rowcount > 0


def seen_since(folder: str, since: str) -> dict:
    """What the repository shows, whatever the agent says."""
    git = ["git", "-C", folder]
    try:
        lines = readers._run([*git, "log", "HEAD", f"--since={since}", "--format=%h %s", f"--max-count={COMMITS}"], readers.GIT_TIMEOUT_S).splitlines()
        return {"commits": [readers.clean(c, 160) for c in lines], "changed": len(readers._run([*git, "status", "--porcelain"], readers.GIT_TIMEOUT_S).splitlines())}
    except readers.Unavailable:
        return {}


def project_of(folder: str, agent: str) -> str:
    return Path(folder).name or agent
