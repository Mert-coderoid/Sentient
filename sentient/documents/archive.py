"""Copies of the user's files in their Google Drive. This is an archive, no mirror: a file is added, a new version lies beside the
older one, and nothing is ever deleted or taken over from there, whatever happens to the original.

Only what a rule allows by name of place goes, and then only when it was read to the end and nothing in it speaks against it. What
looks secret, can't be read, shows a person or belongs to a project stays here with the reason. It is no backup either: who loses
the Google account loses the archive."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient.documents import survey
from sentient.documents.elsewhere import DRIVE, FETCH_S, LIST_S, REMOTE, Missing, allowed, rclone
from sentient.files.extract import IMAGE_SUFFIXES
from sentient.outgoing.secret_text import HIDDEN

log = logging.getLogger(__name__)

TABLE = "CREATE TABLE IF NOT EXISTS archive_files (path TEXT PRIMARY KEY, hash TEXT NOT NULL, at TEXT NOT NULL)"
MOST = 500  # files of one round


class Archive:
    def __init__(self, app: Any) -> None:
        self.app = app
        self._busy = asyncio.Lock()

    @property
    def cfg(self) -> Any:
        return self.app.config.documents

    async def sort_out(self) -> tuple[list[dict], Counter]:
        """What may go, and how many of the others stay for which reason. Only looks."""
        store, docs = self.app.store, self.app.documents
        rows = await store.fetchall("SELECT p.path, p.hash, p.size, d.id, d.kind, d.state, d.shows, d.read_hash FROM document_places p JOIN documents d ON d.id = p.doc WHERE p.source = '' ORDER BY length(p.path)")
        sent = {r["path"]: r["hash"] for r in await store.fetchall("SELECT path, hash FROM archive_files")}
        there = {r["hash"] for r in await store.fetchall("SELECT hash FROM document_places WHERE source = ?", (DRIVE,))} | set(sent.values())
        projects = {r["a"][9:] for r in await store.fetchall("SELECT a FROM links WHERE a LIKE 'document:%' AND b LIKE 'project:%' AND ended_at IS NULL")}
        ready, held = [], Counter()
        for r in rows:
            why = ""
            if not allowed(self.cfg.rules, r["path"])["to_google"]:
                why = "no_rule"
            elif r["state"] == "kept_out":
                why = "secret"
            elif r["hash"] in there:
                why = "already_there"
            elif r["state"] == "new" or r["read_hash"] != r["hash"]:
                why = "not_read_yet"
            elif r["kind"] in IMAGE_SUFFIXES and r["shows"] != "paper":
                why = "picture"
            elif r["state"] != "read" or await docs._cut(r["hash"]):
                why = "unclear"
            elif HIDDEN in await docs.text(r["id"]):
                why = "secret"
            elif r["id"] in projects:
                why = "project"
            if why:
                held[why] += 1
            else:
                there.add(r["hash"])  # a second copy of it stays here
                ready.append(dict(r) | {"before": sent.get(r["path"], "")})
        return ready, held

    async def overview(self) -> dict[str, Any]:
        ready, held = await self.sort_out()
        sent = await self.app.store.fetchone("SELECT COUNT(*) AS n, MAX(at) AS at FROM archive_files")
        return {"on": self.cfg.archive, "ready": len(ready), "bytes": sum(r["size"] for r in ready), "held": dict(held), "sent": sent["n"], "last": sent["at"] or ""}

    async def _there(self, env: dict[str, str]) -> dict[str, str]:
        try:
            found = await rclone("lsjson", "-R", "--fast-list", "--files-only", "--no-mimetype", "--hash-type", "sha256", f"{REMOTE}{self.cfg.archive_folder}/files", most_s=LIST_S, env=env)
        except Missing:
            return {}  # the first time
        return {f["Path"]: (f.get("Hashes") or {}).get("sha256", "") for f in json.loads(found or b"[]")}

    async def send(self) -> dict[str, Any]:
        """Copy what may go. A file counts as sent once Google shows the same content."""
        async with self._busy:
            ready, _ = await self.sort_out()
            env = await self.app.documents.elsewhere.drive_env()
            there, stamp = await self._there(env), f"{datetime.now(UTC):%Y-%m-%d %H%M%S}"
            tried, out = {}, Counter()
            for r in ready[:MOST]:
                path = Path(r["path"])
                target = str(path.relative_to(Path.home()) if path.is_relative_to(Path.home()) else path.relative_to("/"))
                now = there.get(target)
                if now is not None and now not in (r["hash"], r["before"]):
                    out["changed_there"] += 1  # somebody edited the copy: neither may win unasked
                    continue
                try:
                    if await asyncio.to_thread(survey.fingerprint, r["path"]) != r["hash"]:
                        out["changed_here"] += 1  # it is read again first
                        continue
                    if now != r["hash"]:
                        older = f"{REMOTE}{self.cfg.archive_folder}/older versions/{stamp}/{Path(target).parent}"
                        await rclone("copyto", "--checksum", "--backup-dir", older, r["path"], f"{REMOTE}{self.cfg.archive_folder}/files/{target}", most_s=FETCH_S, env=env)
                except Exception as exc:
                    log.info("a file wasn't copied to Google Drive: %s", type(exc).__name__)
                    out["failed"] += 1
                    continue
                tried[target] = r
            there = await self._there(env) if tried else {}
            for target, r in tried.items():
                if there.get(target) == r["hash"]:
                    await self.app.store.execute("INSERT OR REPLACE INTO archive_files(path, hash, at) VALUES(?,?,?)", (r["path"], r["hash"], datetime.now(UTC).isoformat()))
                    out["sent"] += 1
                else:
                    out["failed"] += 1
            return dict(out)
