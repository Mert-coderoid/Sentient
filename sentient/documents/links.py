"""Ties between documents, people, organisations, products, projects, mails and duties.

What is written there ties by itself: the same invoice number, the same full name. A name that is only alike becomes a
suggestion ("maybe") that counts once the user agrees. Nothing is deleted: a tie that was wrong ends, with who ended it, and
the same one isn't made again."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient.documents.details import fold
from sentient.store.db import new_id

ALIKE = 0.75
NEARLY, RUN, ENOUGH = 0.8, 5, 20  # share of common runs of five words; papers with fewer runs say too little to compare
TWINS = ("same_words", "nearly_same")
_LEGAL = re.compile(r"\b(?:gmbh|mbh|ag|kg|co|ohg|ug|se|ev|e\.? ?v|inc|ltd|llc|limited|a\.? ?ş|a\.? ?s|ltd\.? ?şti|şti|san|tic|ve|und|and|haftungsbeschrankt|deutschland)\b\.?")
NUMBERS = ("invoice_number", "order_number", "customer_number", "contract_number", "serial_number")
ROLES = {"sender": ("organisation", "from"), "recipient": ("person", "for"), "product": ("product", "about")}
KINDS = ("person", "organisation", "product", "project", "place", "event")


def core(name: str) -> str:
    """A name without its legal form, accents and punctuation."""
    return " ".join(re.sub(r"[^\w ]+", " ", _LEGAL.sub(" ", fold(name))).split()) or fold(name)


def alike(a: str, b: str) -> float:
    x, y = set(core(a).split()), set(core(b).split())
    return len(x & y) / len(x | y) if x and y else 0.0


def twins(texts: dict[str, str]) -> dict[tuple[str, str], tuple[str, int]]:
    """Papers that say the same in another file, and those that nearly do: ``{(a, b): (relation, percent)}``."""
    runs = {}
    for doc, text in texts.items():
        words = re.findall(r"\w+", text.casefold())
        if len(words) >= ENOUGH + RUN:
            runs[doc] = (words, {tuple(words[i:i + RUN]) for i in range(len(words) - RUN + 1)})
    out, docs = {}, sorted(runs)
    for n, a in enumerate(docs):
        for b in docs[n + 1:]:
            (words, one), (others, two) = runs[a], runs[b]
            if min(len(one), len(two)) < NEARLY * max(len(one), len(two)):
                continue
            if words == others:
                out[a, b] = ("same_words", 100)
            elif (share := len(one & two) / len(one | two)) >= NEARLY:
                out[a, b] = ("nearly_same", min(99, int(100 * share)))
    return out


class Links:
    def __init__(self, app: Any) -> None:
        self.app = app

    @property
    def store(self) -> Any:
        return self.app.store

    async def tie(self, a: str, b: str, relation: str, origin: str, why: str = "") -> bool:
        """False when it is there already, or the user ended the same tie before."""
        if a == b:
            return False
        for r in await self.store.fetchall("SELECT id, origin, ended_at, ended_by FROM links WHERE (a = ? AND b = ? OR a = ? AND b = ?) AND relation = ?", (a, b, b, a, relation)):
            if r["ended_at"] is None:
                if r["origin"] == "maybe" and origin != "maybe":
                    await self.store.execute("UPDATE links SET origin = ?, at = ? WHERE id = ?", (origin, _now(), r["id"]))
                    return True
                return False
            if r["ended_by"] == "user" and origin != "user":
                return False
        await self.store.execute("INSERT INTO links(a, b, relation, origin, why, at) VALUES(?,?,?,?,?,?)", (a, b, relation, origin, why[:300], _now()))
        return True

    async def untie(self, link: int, by: str = "user") -> bool:
        return (await self.store.execute("UPDATE links SET ended_at = ?, ended_by = ? WHERE id = ? AND ended_at IS NULL", (_now(), by, link))).rowcount > 0

    async def agree(self, link: int) -> bool:
        return (await self.store.execute("UPDATE links SET origin = 'user', at = ? WHERE id = ? AND ended_at IS NULL", (_now(), link))).rowcount > 0

    # ------------------------------------------------------------------ things
    async def thing(self, kind: str, name: str, origin: str) -> str:
        """The one with this name, made when there is none. One that is only alike stays apart, with a suggestion."""
        name = " ".join(name.split())[:120]
        row = await self.store.fetchone("SELECT id, merged_into FROM things WHERE kind = ? AND fold = ?", (kind, core(name)))
        if row:
            return row["merged_into"] or row["id"]
        new = new_id()
        await self.store.execute("INSERT INTO things(id, kind, name, fold, origin, at) VALUES(?,?,?,?,?,?)", (new, kind, name, core(name), origin, _now()))
        for r in await self.store.fetchall("SELECT id, name FROM things WHERE kind = ? AND merged_into IS NULL AND id != ?", (kind, new)):
            if alike(name, r["name"]) >= ALIKE:
                await self.tie(f"thing:{new}", f"thing:{r['id']}", "same_as", "maybe", f"{name} ~ {r['name']}")
        return new

    async def merge(self, one: str, into: str) -> bool:
        rows = {r["id"]: r for r in await self.store.fetchall("SELECT id, kind FROM things WHERE id IN (?, ?) AND merged_into IS NULL", (one, into))}
        if len(rows) != 2 or rows[one]["kind"] != rows[into]["kind"]:
            return False
        await self.store.execute("UPDATE things SET merged_into = ? WHERE id = ? OR merged_into = ?", (into, one, one))
        return True

    async def split(self, one: str) -> bool:
        """Undo a merge: its own ties were never rewritten, so they are all there."""
        return (await self.store.execute("UPDATE things SET merged_into = NULL WHERE id = ?", (one,))).rowcount > 0

    async def _named(self, name: str) -> list[str]:
        wanted = core(name)
        rows = await self.store.fetchall("SELECT id, merged_into, fold FROM things")
        found = {r["merged_into"] or r["id"] for r in rows if wanted and f" {wanted} " in f" {r['fold']} "}
        return [r["id"] for r in rows if (r["merged_into"] or r["id"]) in found]

    # ------------------------------------------------------------------ what the documents say
    async def by_number(self, doc: str) -> int:
        """Documents that carry the same number belong together."""
        n = 0
        for f in await self.store.fetchall(f"SELECT name, value FROM document_fields WHERE doc = ? AND ended_at IS NULL AND name IN ({','.join('?' * len(NUMBERS))})", (doc, *NUMBERS)):
            if f["name"] == "customer_number" or len(re.sub(r"\W", "", f["value"])) < 5:
                continue  # a customer number ties a company's whole mail together, a short one means nothing
            for o in await self.store.fetchall("SELECT DISTINCT doc FROM document_fields WHERE value = ? AND name = ? AND doc != ? AND ended_at IS NULL LIMIT 20", (f["value"], f["name"], doc)):
                n += await self.tie(f"document:{doc}", f"document:{o['doc']}", "same_matter", "source", f"{f['name']} {f['value']}")
        return n

    async def by_words(self, texts: dict[str, str]) -> None:
        """Tie the papers that say the same, and end such ties that no longer hold."""
        found = {(f"document:{a}", f"document:{b}"): what for (a, b), what in (await asyncio.to_thread(twins, texts)).items()}
        for r in await self.store.fetchall("SELECT id, a, b, relation FROM links WHERE ended_at IS NULL AND relation IN (?, ?)", TWINS):
            if found.get((r["a"], r["b"]), ("",))[0] != r["relation"]:
                await self.untie(r["id"], "rule")
        for (a, b), (relation, percent) in found.items():
            await self.tie(a, b, relation, "source", f"{percent} % the same words")

    async def by_fields(self, doc: str, fields: dict[str, dict]) -> None:
        for name, (kind, relation) in ROLES.items():
            if f := fields.get(name):
                await self.tie(f"document:{doc}", f"thing:{await self.thing(kind, f['value'], f['origin'])}", relation, f["origin"], f["quote"] or f["value"])

    async def to_project(self, doc: str, text: str, path: str, parties: str = "") -> None:
        """A file inside a project's folder is the project's, and so is one from or to the client (``parties``, when they are
        known for certain). One that only names a client is a suggestion."""
        projects = self.app.worklog.projects()
        if own := projects.of(Path(path)):
            await self.tie(f"document:{doc}", f"project:{own}", "belongs_to", "source", "lies in its folder")
        elif theirs := self.app.signals._client(projects)(parties):
            await self.tie(f"document:{doc}", f"project:{theirs}", "belongs_to", "source", "the client sent it or got it")
        elif named := self.app.signals._client(projects)(text):
            await self.tie(f"document:{doc}", f"project:{named}", "belongs_to", "maybe", "names the client")

    # ------------------------------------------------------------------ reading them
    async def of(self, node: str, limit: int = 30) -> list[dict]:
        """What something is tied to, as the user would name it."""
        ids = [node]
        if node.startswith("thing:"):
            ids += [f"thing:{r['id']}" for r in await self.store.fetchall("SELECT id FROM things WHERE merged_into = ?", (node[6:],))]
        marks = ",".join("?" * len(ids))
        rows = await self.store.fetchall(f"SELECT * FROM links WHERE ended_at IS NULL AND (a IN ({marks}) OR b IN ({marks})) ORDER BY id DESC LIMIT ?", (*ids, *ids, limit))
        return [{"link": r["id"], "to": (o := r["b"] if r["a"] in ids else r["a"]), "name": await self.name(o), "relation": r["relation"], "origin": r["origin"], "why": r["why"], "at": r["at"][:10]}
                for r in rows]

    async def name(self, node: str) -> str:
        kind, _, rest = node.partition(":")
        sql = {"document": "SELECT name AS n FROM documents WHERE id = ?", "thing": "SELECT COALESCE((SELECT name FROM things m WHERE m.id = t.merged_into), name) AS n FROM things t WHERE id = ?",
               "duty": "SELECT text AS n FROM signals WHERE key = ?"}.get(kind)
        row = await self.store.fetchone(sql, (rest,)) if sql else None
        return (row["n"] if row else rest)[:160]

    async def there(self, node: str) -> bool:
        kind, _, rest = node.partition(":")
        sql = {"document": "SELECT 1 FROM documents WHERE id = ?", "duty": "SELECT 1 FROM signals WHERE key = ?"}.get(kind)
        return bool(sql and await self.store.fetchone(sql, (rest,)))

    async def documents_about(self, name: str) -> set[str]:
        """Documents tied to a thing or project of that name, and those that share a number with them."""
        nodes = {f"thing:{i}" for i in await self._named(name)}
        rows = await self.store.fetchall("SELECT a, b, relation FROM links WHERE ended_at IS NULL AND origin != 'maybe'")
        nodes |= {n for r in rows for n in (r["a"], r["b"]) if n.startswith("project:") and core(name) and core(name) in core(n[8:])}
        docs = {o for r in rows for one, o in ((r["a"], r["b"]), (r["b"], r["a"])) if one in nodes and o.startswith("document:")}
        docs |= {o for r in rows if r["relation"] == "same_matter" for one, o in ((r["a"], r["b"]), (r["b"], r["a"])) if one in docs and o.startswith("document:")}
        return {d[9:] for d in docs}

    async def suggestions(self, limit: int = 20) -> list[dict]:
        return [{"link": r["id"], "a": r["a"], "b": r["b"], "a_name": await self.name(r["a"]), "b_name": await self.name(r["b"]), "relation": r["relation"], "why": r["why"]}
                for r in await self.store.fetchall("SELECT * FROM links WHERE ended_at IS NULL AND origin = 'maybe' ORDER BY id DESC LIMIT ?", (limit,))]


def _now() -> str:
    return datetime.now(UTC).isoformat()
