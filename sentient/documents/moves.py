"""Moving and renaming files: first a list to look at, then, after a yes, each one written down before it is done.

Nothing is ever deleted or overwritten. A file is moved only when it still holds what the list was made from, and only
inside the folders the user gave. Every list can be taken back, file by file, as long as the file wasn't changed since."""

from __future__ import annotations

import asyncio
import errno
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient.documents import survey
from sentient.store.db import new_id

MOST = 500
_BAD = re.compile(r'[\x00-\x1f/\\:*?"<>|]+')
SCHEMES = ("type_year", "sender", "year", "names")


def safe_name(text: str, most: int = 110) -> str:
    return _BAD.sub(" ", " ".join(text.split())).strip(" .")[:most].strip(" .")


class Refused(ValueError):
    """A plain sentence: why a list can't be made or carried out."""


class Moves:
    def __init__(self, app: Any) -> None:
        self.app = app

    @property
    def store(self) -> Any:
        return self.app.store

    # ------------------------------------------------------------------ making a list
    def _root(self, path: Path) -> Path:
        root = next((r for r in self.app.documents.folders() if path.is_relative_to(r)), None)
        if root is None:
            raise Refused(f"{path} lies outside the folders you gave me for documents.")
        return root

    async def plan(self, title: str, wishes: list[dict]) -> dict:
        """``wishes``: ``{doc, folder?, name?, path?}``, a folder relative to the document's own root, ``path`` which of its copies. Only a list is made."""
        rows, taken, left = [], set(), []
        for w in wishes[:MOST]:
            places = await self.store.fetchall("SELECT path, hash FROM document_places WHERE doc = ? AND source = '' ORDER BY length(path)", (str(w.get("doc") or ""),))
            if not places:
                left.append({"document": str(w.get("doc")), "why": "It isn't there any more."})
                continue
            place = next((p for p in places if p["path"] == w.get("path")), places[0])
            source = Path(place["path"])
            try:
                root = self._root(source)
            except Refused as exc:
                left.append({"document": source.name, "why": str(exc)})
                continue
            folder = root.joinpath(*[p for part in str(w.get("folder") or "").split("/") if (p := safe_name(part)) and p != ".."]) if w.get("folder") else source.parent
            stem = safe_name(str(w.get("name") or source.stem).removesuffix(source.suffix))
            target = folder / f"{stem or source.stem}{source.suffix}"
            n = 1
            while target != source and (str(target) in taken or os.path.lexists(target)):
                n += 1
                target = folder / f"{stem or source.stem} ({n}){source.suffix}"
            if target == source:
                continue
            taken.add(str(target))
            rows.append((str(w["doc"]), str(source), str(target), place["hash"]))
        if not rows:
            return {"plan": None, "files": 0, "left_out": left, "note": "There is nothing to move or rename."}
        plan, at = new_id(), _now()
        await self.store.execute("INSERT INTO file_plans(id, title, at, state) VALUES(?,?,?,'planned')", (plan, title.strip()[:120] or "Files", at))
        await self.store.db.executemany("INSERT INTO file_moves(plan, doc, source, target, hash) VALUES(?,?,?,?,?)", [(plan, *r) for r in rows])
        await self.store.db.commit()
        return {**await self.show(plan), "left_out": left}

    async def by_scheme(self, folder: str, scheme: str, names: dict[str, str]) -> dict:
        """A list for a whole folder. Only documents whose kind is known are touched; everything else stays."""
        if scheme not in SCHEMES:
            raise Refused(f"`scheme` is one of {', '.join(SCHEMES)}.")
        base = Path(folder).expanduser().resolve()
        root, wishes = self._root(base), []
        found = (await self.app.documents.listed(folder=str(base), state="read", limit=MOST))["documents"]
        for d in found:
            if d.get("type", "other") == "other":
                continue
            kind, day, sender = names.get(d["type"], d["type"]), d.get("day", ""), safe_name(d.get("sender", ""), 50)
            where = {"type_year": [kind, day[:4]], "sender": [sender or kind, day[:4]], "year": [day[:4], kind], "names": []}[scheme]
            inside = base.relative_to(root).parts
            wishes.append({"doc": d["id"], "path": d["path"], "folder": "/".join([*inside, *[w for w in where if w]]) if scheme != "names" else None,
                           "name": " ".join(p for p in (day, sender, kind, d.get("invoice_number", "")) if p) if day and (sender or d.get("invoice_number")) else None})
        return await self.plan(f"{base.name}: {scheme}", wishes) | {"looked_at": len(found)}

    async def show(self, plan: str, limit: int = 40) -> dict:
        p = await self.store.fetchone("SELECT * FROM file_plans WHERE id = ?", (plan,))
        if p is None:
            raise Refused("There is no such list.")
        rows = await self.store.fetchall("SELECT * FROM file_moves WHERE plan = ? ORDER BY id", (plan,))
        return {"plan": plan, "title": p["title"], "state": p["state"], "at": p["at"], "files": len(rows), "failed": sum(r["state"] == "failed" for r in rows),
                "moves": [{"document": r["doc"], "from": _short(r["source"]), "to": _short(r["target"]), "state": r["state"], **({"error": r["error"]} if r["error"] else {})} for r in rows[:limit]]}

    async def recent(self, limit: int = 10) -> list[dict]:
        return [await self.show(r["id"]) for r in await self.store.fetchall("SELECT id FROM file_plans WHERE state != 'dropped' ORDER BY at DESC LIMIT ?", (limit,))]

    async def drop(self, plan: str) -> bool:
        return (await self.store.execute("UPDATE file_plans SET state = 'dropped' WHERE id = ? AND state = 'planned'", (plan,))).rowcount > 0

    # ------------------------------------------------------------------ carrying it out, and taking it back
    async def carry_out(self, plan: str) -> dict:
        if (await self.store.execute("UPDATE file_plans SET state = 'done', done_at = ? WHERE id = ? AND state = 'planned'", (_now(), plan))).rowcount == 0:
            raise Refused("This list isn't waiting: it was carried out, dropped, or never made.")
        for r in await self.store.fetchall("SELECT * FROM file_moves WHERE plan = ? AND state = 'planned' ORDER BY id", (plan,)):
            await self._one(r, "doing", "done", r["source"], r["target"])
        return await self._after(plan)

    async def take_back(self, plan: str) -> dict:
        if (await self.store.execute("UPDATE file_plans SET state = 'undone', undone_at = ? WHERE id = ? AND state IN ('done', 'undone')", (_now(), plan))).rowcount == 0:
            raise Refused("This list wasn't carried out.")
        for r in await self.store.fetchall("SELECT * FROM file_moves WHERE plan = ? AND state = 'done' ORDER BY id DESC", (plan,)):
            await self._one(r, "undoing", "undone", r["target"], r["source"])
        return await self._after(plan)

    async def _after(self, plan: str) -> dict:
        shown = await self.show(plan)
        await self.app.documents.look()  # the same documents at their new places
        return shown

    async def _one(self, r: Any, now: str, then: str, source: str, target: str) -> None:
        await self.store.execute("UPDATE file_moves SET state = ?, error = '' WHERE id = ?", (now, r["id"]))
        try:
            self._root(Path(source)), self._root(Path(target))
            await asyncio.to_thread(move, source, target, r["hash"])
        except (OSError, ValueError) as exc:
            # a file that could not go back is still where the list put it, so that can be tried again
            await self.store.execute("UPDATE file_moves SET state = ?, error = ? WHERE id = ?", ("failed" if now == "doing" else "done", _plain(exc), r["id"]))
            return
        await self.store.execute("UPDATE file_moves SET state = ? WHERE id = ?", (then, r["id"]))

    async def recover(self) -> None:
        """After a crash in the middle of a move: the disk says which side of it the file is on."""
        for r in await self.store.fetchall("SELECT * FROM file_moves WHERE state IN ('doing', 'undoing')"):
            at_source, at_target = os.path.lexists(r["source"]), os.path.lexists(r["target"])
            if at_source and at_target and os.path.samefile(r["source"], r["target"]):  # linked at both, not yet taken away at one
                os.unlink(r["target"])
                at_target = False
            state = "done" if at_target and not at_source else "undone" if r["state"] == "undoing" and at_source else "failed"
            await self.store.execute("UPDATE file_moves SET state = ?, error = ? WHERE id = ?", (state, "" if state != "failed" else "Sentient stopped before this file was moved.", r["id"]))


def move(source: str, target: str, digest: str) -> None:
    """One file, never over another one: the new name is made first, and that fails when it is taken."""
    a, b = Path(source), Path(target)
    if a.is_symlink() or not a.is_file():
        raise Refused("The file isn't there any more.")
    if survey.fingerprint(source) != digest:
        raise Refused("The file was changed since.")
    made = [p for p in (b.parent, *b.parent.parents) if not p.exists()]
    b.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(a, b, follow_symlinks=False)
    except OSError:
        for p in made:
            p.rmdir()
        raise
    os.unlink(a)


def _plain(exc: Exception) -> str:
    return "A file with that name is already there." if isinstance(exc, FileExistsError) else str(exc) if isinstance(exc, Refused) else (
        "The new place is on another disk, and files are only moved within one." if getattr(exc, "errno", None) == errno.EXDEV
        else f"The system refused it: {getattr(exc, 'strerror', None) or type(exc).__name__}.")


def _short(path: str) -> str:
    home = str(Path.home())
    return f"~{path[len(home):]}" if path.startswith(home + os.sep) else path


def _now() -> str:
    return datetime.now(UTC).isoformat()
