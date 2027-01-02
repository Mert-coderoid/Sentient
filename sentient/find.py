"""One search over everything Sentient may read on this computer: for the user's own screen, and for the chat (``ask_tools``).

Each source is asked with the search it already has (the mail server's own for mail, words for sessions, chats, phone
messages and the calendar, words and meaning elsewhere) and the lists are put in one order. Of its own it keeps only the
meaning of notes and tasks, by their content, so that nothing unchanged is embedded twice. Nothing waits for the local
model: what it hasn't read yet is found by its words. The same items tell what is new since the user last looked and where
each project was left off."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterable
from contextlib import suppress
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from itertools import zip_longest
from pathlib import Path
from typing import Any

import httpx

from sentient.folders.service import content_words, excerpt
from sentient.outgoing.secret_text import mask
from sentient.signals import talks
from sentient.signals.judge import ModelAway, NotJudged, translate
from sentient.signals.readers import Everything, Mailbox, _hash
from sentient.signals.texts import language_name
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog import readers
from sentient.worklog.readers import Unavailable

log = logging.getLogger(__name__)
_fold = lru_cache(1024)(talks._fold)  # the same notes are compared for every question and every wording

LOOKED = "find.looked_at"
EACH, MOST, WAIT_S, TEXT_CHARS, RRF = 20, 60, 45.0, 400, 10
NEWS_DAYS, NEWS_EACH, LEFT_DAYS, LEFT_PROJECTS = 14, 30, 30, 8
OPENED_CHARS = 200_000
AROUND = 15  # messages before and after the one that was found
SAYS_WHERE = {"file", "meeting", "document", "note", "task", "commit", "session", "mail", "phone"}  # its original can be opened
BY_MEANING = {"file", "memory", "meeting", "document", "duty", "event", "note", "task", "photo"}  # these searches answer with the nearest, also when nothing fits
TRANSLATE_S = 3.0  # for all languages together
PHOTOS = 6  # of them in the search over everything
LONG_ENOUGH = 40  # shorter words are the same by chance
NEAR, FUSED, WORDINGS, LEARN_AT_ONCE, LEARN_MOST = 0.45, 60, 3, 4, 48  # what is closer than NEAR counts; FUSED as in the other searches by words and meaning
AT_ONCE = {"session", "commit", "mail", "photo"}  # read where they are, in seconds: once for all wordings
MEANINGS = "CREATE TABLE IF NOT EXISTS find_meanings (hash TEXT PRIMARY KEY, model TEXT NOT NULL, vector BLOB NOT NULL)"


@dataclass
class Ask:
    words: list[str]
    query: str
    since: str = ""  # first and last day, as YYYY-MM-DD
    until: str = ""
    project: str = ""
    person: str = ""
    vector: bytes | None = None  # what the question means; None: words only
    others: list[list[str]] = field(default_factory=list)  # the other wordings, for the sources that are slow to read


@dataclass
class Item:
    source: str
    kind: str  # which one of its source: an app, who spoke, open or closed
    title: str
    text: str
    at: str = ""  # when it was written, or the day it is about
    project: str = ""
    person: str = ""
    private: bool = False  # no model elsewhere gets it unasked
    mine: bool = False  # the user wrote it
    kept: bool = False  # not for a model either when the user asks: nobody lifted this
    open: dict = field(default_factory=dict)  # how the window gets to the original
    id: str = ""  # which record of its source it is, the same for every question
    same_in: list[dict] = field(default_factory=list)  # ``{source, id}`` of records of other sources that only repeat it


def _record(item: Item) -> str:
    """The thing behind an item, where two sources tell of it: the event of a commit or mail names the commit or mail."""
    if item.source == "commit":
        return f"commit:{item.open['commit'][1][:7]}"
    if item.source == "mail":
        return f"mail:{_hash(item.id)}"
    if item.source == "event" and (parts := item.id.split(":"))[0] in ("commit", "mail") and len(parts) > 1:
        return f"commit:{parts[1][:7]}" if parts[0] == "commit" else f"mail:{parts[-1]}"
    return ""


def _may_repeat(a: Item, b: Item) -> bool:
    """Whether the same words in both can be one thing told twice: from two sources, and of nobody and nothing different."""
    return ((a.source, a.kind if a.source == "event" else "") != (b.source, b.kind if b.source == "event" else "") and a.kept == b.kept
            and all(not x or not y or x.lower() == y.lower() for x, y in ((a.person, b.person), (a.project, b.project))))


def passage_id(file: str, heading: str, text: str) -> str:
    """A passage of a file: its number in the index changes with every new reading, its words don't."""
    return f"{file}#{_hash(f'{heading}{chr(10)}{text}')}"


