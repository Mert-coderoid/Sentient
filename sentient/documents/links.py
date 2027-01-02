"""Ties between documents, people, organisations, products, projects, mails and duties.

What is written there ties by itself: the same number given by the same firm, the same full name with its legal form. What is
only alike, or a number whose giver nobody knows, becomes a suggestion ("maybe") that counts once the user agrees. Each tie
keeps the grounds it rests on and holds while one of them does, so a corrected sender takes its ties along and leaves the
others. Nothing is deleted: a tie that is over stays with who ended it, and one the user ended isn't made again."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient.documents.details import fold
from sentient.photos import MARKS
from sentient.store.db import new_id

ALIKE = 0.75
NEARLY, RUN, ENOUGH = 0.8, 5, 20  # share of common runs of five words; papers with fewer runs say too little to compare
TWINS = ("same_words", "nearly_same")
# ``G.m.b.H.``, ``e. V.`` and ``A.Ş.`` become one word each before they are looked up
_DOTTED = re.compile(r"\bg\.? ?m\.? ?b\.? ?h\b\.?|\b([ea])\.? ?([vks])\b\.?")
_FORMS = {"gmbh": "gmbh", "mbh": "gmbh", "ag": "ag", "aktiengesellschaft": "ag", "kg": "kg", "ohg": "ohg", "ug": "ug", "gbr": "gbr", "ek": "ek", "ev": "ev", "se": "se", "inc": "inc",
          "incorporated": "inc", "ltd": "ltd", "limited": "ltd", "sti": "ltd", "llc": "llc", "plc": "plc", "bv": "bv", "srl": "srl", "sarl": "sarl", "as": "as",
          "deutschland": "de", "germany": "de", "turkiye": "tr", "turkey": "tr", "osterreich": "at", "austria": "at", "schweiz": "ch", "switzerland": "ch"}  # a firm's branch in a country is a firm of its own
_COUNTRIES = {"de", "tr", "at", "ch"}
_FILLERS = frozenset({"co", "und", "and", "ve", "san", "tic", "haftungsbeschrankt"})
NUMBERS = ("invoice_number", "order_number", "customer_number", "contract_number", "serial_number")
ROLES = {"sender": ("organisation", "from"), "recipient": ("person", "for"), "product": ("product", "about")}
STRENGTH = {"maybe": 0, "guess": 1, "model": 2, "source": 3, "user": 4}
KINDS = ("person", "organisation", "product", "project", "place", "event")


def named(name: str) -> tuple[str, str]:
    """A name without accents and punctuation, and apart from it the legal form and country at its end: Orion GmbH and Orion AG
    are two firms, and "Orion" may be either."""
    words = re.sub(r"[^\w ]+", " ", _DOTTED.sub(lambda m: f"{m[1]}{m[2]} " if m[1] else "gmbh ", fold(name))).split()
    end = len(words)
    while end > 1 and (words[end - 1] in _FORMS or words[end - 1] in _FILLERS):
        end -= 1
    return " ".join(words[:end]) or fold(name), " ".join(sorted({_FORMS[w] for w in words[end:] if w in _FORMS}))


def core(name: str) -> str:
    return named(name)[0]


def may_be(form: str, other: str) -> bool:
    """Whether two legal forms leave it open that it is one firm: the same, or not said on one side. The country counts apart."""
    a, b = set(form.split()), set(other.split())
    return all(not x or not y or x == y for x, y in ((a - _COUNTRIES, b - _COUNTRIES), (a & _COUNTRIES, b & _COUNTRIES)))


def alike(a: str, b: str) -> float:
    """How much of two names is the same. Two different legal forms are two firms, however alike the rest is."""
    (one, form), (two, other) = named(a), named(b)
    x, y = set(one.split()), set(two.split())
    return len(x & y) / len(x | y) if x and y and may_be(form, other) else 0.0


def same_name(a: str, b: str) -> bool | None:
    """None when it can't be told from the names."""
    return True if named(a) == named(b) else None if alike(a, b) >= ALIKE else False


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

    async def tie(self, a: str, b: str, relation: str, origin: str, why: str = "", ground: str = "") -> bool:
        """Tie two, or give a tie one more ground. False when nothing new came of it, or the user ended the same tie before."""
        if a == b:
            return False
        ground, link = ground or origin, None
        for r in await self.store.fetchall("SELECT id, origin, ended_at, ended_by FROM links WHERE (a = ? AND b = ? OR a = ? AND b = ?) AND relation = ?", (a, b, b, a, relation)):
            if r["ended_at"] is None:
                link = r
            elif r["ended_by"] == "user" and origin != "user":
                return False
        new = link is None
        number = (await self.store.execute("INSERT INTO links(a, b, relation, origin, why, at) VALUES(?,?,?,?,?,?)", (a, b, relation, origin, why[:300], _now()))).lastrowid if new else link["id"]
        await self.store.execute(
            "INSERT INTO link_grounds(link, ground, origin, why, at) VALUES(?,?,?,?,?) ON CONFLICT(link, ground) DO UPDATE SET origin = excluded.origin, why = excluded.why,"
            " at = CASE WHEN ended_at IS NULL THEN at ELSE excluded.at END, ended_at = NULL", (number, ground, origin, why[:300], _now()))
        return new or STRENGTH[await self._weigh(number)] > STRENGTH[link["origin"]]

    async def _weigh(self, link: int) -> str:
        """A tie is as sure as the best ground it still has; without one it is over."""
        rows = await self.grounds(link)
        if not rows:
            await self.untie(link, "source")
            return "maybe"
        best = max(rows, key=lambda r: STRENGTH[r["origin"]])
        await self.store.execute("UPDATE links SET origin = ?, why = ? WHERE id = ?", (best["origin"], best["why"], link))
        return best["origin"]

    async def grounds(self, link: int) -> list[dict]:
        return [dict(r) for r in await self.store.fetchall("SELECT ground, origin, why, at FROM link_grounds WHERE link = ? AND ended_at IS NULL ORDER BY ground", (link,))]

    async def rests_on(self, node: str, kind: str, now: list[tuple[str, str, str, str, str]]) -> None:
        """All that ``node`` is tied by on grounds of one ``kind`` ("field:", "number:", ...): what holds now, as ``(other, relation,
        origin, why, ground)``. Grounds of that kind that are gone end, and the ties that had no other."""
        for other, relation, origin, why, ground in now:
            await self.tie(node, other, relation, origin, why, ground)
        holds = {(other, relation, ground) for other, relation, _, _, ground in now}
        for r in await self.store.fetchall(
                "SELECT l.id, l.a, l.b, l.relation, g.ground FROM links l JOIN link_grounds g ON g.link = l.id WHERE l.ended_at IS NULL AND g.ended_at IS NULL AND (l.a = ? OR l.b = ?)"
                " AND substr(g.ground, 1, ?) = ?", (node, node, len(kind), kind)):
            if (r["b"] if r["a"] == node else r["a"], r["relation"], r["ground"]) not in holds:
                await self.store.execute("UPDATE link_grounds SET ended_at = ? WHERE link = ? AND ground = ?", (_now(), r["id"], r["ground"]))
                await self._weigh(r["id"])

    async def untie(self, link: int, by: str = "user") -> bool:
        return (await self.store.execute("UPDATE links SET ended_at = ?, ended_by = ? WHERE id = ? AND ended_at IS NULL", (_now(), by, link))).rowcount > 0

    async def agree(self, link: int) -> bool:
        r = await self.store.fetchone("SELECT a, b, relation, origin FROM links WHERE id = ? AND ended_at IS NULL", (link,))
        if r is None:
            return False
        await self.tie(r["a"], r["b"], r["relation"], "user", "the user said so")
        return True

    async def older_ties(self) -> None:
        """Ties made before they kept their grounds get the one their kind rests on, and names are read the way they are now."""
        for r in await self.store.fetchall("SELECT id, name, fold, form FROM things"):
            if named(r["name"]) != (r["fold"], r["form"]):
                await self.store.execute("UPDATE things SET fold = ?, form = ? WHERE id = ?", (*named(r["name"]), r["id"]))
        await self.store.execute(
            "INSERT OR IGNORE INTO link_grounds(link, ground, origin, why, at) SELECT id, CASE WHEN origin = 'user' THEN 'user' WHEN relation = 'from' THEN 'field:sender' WHEN relation = 'for' THEN 'field:recipient'"
            " WHEN relation = 'about' THEN 'field:product' WHEN relation = 'same_matter' THEN 'number:' || why WHEN relation = 'belongs_to' THEN 'project:' WHEN relation IN ('same_words', 'nearly_same') THEN 'words'"
            " ELSE origin END, origin, why, at FROM links WHERE ended_at IS NULL AND id NOT IN (SELECT link FROM link_grounds)")

    # ------------------------------------------------------------------ things
    async def thing(self, kind: str, name: str, origin: str) -> str:
        """The one with this name, made when there is none. One that is only alike stays apart, with a suggestion."""
        name = " ".join(name.split())[:120]
        fold_, form = named(name)
        row = await self.store.fetchone("SELECT id, merged_into FROM things WHERE kind = ? AND fold = ? AND form = ?", (kind, fold_, form))
        if row:
            return row["merged_into"] or row["id"]
        new = new_id()
        await self.store.execute("INSERT INTO things(id, kind, name, fold, form, origin, at) VALUES(?,?,?,?,?,?,?)", (new, kind, name, fold_, form, origin, _now()))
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
        wanted, form = named(name)
        rows = await self.store.fetchall("SELECT id, merged_into, fold, form FROM things ORDER BY rowid")
        found = {r["merged_into"] or r["id"] for r in rows if wanted and f" {wanted} " in f" {r['fold']} " and may_be(form, r["form"])}
        return [r["id"] for r in rows if (r["merged_into"] or r["id"]) in found]

    async def _same_firm(self, a: str, b: str) -> bool | None:
        """The names say it, or the user did when they made two names one."""
        if (said := same_name(a, b)) is not True:
            rows = await self.store.fetchall("SELECT fold, form, COALESCE(merged_into, id) AS one FROM things WHERE kind = 'organisation'")
            one, two = ({r["one"] for r in rows if (r["fold"], r["form"]) == named(n)} for n in (a, b))
            return True if one & two else said
        return True

    # ------------------------------------------------------------------ what the documents say
    async def by_number(self, doc: str) -> None:
        """Documents with the same number belong together when the same firm gave it: every firm counts from one."""
        now, mine = [], (await self.app.documents.fields([doc]))[doc]
        for name in NUMBERS:
            value = mine.get(name, {}).get("value", "")
            if name == "customer_number" or len(re.sub(r"\W", "", value)) < 5:
                continue  # a customer number ties a company's whole mail together, a short one means nothing
            others = [r["doc"] for r in await self.store.fetchall("SELECT DISTINCT doc FROM document_fields WHERE value = ? AND name = ? AND doc != ? AND ended_at IS NULL ORDER BY doc LIMIT 200", (value, name, doc))]
            for other, theirs in (await self.app.documents.fields(others)).items():
                if origin := await self._one_giver(name, mine, theirs):
                    now.append((f"document:{other}", "same_matter", origin, f"{name} {value}", f"number:{name} {value}"))
        await self.rests_on(f"document:{doc}", "number:", now)

    async def _one_giver(self, number: str, mine: dict, theirs: dict) -> str:
        """Whether one firm gave both papers their number: ``source``, ``maybe``, or "" when two firms did."""
        (a, to_a), (b, to_b) = (tuple(f.get(k, {}).get("value", "") for k in ("sender", "recipient")) for f in (mine, theirs))
        if a and b:
            if (same := await self._same_firm(a, b)) or (to_a and to_b and await self._same_firm(a, to_b) and await self._same_firm(b, to_a)):  # an order answers an offer
                return "source"
            return "maybe" if same is None or number == "serial_number" else ""  # a maker's card and a shop's bill name one device
        customer = mine.get("customer_number", {}).get("value")
        return "source" if customer and customer == theirs.get("customer_number", {}).get("value") else "maybe"

    async def by_words(self, texts: dict[str, str]) -> None:
        """Tie the papers that say the same, and end such ties that no longer hold."""
        found = {(f"document:{a}", f"document:{b}"): what for (a, b), what in (await asyncio.to_thread(twins, texts)).items()}
        for r in await self.store.fetchall("SELECT id, a, b, relation FROM links WHERE ended_at IS NULL AND relation IN (?, ?)", TWINS):
            if found.get((r["a"], r["b"]), ("",))[0] != r["relation"]:
                await self.store.execute("UPDATE link_grounds SET ended_at = ? WHERE link = ? AND ground = 'words'", (_now(), r["id"]))
                await self._weigh(r["id"])
        for (a, b), (relation, percent) in found.items():
            await self.tie(a, b, relation, "source", f"{percent} % the same words", "words")

    async def by_fields(self, doc: str, fields: dict[str, dict]) -> None:
        now = []
        for name, (kind, relation) in ROLES.items():
            if f := fields.get(name):
                kind = "organisation" if kind == "person" and named(f["value"])[1] else kind
                now.append((f"thing:{await self.thing(kind, f['value'], f['origin'])}", relation, f["origin"], f["quote"] or f["value"], f"field:{name}"))
        await self.rests_on(f"document:{doc}", "field:", now)

    async def to_project(self, doc: str, text: str, path: str, parties: str = "") -> None:
        """A file inside a project's folder is the project's, and so is one from or to the client (``parties``, when they are
        known for certain). One that only names a client is a suggestion."""
        projects, now = self.app.worklog.projects(), []
        if own := projects.of(Path(path)) if path else "":
            now = [(f"project:{own}", "belongs_to", "source", "lies in its folder", "project:folder")]
        elif theirs := self.app.signals._client(projects)(parties):
            now = [(f"project:{theirs}", "belongs_to", "source", "the client sent it or got it", "project:party")]
        elif wanted := self.app.signals._client(projects)(text):
            now = [(f"project:{wanted}", "belongs_to", "maybe", "names the client", "project:named")]
        await self.rests_on(f"document:{doc}", "project:", now)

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
                for r in await self.store.fetchall(f"SELECT * FROM links WHERE ended_at IS NULL AND origin = 'maybe' ORDER BY a IN (SELECT 'document:' || id FROM documents WHERE kind IN ({MARKS})), id DESC LIMIT ?", (limit,))]


def _now() -> str:
    return datetime.now(UTC).isoformat()