class Find:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.sources: dict[str, Callable[[Ask], Awaitable[list[Item]]]] = {
            "file": self._files, "memory": self._memories, "duty": self._duties, "event": self._events, "calendar": self._calendar,
            "chat": self._chats, "meeting": self._meetings, "phone": self._phone, "session": self._sessions, "mail": self._mails,
            "document": self._documents, "note": self._notes, "task": self._tasks, "commit": self._commits,
            "photo": self._photos,
        }
        self._said_in: OrderedDict[tuple[str, str], str] = OrderedDict()  # (question, language) -> its translation, "" when there is none

    # ------------------------------------------------------------------ searching
    async def search(self, query: str, *, since: str = "", until: str = "", project: str = "", person: str = "", sources: Iterable[str] = (), also: Iterable[str] = (), local: bool = False) -> dict:
        """``{results, searched, unavailable, off}``: a source that couldn't be read is named, never taken for empty. ``near``:
        the result holds none of the words and is only the closest in meaning, which something always is. ``also``: the same
        question in other words or languages; each counts where it finds the thing best. ``local``: without them, let the model on
        this computer translate the question."""
        ask = Ask(content_words(query) or query.lower().split(), query.strip(), since, until, project.strip(), person.strip().lower())
        also = list(also) or (await self.translated(ask.query) if local else [])
        asks = [ask, *(replace(ask, words=w, query=a.strip()) for a in also[:WORDINGS] if ask.query and (w := content_words(a)) and w != ask.words)]
        named = not ask.words and bool(ask.person)
        if named:  # only a person: the newest with them of each source in turn, or the one with the most entries hides the rest
            ask.words, ask.query = ask.person.split(), ask.person
        wanted = [s for s in self.sources if s in set(sources) or not sources]
        on = [s for s in wanted if self._on(s)]
        out: dict[str, Any] = {"results": [], "searched": [], "unavailable": {}, "off": [s for s in wanted if s not in on]}

        for a, vector in zip(asks, await self._meaning([a.query for a in asks]) if ask.query and BY_MEANING & set(on) else [], strict=False):
            a.vector = vector

        whole: dict[tuple[str, str], str] = {}

        async def one(source: str, ask: Ask) -> list[Item]:
            try:
                found = await asyncio.wait_for(self.sources[source](ask), WAIT_S)
            except TimeoutError:
                out["unavailable"][source] = "It took too long."
                return []
            except Unavailable as exc:
                out["unavailable"][source] = str(exc)
                return []
            except Exception as exc:
                log.exception("searching %s failed", source)
                out["unavailable"][source] = type(exc).__name__
                return []
            if source not in out["searched"]:
                out["searched"].append(source)
            found = [i for i in found if self._fits(i, ask)][:EACH]
            whole.update({(source, i.id): " ".join((i.text or i.title).lower().split()) for i in found})
            return [replace(i, text=self._cut(i.text, ask)) for i in found]  # secrets go out of the whole text first

        every = replace(ask, others=[a.words for a in asks[1:]])
        jobs = [(s, a) for s in on for a in ([every] if s in AT_ONCE else asks)] if ask.query else []
        scored: dict[tuple[str, str], tuple[float, str, Item]] = {}
        for (source, a), items in zip(jobs, await asyncio.gather(*(one(*j) for j in jobs)), strict=True):
            for rank, item in enumerate(sorted(items, key=lambda i: i.at, reverse=True) if named else items):
                key, score = (item.source, item.id), max(self._score(item, x, rank) for x in (asks if source in AT_ONCE else [a]))
                if key not in scored or score > scored[key][0]:
                    scored[key] = (score, item.at, item)
        best = sorted(scored.values(), key=lambda s: s[:2], reverse=True)
        out["results"] = [asdict(i) | {"score": round(score, 5), "near": i.source in BY_MEANING and not any(self._held(i, a) for a in asks)} for score, _, i in self._once(best, whole)[:MOST]]
        return out

    @staticmethod
    def _once(found: list[tuple[float, str, Item]], whole: dict[tuple[str, str], str]) -> list[tuple[float, str, Item]]:
        """One record that two sources tell of is one result, and so are words that a second source only repeats. Two records of one
        source stay two, whatever they say: two people may write the same, and two papers may begin alike. The one whose original can
        be opened stands for both and names the other. ``whole``: the uncut words of each."""
        out: list[tuple[float, str, Item]] = []
        records: dict[str, int] = {}
        words: dict[str, list[int]] = {}
        for score, at, item in found:
            record, said = _record(item), whole[item.source, item.id]
            n = records.get(record) if record else None
            if n is None and len(said) >= LONG_ENOUGH:
                n = next((n for n in words.get(said, []) if _may_repeat(item, out[n][2])), None)
            if n is None:
                n = len(out)
                out.append((score, at, item))
                words.setdefault(said, []).append(n)
            else:
                best, when, other = out[n]
                if not SAYS_WHERE & set(other.open) and SAYS_WHERE & set(item.open):
                    when, item, other = at, other, item
                out[n] = (best, when, replace(other, same_in=[*other.same_in, *item.same_in, {"source": item.source, "id": item.id}]))
            if record:
                records[record] = n
        return out

    async def translated(self, query: str) -> list[str]:
        """The question in the other languages the user's texts are in. Best effort: a search never fails or waits long for it."""
        cfg = self.app.config.signals
        if not cfg.translator_url or not re.search(r"[^\W\d_]{3}", query) or len(query) > 200:
            return []
        out = []
        with suppress(TimeoutError, ModelAway, Unavailable):
            async with asyncio.timeout(TRANSLATE_S), httpx.AsyncClient(trust_env=False) as client:
                for language in cfg.search_languages:  # nobody knows which one the question is in
                    if (query, language) not in self._said_in:
                        try:
                            self._said_in[query, language] = await translate(client, self.app.signals._here(cfg.translator_url), query, language_name(language))
                        except NotJudged:  # also when it gives the question back, which is in that language then
                            self._said_in[query, language] = ""
                        if len(self._said_in) > 500:
                            self._said_in.popitem(last=False)
                    if said := self._said_in[query, language]:
                        out.append(said)
        return out

    async def _meaning(self, texts: list[str]) -> list[bytes | None]:
        from sentient.memory.vectors import pack

        try:
            return [pack(v) for v in await self.app.llm.embed(texts)]
        except Exception as exc:  # words go on without it
            log.info("searching by words only: %s", type(exc).__name__)
            return [None] * len(texts)

    def _on(self, source: str) -> bool:
        cfg = self.app.config
        return {"meeting": cfg.meeting_texts.enabled, "document": cfg.documents.enabled, "photo": cfg.photos.enabled and cfg.documents.enabled, "phone": cfg.handset.enabled, "session": cfg.worklog.enabled,
                "note": cfg.worklog.enabled and bool(cfg.worklog.joplin_db), "task": cfg.worklog.enabled and bool(cfg.worklog.odoo_database), "commit": cfg.worklog.enabled,
                "mail": cfg.signals.enabled and bool(cfg.signals.mail_account or cfg.signals.more_mail_accounts)}.get(source, True)

    def _fits(self, item: Item, ask: Ask) -> bool:
        day = self._day(item.at)
        if (ask.since or ask.until) and not ((ask.since or "0") <= day <= (ask.until or "9999") and day):
            return False
        if ask.project and item.project.lower() != ask.project.lower():
            return False
        return not ask.person or all(w in _fold(f"{item.person} {item.title} {item.text}") for w in _fold(ask.person).split())

    def _day(self, at: str) -> str:
        if len(at) <= 10:
            return at
        try:
            return datetime.fromisoformat(at).astimezone(resolve_tz(self.app.config.assistant.timezone)).date().isoformat()
        except ValueError:
            return at[:10]

    @staticmethod
    def _score(item: Item, ask: Ask, rank: int) -> float:
        """Place in its own source, and how many of the words it really holds: scores of two searches don't compare."""
        return (0.4 + 0.6 * Find._held(item, ask)) / (RRF + rank)

    @staticmethod
    def _held(item: Item, ask: Ask) -> float:
        text = _fold(f"{item.title} {item.text} {item.project} {item.person}")
        return sum(_fold(w) in text for w in ask.words) / max(len(ask.words), 1)

    def _by_words(self, rows: Iterable[tuple[str, Item]], ask: Ask) -> list[Item]:
        """The items whose whole text holds the most words, newest first."""
        ways = [[_fold(w) for w in some] for some in (ask.words, *ask.others)]
        hits = [(max(sum(w in folded for w in words) for words in ways), item.at, n, item) for n, (text, item) in enumerate(rows) if (folded := _fold(text))]
        most = max((h[0] for h in hits), default=0)
        best = sorted((h for h in hits if h[0] and h[0] >= max(1, most - 1)), key=lambda h: h[:3], reverse=True)
        return [h[3] for h in best if self._fits(h[3], ask)][:EACH]

    def _by_both(self, rows: Iterable[tuple[str, Item, float | None]], ask: Ask) -> list[Item]:
        """By words and by meaning, each with its own order; the third of a row is how close its meaning is to the question's."""
        rows = [r for r in rows if self._fits(r[1], ask)]
        place = {id(r[1]): r[1] for r in rows}
        score: dict[int, float] = {}
        for order in (self._by_words(((text, item) for text, item, _ in rows), ask),
                      [item for _, item, near in sorted((r for r in rows if (r[2] or 0) >= NEAR), key=lambda r: -(r[2] or 0))[:EACH]]):
            for rank, item in enumerate(order):
                score[id(item)] = score.get(id(item), 0) + 1 / (FUSED + rank)
        return [place[i] for i in sorted(score, key=score.__getitem__, reverse=True)][:EACH]

    def _cut(self, text: str, ask: Ask | None = None) -> str:
        return excerpt(mask(text), ask.words if ask else [], TEXT_CHARS)

    # ------------------------------------------------------------------ the sources
    async def _files(self, ask: Ask) -> list[Item]:
        projects = self.app.worklog.projects()
        rows = await self.app.store.fetchall("SELECT f.id, f.rel, f.mtime_ns, d.path FROM folder_files f JOIN folders d ON d.id = f.folder_id")
        known = {str(Path(r["path"]) / r["rel"]): (r["id"], self._changed(r["mtime_ns"]), projects.of(Path(r["path"]) / r["rel"])) for r in rows}
        within = {i for i, at, project in known.values()
                  if (not ask.project or project.lower() == ask.project.lower()) and (not ask.since or self._day(at) >= ask.since)}
        if not within:
            return []
        found = (await self.app.folders._search(ask.query, limit=EACH, everywhere=True, files=within if len(within) < len(known) else None, per_file=3))[0]
        if "error" in found:
            raise Unavailable(found["error"])
        out = []
        for r in found.get("results", []):
            _, at, project = known.get(r["file"], (0, "", ""))
            heading = (r.get("heading") or "").split(" > ")[-1]
            out.append(Item("file", "", " · ".join(dict.fromkeys(t for t in (r["title"], heading) if t)), r["text"], r.get("date") or at, project,
                            private=bool(project) and not projects.is_shared(project), open={"file": r["file"]}, id=passage_id(r["file"], r.get("heading") or "", r["text"])))
        return out

    @staticmethod
    def _changed(mtime_ns: int) -> str:
        return datetime.fromtimestamp(mtime_ns / 1e9, UTC).isoformat(timespec="seconds")

    async def _memories(self, ask: Ask) -> list[Item]:
        if self.app.memory is None:
            return []
        out = []
        for f in await self.app.memory.recall(ask.query, top_k=EACH, track=False):
            scope = f.get("scope") or ""
            out.append(Item("memory", "", "", f["content"], f.get("created_at") or "", "" if scope in ("always", "personal", "work") else scope,
                            open={"path": "/memory"}, id=str(f["id"])))
        return out

    def _duty(self, r: Any, ask: Ask | None = None) -> Item:
        return Item("duty", "closed" if r["closed_at"] else "open", "", r["text"], r["since"] or r["first_seen"], r["project"], r["person"] or "",
                    bool(r["private"]), kept=self._kept(r), open={"path": "/duties"} if not r["closed_at"] else {}, id=r["key"])

    async def _duties(self, ask: Ask) -> list[Item]:
        rows = await self._with_closeness("key, text, source, project, person, private, since, first_seen, closed_at FROM signals ORDER BY first_seen DESC LIMIT 3000", ask)
        return self._by_both(((f"{r['text']} {r['project']} {r['person']}", self._duty(r, ask), r["near"]) for r in rows), ask)

    async def _with_closeness(self, rows: str, ask: Ask) -> list[Any]:
        """``rows`` of a table that keeps its vectors, each with ``near``."""
        if ask.vector:
            try:
                return await self.app.store.fetchall(f"SELECT CASE WHEN length(vector) = ? THEN 1 - vec_distance_cosine(vector, ?) END AS near, {rows}", (len(ask.vector), ask.vector))
            except Exception as exc:  # no vector extension here
                log.info("searching by words only: %s", type(exc).__name__)
        return await self.app.store.fetchall(f"SELECT NULL AS near, {rows}")

    @staticmethod
    def _kept(r: Any) -> bool:
        from sentient.signals.service import ON_REQUEST

        return r["source"] not in ON_REQUEST and (bool(r["private"]) or r["source"] == "browser")

    def _event(self, r: Any, ask: Ask | None = None) -> Item:
        return Item("event", r["source"], "", r["text"], r["at"], r["project"], private=bool(r["private"]), kept=self._kept(r), id=r["ref"])

    async def _events(self, ask: Ask) -> list[Item]:
        rows = await self._with_closeness("ref, source, project, private, at, text FROM signal_events ORDER BY at DESC LIMIT 3000", ask)
        return self._by_both(((f"{r['text']} {r['project']}", self._event(r, ask), r["near"]) for r in rows), ask)

    async def _calendar(self, ask: Ask) -> list[Item]:
        rows = await self.app.store.fetchall("SELECT id, start, title, people, private FROM signal_meetings ORDER BY start DESC LIMIT 1000")
        return self._by_words(((f"{r['title']} {r['people']}", Item("calendar", "", r["title"], "", r["start"], private=bool(r["private"]), kept=bool(r["private"]), id=r["id"])) for r in rows), ask)

    async def _chats(self, ask: Ask) -> list[Item]:
        # every word, each also as the beginning of a longer one; the store leaves incognito chats out
        query = " ".join(f'"{w}"*' for w in ask.words if w.isalnum())
        rows = await self.app.store.search_messages(query, limit=100) if query else []
        return [Item("chat", r["role"], "", r["content"] or "", r["created_at"], open={"path": f"/chat/{r['session_id']}"}, id=r["id"])
                for r in rows if r["role"] in ("user", "assistant")]

    async def _meetings(self, ask: Ask) -> list[Item]:
        out, found = [], (await self.app.meeting_texts.find(ask.query, ask.project, everywhere=True))["results"]
        notes, spoken = [m for m in found if not m["spoken"]], [m for m in found if m["spoken"]]
        for m in (m for pair in zip_longest(notes, spoken) for m in pair if m):  # ranked apart there; here the best of each goes first
            project = next((p for p in m["projects"] if p.lower() == ask.project.lower()), m["projects"][0] if m["projects"] else "")
            best = m["passages"][0]
            out.append(Item("meeting", "", best.get("heading") or m["name"], best["text"], m["day"] or m["saved"], project, private=True, open={"meeting": m["file"]}, id=m["file"]))
        return out

    async def _documents(self, ask: Ask) -> list[Item]:
        found = {f["doc"]: f["text"] for f in await self.app.documents.search(ask.query, ask.words, EACH)}
        if ask.person:  # a paper is somebody's by what it is tied to, also when its words don't say so
            tied = (await self.app.documents.listed(about=ask.person, limit=EACH))["documents"]
            found |= {d["id"]: "" for d in tied if d["id"] not in found}
        fields = await self.app.documents.fields(found)
        out = []
        for doc, text in found.items():
            r = await self.app.store.fetchone("SELECT name, COALESCE(NULLIF(taken, ''), first_seen) AS first_seen FROM documents WHERE id = ?", (doc,))
            f = {k: v["value"] for k, v in fields[doc].items()}
            out.append(Item("document", f.get("type", ""), r["name"], text, f.get("day") or r["first_seen"],
                            person=" · ".join(f[k] for k in ("sender", "recipient", "product") if k in f), private=True, open={"document": doc}, id=doc))
        return out

    async def _photos(self, ask: Ask) -> list[Item]:
        """By what they show; words on them are found as documents. Some photo is always closest, so only one that is close enough, and nobody knows who is on it."""
        if ask.person or ask.project:
            return []
        photos = self.app.photos
        return [Item("photo", p["shows"], "", "", p["taken"], private=True, open={"document": p["doc"]}, id=p["doc"])
                for p in await photos.search([ask.query], since=ask.since, until=ask.until, least=photos.cfg.least_likeness, limit=PHOTOS)]

    async def _phone(self, ask: Ask) -> list[Item]:
        store = self.app.handset.store
        rows = await store.fetchall("SELECT m.id, m.who, m.text, m.at, m.mine, c.name, c.app FROM phone_messages m JOIN phone_chats c ON c.id = m.chat ORDER BY m.at DESC LIMIT 5000")
        return self._by_words(((f"{r['who']} {r['name']} {r['text']}", Item("phone", r["app"], "", r["text"], r["at"], person=r["who"] or r["name"], private=True, mine=bool(r["mine"]),
                                                                         open={"path": "/handset", "phone": r["id"]}, id=str(r["id"]))) for r in rows), ask)

    async def _sessions(self, ask: Ask) -> list[Item]:
        days = (date.today() - date.fromisoformat(ask.since)).days + 1 if ask.since else 0
        found = await self.app.worklog.sessions(" ".join(ask.words), days=max(days, 1) if ask.since else 0, project=ask.project, private=True, limit=100 if ask.until else EACH, others=[" ".join(w) for w in ask.others])
        if found["unreadable"] and not found["found"]:
            raise Unavailable(f"{found['unreadable']} sessions couldn't be read.")
        projects = self.app.worklog.projects()
        return [Item("session", h["who"], "", h["text"], h.get("at") or h["day"], h["project"], private=not projects.is_shared(h["project"]),
                     open={"session": h["session"], "place": h["source"]}, id=f"{h['source']}:{h['session']}:{h.get('at') or h['day']}:{h['who']}") for h in found["found"]]

    async def _notes(self, ask: Ask) -> list[Item]:
        cfg, projects = self.app.config.worklog, self.app.worklog.projects()
        allowed = {n.lower() for n in cfg.joplin_notebooks}
        rows, close = [], await self._closeness(ask)
        for n in await asyncio.to_thread(readers.joplin_notes, cfg.joplin_db, datetime.fromtimestamp(0, UTC)):
            text = f"{n.body}\n{n.pictures}".strip()
            near, part = self._nearest(n.title, text, close)
            kept = n.notebook.lower() not in allowed or projects.mentions_private(n.title, text)
            rows.append((f"{n.title} {n.notebook} {text}", Item("note", ("done" if n.done else "open") if n.todo else "", n.title, text if self._any_word(text, ask) else part, datetime.fromtimestamp(n.changed, UTC).isoformat(timespec="seconds"),
                                                                projects.named(n.notebook), private=kept, kept=kept, open={"note": n.id}, id=n.id), near))
        return self._by_both(rows, ask)

    async def _own_tasks(self) -> list[dict]:
        cfg = self.app.config.worklog
        return (await asyncio.to_thread(readers.odoo_tasks, Everything([], [], []), cfg.odoo_database, None, datetime.fromtimestamp(0, UTC), 0, 5000, True, 4000))[0]

    async def _tasks(self, ask: Ask) -> list[Item]:
        projects, allowed = self.app.worklog.projects(), {p.lower() for p in self.app.config.worklog.odoo_projects}
        rows, close = [], await self._closeness(ask)
        for t in await self._own_tasks():
            near, part = self._nearest(t["task"], t["text"], close)
            kept = t["project"].lower() not in allowed or projects.mentions_private(t["task"], t["text"])
            state = ("dropped" if "cancel" in t["state"] else "done") if t["state"].startswith("1_") else "open"
            rows.append((f"{t['task']} {t['project']} {t['text']}", Item("task", state, t["task"], t["text"] if self._any_word(t["text"], ask) else part, t["changed"], t["project"], private=kept, kept=kept, open={"task": t["id"]}, id=str(t["id"])), near))
        return self._by_both(rows, ask)

    # ------------------------------------------------------------------ the meaning of notes and tasks
    @staticmethod
    def _any_word(text: str, ask: Ask) -> bool:
        return any(_fold(w) in _fold(text) for w in ask.words)

    @staticmethod
    def _parts(title: str, text: str) -> list[tuple[str, str]]:
        """``(hash, words)`` of the pieces something is compared by, each with its title."""
        from sentient.documents.service import pieces

        return [(hashlib.sha256((said := f"{title}\n{p}".strip()).encode()).hexdigest()[:32], said) for p in pieces(text) or [""]]

    async def _closeness(self, ask: Ask) -> dict[str, float]:
        if not ask.vector:
            return {}
        try:
            rows = await self.app.store.fetchall("SELECT hash, 1 - vec_distance_cosine(vector, ?) AS near FROM find_meanings WHERE length(vector) = ?", (ask.vector, len(ask.vector)))
        except Exception as exc:  # nothing was learned yet, or there is no vector extension
            log.debug("no meanings of notes and tasks: %s", exc)
            return {}
        return {r["hash"]: r["near"] for r in rows}

    def _nearest(self, title: str, text: str, close: dict[str, float]) -> tuple[float | None, str]:
        found = max(((close[h], said) for h, said in self._parts(title, text) if h in close), default=None) if close else None
        return (found[0], found[1].removeprefix(title).strip()) if found else (None, text)

    async def learn(self, most: int = LEARN_MOST) -> int:
        """Embed the notes and tasks that are new or changed, on this computer, and forget what is gone. How many still wait."""
        from sentient.llm.locality import runs_here
        from sentient.memory.vectors import pack

        model, store = self.app.llm.model_for("embedding") or "", self.app.store
        if not model or not runs_here(self.app.config, model):
            return 0
        here: dict[str, str] = {}
        whole = True  # a source that can't be read now has not lost its texts
        try:
            if self._on("note"):
                for n in await asyncio.to_thread(readers.joplin_notes, self.app.config.worklog.joplin_db, datetime.fromtimestamp(0, UTC)):
                    here |= self._parts(n.title, f"{n.body}\n{n.pictures}".strip())
            if self._on("task"):
                for t in await self._own_tasks():
                    here |= self._parts(t["task"], t["text"])
        except Unavailable:
            whole = False
        await store.execute(MEANINGS)
        known = {r["hash"] for r in await store.fetchall("SELECT hash FROM find_meanings WHERE model = ?", (model,))}
        if whole and (gone := known - here.keys()):
            await store.db.executemany("DELETE FROM find_meanings WHERE hash = ?", [(h,) for h in gone])
            await store.db.commit()
        new = [h for h in here if h not in known]
        for start in range(0, min(len(new), most), LEARN_AT_ONCE):
            some = new[start:min(start + LEARN_AT_ONCE, most)]
            try:
                vectors = await self.app.llm.embed([here[h] for h in some])
            except Exception as exc:
                log.info("notes and tasks wait for the embedding model: %s", type(exc).__name__)
                return len(new) - start
            await store.db.executemany("INSERT OR REPLACE INTO find_meanings(hash, model, vector) VALUES(?,?,?)", [(h, model, pack(v)) for h, v in zip(some, vectors, strict=True)])
            await store.db.commit()
        return max(0, len(new) - most)

    async def _commits(self, ask: Ask) -> list[Item]:
        projects, work = self.app.worklog.projects(), self.app.config.worklog
        everything = Everything(work.roots, ["*"], [], work.same_project)
        since = datetime.fromisoformat(ask.since).replace(tzinfo=UTC) - timedelta(days=1) if ask.since else None
        found = await asyncio.to_thread(readers.commits_about, everything, list(dict.fromkeys(w for words in (ask.words, *ask.others) for w in words)), since, 200)
        return self._by_words(((f"{c['text']} {c['project']}", Item("commit", "", c["subject"], c["text"], c["at"], c["project"], mine=True,
                                                                    private=(kept := not projects.is_shared(c["project"]) or projects.mentions_private(c["text"])), kept=kept,
                                                                    open={"commit": [c["project"], c["commit"]]}, id=f"{c['project']}@{c['commit'][:7]}")) for c in found), ask)

    async def _mails(self, ask: Ask) -> list[Item]:
        boxes, out, failed = self.app.signals.mailboxes(), [], []
        projects = self.app.worklog.projects()
        client = self.app.signals._client(projects)
        words = [*ask.words, *(w for w in ask.person.split() if w not in ask.words)]

        def look(box: Mailbox) -> list[dict]:
            known = box.with_person(ask.person, EACH) if words == ask.person.split() else []
            return list({m["message_id"]: m for m in [*box.find(words, ask.since, ask.until, EACH, others=[[*w, *ask.person.split()] for w in ask.others]), *known]}.values())

        for box, found in zip(boxes, await asyncio.gather(*(asyncio.to_thread(look, b) for b in boxes), return_exceptions=True), strict=True):
            if isinstance(found, BaseException):
                failed.append(found)
                continue
            for m in found:
                about = " ".join((m["from"], m["to"], m["subject"]))
                out.append(Item("mail", "", m["subject"], m.get("body", ""), m["date"], client(about), m["to"] if m["from_me"] else m["from"], True, m["from_me"],
                                open={"mail": [box.account, *m["place"]]}, id=m["message_id"]))
        if failed and len(failed) == len(boxes):
            raise failed[0]
        return sorted(out, key=lambda i: i.at, reverse=True)

    # ------------------------------------------------------------------ the original
    async def original(self, where: dict) -> dict | None:
        """``{title, text}`` of a result's source, read where it is. Only what a search can reach is opened."""
        if file := where.get("file"):
            read = await self.app.folders.read(str(file))
            return None if read is None else {"title": read[1]["title"] or Path(file).name, "text": read[2][:OPENED_CHARS]}
        if file := where.get("meeting"):
            text = await self.app.meeting_texts.text(str(file))
            return None if text is None else {"title": Path(file).name, "text": text}
        if doc := where.get("document"):
            one = await self.app.documents.one(str(doc))
            return None if one is None else {"title": one["name"], "text": await self.app.documents.text(str(doc)), **({"picture": one["picture"]} if "picture" in one else {})}
        if (message := where.get("phone")) and self._on("phone"):
            return await self._conversation(int(message))
        cfg = self.app.config.worklog
        if (note := where.get("note")) and self._on("note"):
            n = next((n for n in await asyncio.to_thread(readers.joplin_notes, cfg.joplin_db, datetime.fromtimestamp(0, UTC)) if n.id == note), None)
            return None if n is None else {"title": n.title, "text": mask(f"{n.body}\n\n{n.pictures}".strip())[:OPENED_CHARS]}
        if (task := where.get("task")) and self._on("task"):
            t = next((t for t in await self._own_tasks() if t["id"] == task), None)
            return None if t is None else {"title": t["task"], "text": mask("\n".join(f"{k}: {t[k]}" for k in ("project", "stage", "state", "due", "created", "changed", "text") if t[k]))}
        if (commit := where.get("commit")) and len(commit) == 2 and self._on("commit"):
            text = await asyncio.to_thread(readers.commit, Everything(cfg.roots, ["*"], [], cfg.same_project), str(commit[0]), str(commit[1]))
            return None if text is None else {"title": f"{commit[0]} {commit[1]}", "text": mask(text)[:OPENED_CHARS]}
        if session := where.get("session"):
            folder = {"claude_code": cfg.claude_code_dir, "codex": cfg.codex_dir, **self.app.worklog.exported()}.get(str(where.get("place")))
            text = await asyncio.to_thread(talks.whole, str(where["place"]), folder, str(session), OPENED_CHARS) if folder else None
            return None if text is None else {"title": str(session), "text": text}
        if (mail := where.get("mail")) and len(mail) == 4:
            box: Mailbox | None = next((b for b in self.app.signals.mailboxes() if b.account == mail[0]), None)
            found = await asyncio.to_thread(box.read, (str(mail[1]), int(mail[2]), int(mail[3]))) if box else None
            return None if found is None else {"title": found[0], "text": found[1]}
        return None

    async def _conversation(self, message: int) -> dict | None:
        """The messages around one, as the phone showed them."""
        store = self.app.handset.store
        r = await store.fetchone("SELECT m.chat, m.at, c.name, c.app FROM phone_messages m JOIN phone_chats c ON c.id = m.chat WHERE m.id = ?", (message,))
        if r is None:
            return None
        before = await store.fetchall("SELECT who, text, at, mine FROM phone_messages WHERE chat = ? AND at <= ? ORDER BY at DESC, id DESC LIMIT ?", (r["chat"], r["at"], AROUND))
        after = await store.fetchall("SELECT who, text, at, mine FROM phone_messages WHERE chat = ? AND at > ? ORDER BY at, id LIMIT ?", (r["chat"], r["at"], AROUND))
        lines = [f"[{m['at'][:16]}] {'the user' if m['mine'] else m['who'] or r['name']}: {m['text']}" for m in [*reversed(before), *after]]
        return {"title": f"{r['name']} ({r['app']})", "text": mask("\n".join(lines))}

    # ------------------------------------------------------------------ since the last look, and where things were left
    async def news(self, now: datetime | None = None) -> dict:
        """What came in since the user last said they have seen everything; at most two weeks of it. ``until`` is what this
        answer covers; ``more`` names the sources that hold more than is listed."""
        now = now or datetime.now(UTC)
        oldest = (now - timedelta(days=NEWS_DAYS)).isoformat(timespec="seconds")
        since = max(await self.app.store.get_meta(LOOKED) or oldest, oldest)
        store, projects, items, more = self.app.store, self.app.worklog.projects(), [], []

        def listed(source: str, rows: list) -> list:
            if len(rows) > NEWS_EACH:
                more.append(source)
            return rows[:NEWS_EACH]

        for r in listed("duty", await store.fetchall("SELECT key, text, source, project, person, private, since, first_seen, closed_at FROM signals WHERE first_seen > ? OR closed_at > ? ORDER BY first_seen DESC LIMIT ?",
                                      (since, since, NEWS_EACH + 1))):
            duty = self._duty(r)
            items.append(replace(duty, at=r["closed_at"] or duty.at))
        for r in listed("event", await store.fetchall(  # by when it was read: a mail may have been written before the last look
                "SELECT ref, source, project, private, at, text FROM signal_events WHERE first_seen > ? AND at > ? AND mine = 0 ORDER BY at DESC LIMIT ?", (since, oldest, NEWS_EACH + 1))):
            items.append(self._event(r))
        for r in listed("calendar", await store.fetchall("SELECT start, title, private FROM signal_meetings WHERE first_seen > ? ORDER BY start LIMIT ?", (since, NEWS_EACH + 1))):
            items.append(Item("calendar", "", r["title"], "", r["start"], private=bool(r["private"])))
        changed = int(datetime.fromisoformat(since).timestamp() * 1e9)
        for r in listed("file", await store.fetchall("SELECT f.rel, f.title, f.mtime_ns, d.path FROM folder_files f JOIN folders d ON d.id = f.folder_id WHERE f.mtime_ns > ? ORDER BY f.mtime_ns DESC LIMIT ?",
                                      (changed, NEWS_EACH + 1))):
            path = Path(r["path"]) / r["rel"]
            project = projects.of(path)
            items.append(Item("file", "", r["title"] or path.stem, "", self._changed(r["mtime_ns"]), project, private=bool(project) and not projects.is_shared(project), open={"file": str(path)}))
        if self._on("phone") and self.app.handset.store is not None:
            for r in listed("phone", await self.app.handset.store.fetchall(
                    "SELECT c.name, c.app, COUNT(*) AS n, MAX(m.at) AS at FROM phone_messages m JOIN phone_chats c ON c.id = m.chat WHERE m.at > ? AND m.mine = 0 GROUP BY c.id ORDER BY at DESC LIMIT ?", (since, NEWS_EACH + 1))):
                items.append(Item("phone", r["app"], "", str(r["n"]), r["at"], person=r["name"], private=True, open={"path": "/handset"}))
        return {"since": since, "until": now.isoformat(timespec="seconds"), "more": more, "first": not await store.get_meta(LOOKED), "items": [asdict(replace(i, text=self._cut(i.text))) for i in sorted(items, key=lambda i: i.at, reverse=True)]}

    async def looked(self, now: datetime | None = None) -> None:
        """Everything up to then was seen: what came in after the list was made is still new."""
        await self.app.store.set_meta(LOOKED, (now or datetime.now(UTC)).isoformat(timespec="seconds"))

    async def left_off(self, now: datetime | None = None) -> list[dict]:
        """For each project the user worked on lately, newest first: the last they said to a coding agent there, their last
        commit, and what is open."""
        now, out = now or datetime.now(UTC), {}
        work = self.app.config.worklog
        mine = readers.Projects(work.roots, ["*"], [], work.same_project)  # the user's own screen: private projects too
        shown = self.app.worklog.projects()
        since = now - timedelta(days=LEFT_DAYS)
        reads = [("commits", asyncio.to_thread(readers.commits, mine, since, 500))] if work.enabled else []
        if work.enabled and work.claude_code_dir:
            reads.append(("sessions", asyncio.to_thread(readers.sessions, mine, work.claude_code_dir, since, 500)))
        for (kind, _), got in zip(reads, await asyncio.gather(*(r for _, r in reads), return_exceptions=True), strict=True):
            if isinstance(got, BaseException):
                log.info("where things were left off: %s couldn't be read: %s", kind, got)
                continue
            for i in got[0]:
                one = out.setdefault(i["project"], {"project": i["project"], "at": "", "private": not shown.is_shared(i["project"])})
                one["at"] = max(one["at"], i["at"])
                if kind == "sessions":
                    one.setdefault("session", {"at": i["at"], "text": i["user_said"], "answer": i["claude_said"], "open": {"session": i["session"], "place": "claude_code"}})
                else:
                    one.setdefault("commit", {"at": i["at"], "text": i["subject"]})
        newest = sorted((p for p in out.values() if p["project"]), key=lambda p: p["at"], reverse=True)[:LEFT_PROJECTS]
        for p in newest:
            rows = await self.app.store.fetchall("SELECT text FROM signals WHERE closed_at IS NULL AND project = ? ORDER BY COALESCE(due_at, '9999'), first_seen", (p["project"],))
            p["duties"] = [self._cut(r["text"]) for r in rows]
        return newest
