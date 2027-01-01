"""One search over everything Sentient may read on this computer: for the user's own screen, and for the chat (``ask_tools``).

It keeps no index of its own. Each source is asked with the search it already has (words and meaning for files, memories
and meetings; the mail server's own search for mail; words elsewhere) and the lists are put in one order. Nothing waits
for the local model: what it hasn't read yet is found all the same. The same items tell what is new since the user last
looked and where each project was left off."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from sentient.folders.service import content_words, excerpt
from sentient.outgoing.secret_text import mask
from sentient.signals import talks
from sentient.signals.readers import Everything, Mailbox
from sentient.tools.builtin.time_tool import resolve_tz
from sentient.worklog import readers
from sentient.worklog.readers import Unavailable

log = logging.getLogger(__name__)

LOOKED = "find.looked_at"
EACH, MOST, WAIT_S, TEXT_CHARS, RRF = 20, 60, 45.0, 400, 10
NEWS_DAYS, NEWS_EACH, LEFT_DAYS, LEFT_PROJECTS = 14, 30, 30, 8
OPENED_CHARS = 200_000
BY_MEANING = {"file", "memory", "meeting", "document"}  # these searches answer with the nearest, also when nothing fits


@dataclass
class Ask:
    words: list[str]
    query: str
    since: str = ""  # first and last day, as YYYY-MM-DD
    until: str = ""
    project: str = ""
    person: str = ""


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


class Find:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.sources: dict[str, Callable[[Ask], Awaitable[list[Item]]]] = {
            "file": self._files, "memory": self._memories, "duty": self._duties, "event": self._events, "calendar": self._calendar,
            "chat": self._chats, "meeting": self._meetings, "phone": self._phone, "session": self._sessions, "mail": self._mails,
            "document": self._documents, "note": self._notes, "task": self._tasks, "commit": self._commits,
        }

    # ------------------------------------------------------------------ searching
    async def search(self, query: str, *, since: str = "", until: str = "", project: str = "", person: str = "", sources: Iterable[str] = ()) -> dict:
        """``{results, searched, unavailable, off}``: a source that couldn't be read is named, never taken for empty. ``near``:
        the result holds none of the words and is only the closest in meaning, which something always is."""
        ask = Ask(content_words(query) or query.lower().split(), query.strip(), since, until, project.strip(), person.strip().lower())
        named = not ask.words and bool(ask.person)
        if named:  # only a person: the newest with them of each source in turn, or the one with the most entries hides the rest
            ask.words, ask.query = ask.person.split(), ask.person
        wanted = [s for s in self.sources if not sources or s in set(sources)]
        on = [s for s in wanted if self._on(s)]
        out: dict[str, Any] = {"results": [], "searched": [], "unavailable": {}, "off": [s for s in wanted if s not in on]}

        async def one(source: str) -> list[Item]:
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
            out["searched"].append(source)
            return [i for i in found if self._fits(i, ask)][:EACH]

        scored = []
        for items in await asyncio.gather(*(one(s) for s in on)) if ask.query else []:
            for rank, item in enumerate(sorted(items, key=lambda i: i.at, reverse=True) if named else items):
                scored.append((self._score(item, ask, rank), item.at, item))
        scored.sort(key=lambda s: s[:2], reverse=True)
        out["results"] = [asdict(i) | {"score": round(score, 5), "near": i.source in BY_MEANING and not self._held(i, ask)} for score, _, i in scored[:MOST]]
        return out

    def _on(self, source: str) -> bool:
        cfg = self.app.config
        return {"meeting": cfg.meeting_texts.enabled, "document": cfg.documents.enabled, "phone": cfg.handset.enabled, "session": cfg.worklog.enabled,
                "note": cfg.worklog.enabled and bool(cfg.worklog.joplin_db), "task": cfg.worklog.enabled and bool(cfg.worklog.odoo_database), "commit": cfg.worklog.enabled,
                "mail": cfg.signals.enabled and bool(cfg.signals.mail_account or cfg.signals.more_mail_accounts)}.get(source, True)

    def _fits(self, item: Item, ask: Ask) -> bool:
        day = self._day(item.at)
        if (ask.since or ask.until) and not ((ask.since or "0") <= day <= (ask.until or "9999") and day):
            return False
        if ask.project and item.project.lower() != ask.project.lower():
            return False
        return not ask.person or all(w in talks._fold(f"{item.person} {item.title} {item.text}") for w in talks._fold(ask.person).split())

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
        text = talks._fold(f"{item.title} {item.text} {item.project} {item.person}")
        return sum(talks._fold(w) in text for w in ask.words) / max(len(ask.words), 1)

    def _by_words(self, rows: Iterable[tuple[str, Item]], ask: Ask) -> list[Item]:
        """The items whose whole text holds the most words, newest first."""
        words = [talks._fold(w) for w in ask.words]
        hits = [(sum(w in folded for w in words), item.at, n, item) for n, (text, item) in enumerate(rows) if (folded := talks._fold(text))]
        most = max((h[0] for h in hits), default=0)
        best = sorted((h for h in hits if h[0] and h[0] >= max(1, most - 1)), key=lambda h: h[:3], reverse=True)
        return [h[3] for h in best if self._fits(h[3], ask)][:EACH]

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
        found = (await self.app.folders._search(ask.query, limit=EACH, everywhere=True, files=within, per_file=3))[0]
        if "error" in found:
            raise Unavailable(found["error"])
        out = []
        for r in found.get("results", []):
            _, at, project = known.get(r["file"], (0, "", ""))
            heading = (r.get("heading") or "").split(" > ")[-1]
            out.append(Item("file", "", " · ".join(dict.fromkeys(t for t in (r["title"], heading) if t)), self._cut(r["text"], ask), r.get("date") or at, project,
                            private=bool(project) and not projects.is_shared(project), open={"file": r["file"]}))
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
            out.append(Item("memory", "", "", self._cut(f["content"], ask), f.get("created_at") or "", "" if scope in ("always", "personal", "work") else scope,
                            open={"path": "/memory"}))
        return out

    def _duty(self, r: Any, ask: Ask | None = None) -> Item:
        return Item("duty", "closed" if r["closed_at"] else "open", "", self._cut(r["text"], ask), r["since"] or r["first_seen"], r["project"], r["person"] or "",
                    bool(r["private"]), kept=self._kept(r), open={"path": "/duties"} if not r["closed_at"] else {})

    async def _duties(self, ask: Ask) -> list[Item]:
        rows = await self.app.store.fetchall("SELECT text, source, project, person, private, since, first_seen, closed_at FROM signals ORDER BY first_seen DESC LIMIT 3000")
        return self._by_words(((f"{r['text']} {r['project']} {r['person']}", self._duty(r, ask)) for r in rows), ask)

    @staticmethod
    def _kept(r: Any) -> bool:
        from sentient.signals.service import ON_REQUEST

        return r["source"] not in ON_REQUEST and (bool(r["private"]) or r["source"] == "browser")

    def _event(self, r: Any, ask: Ask | None = None) -> Item:
        return Item("event", r["source"], "", self._cut(r["text"], ask), r["at"], r["project"], private=bool(r["private"]), kept=self._kept(r))

    async def _events(self, ask: Ask) -> list[Item]:
        rows = await self.app.store.fetchall("SELECT source, project, private, at, text FROM signal_events ORDER BY at DESC LIMIT 3000")
        return self._by_words(((f"{r['text']} {r['project']}", self._event(r, ask)) for r in rows), ask)

    async def _calendar(self, ask: Ask) -> list[Item]:
        rows = await self.app.store.fetchall("SELECT start, title, people, private FROM signal_meetings ORDER BY start DESC LIMIT 1000")
        return self._by_words(((f"{r['title']} {r['people']}", Item("calendar", "", r["title"], "", r["start"], private=bool(r["private"]), kept=bool(r["private"]))) for r in rows), ask)

    async def _chats(self, ask: Ask) -> list[Item]:
        # every word, each also as the beginning of a longer one; the store leaves incognito chats out
        query = " ".join(f'"{w}"*' for w in ask.words if w.isalnum())
        rows = await self.app.store.search_messages(query, limit=100) if query else []
        return [Item("chat", r["role"], "", self._cut(r["content"] or "", ask), r["created_at"], open={"path": f"/chat/{r['session_id']}"})
                for r in rows if r["role"] in ("user", "assistant")]

    async def _meetings(self, ask: Ask) -> list[Item]:
        out = []
        for m in (await self.app.meeting_texts.find(ask.query, ask.project, everywhere=True))["results"]:
            project = next((p for p in m["projects"] if p.lower() == ask.project.lower()), m["projects"][0] if m["projects"] else "")
            best = m["passages"][0]
            out.append(Item("meeting", "", best.get("heading") or m["name"], self._cut(best["text"], ask), m["day"] or m["saved"], project, private=True, open={"meeting": m["file"]}))
        return out

    async def _documents(self, ask: Ask) -> list[Item]:
        found = {f["doc"]: f["text"] for f in await self.app.documents.search(ask.query, ask.words, EACH)}
        if ask.person:  # a paper is somebody's by what it is tied to, also when its words don't say so
            tied = (await self.app.documents.listed(about=ask.person, limit=EACH))["documents"]
            found |= {d["id"]: "" for d in tied if d["id"] not in found}
        fields = await self.app.documents.fields(found)
        out = []
        for doc, text in found.items():
            r = await self.app.store.fetchone("SELECT name, first_seen FROM documents WHERE id = ?", (doc,))
            f = {k: v["value"] for k, v in fields[doc].items()}
            out.append(Item("document", f.get("type", ""), r["name"], self._cut(text, ask), f.get("day") or r["first_seen"],
                            person=" · ".join(f[k] for k in ("sender", "recipient", "product") if k in f), private=True, open={"document": doc}))
        return out

    async def _phone(self, ask: Ask) -> list[Item]:
        store = self.app.handset.store
        rows = await store.fetchall("SELECT m.who, m.text, m.at, m.mine, c.name, c.app FROM phone_messages m JOIN phone_chats c ON c.id = m.chat ORDER BY m.at DESC LIMIT 5000")
        return self._by_words(((f"{r['who']} {r['name']} {r['text']}", Item("phone", r["app"], "", self._cut(r["text"], ask), r["at"], person=r["who"] or r["name"], private=True, mine=bool(r["mine"]),
                                                                         open={"path": "/handset"})) for r in rows), ask)

    async def _sessions(self, ask: Ask) -> list[Item]:
        days = (date.today() - date.fromisoformat(ask.since)).days + 1 if ask.since else 0
        found = await self.app.worklog.sessions(" ".join(ask.words), days=max(days, 1) if ask.since else 0, project=ask.project, private=True, limit=100 if ask.until else EACH)
        if found["unreadable"] and not found["found"]:
            raise Unavailable(f"{found['unreadable']} sessions couldn't be read.")
        projects = self.app.worklog.projects()
        return [Item("session", h["who"], "", h["text"], h.get("at") or h["day"], h["project"], private=not projects.is_shared(h["project"]),
                     open={"session": h["session"], "place": h["source"]}) for h in found["found"]]

    async def _notes(self, ask: Ask) -> list[Item]:
        cfg, projects = self.app.config.worklog, self.app.worklog.projects()
        allowed = {n.lower() for n in cfg.joplin_notebooks}
        rows = []
        for n in await asyncio.to_thread(readers.joplin_notes, cfg.joplin_db, datetime.fromtimestamp(0, UTC)):
            text = f"{n.body}\n{n.pictures}".strip()
            kept = n.notebook.lower() not in allowed or projects.mentions_private(n.title, text)
            rows.append((f"{n.title} {n.notebook} {text}", Item("note", ("done" if n.done else "open") if n.todo else "", n.title, self._cut(text, ask), datetime.fromtimestamp(n.changed, UTC).isoformat(timespec="seconds"),
                                                                projects.named(n.notebook), private=kept, kept=kept, open={"note": n.id})))
        return self._by_words(rows, ask)

    async def _own_tasks(self) -> list[dict]:
        cfg = self.app.config.worklog
        return (await asyncio.to_thread(readers.odoo_tasks, Everything([], [], []), cfg.odoo_database, None, datetime.fromtimestamp(0, UTC), 0, 5000, True, 4000))[0]

    async def _tasks(self, ask: Ask) -> list[Item]:
        projects, allowed = self.app.worklog.projects(), {p.lower() for p in self.app.config.worklog.odoo_projects}
        rows = []
        for t in await self._own_tasks():
            kept = t["project"].lower() not in allowed or projects.mentions_private(t["task"], t["text"])
            state = ("dropped" if "cancel" in t["state"] else "done") if t["state"].startswith("1_") else "open"
            rows.append((f"{t['task']} {t['project']} {t['text']}", Item("task", state, t["task"], self._cut(t["text"], ask), t["changed"], t["project"], private=kept, kept=kept, open={"task": t["id"]})))
        return self._by_words(rows, ask)

    async def _commits(self, ask: Ask) -> list[Item]:
        projects, work = self.app.worklog.projects(), self.app.config.worklog
        everything = Everything(work.roots, ["*"], [], work.same_project)
        since = datetime.fromisoformat(ask.since).replace(tzinfo=UTC) - timedelta(days=1) if ask.since else None
        found = await asyncio.to_thread(readers.commits_about, everything, ask.words, since, 200)
        return self._by_words(((f"{c['text']} {c['project']}", Item("commit", "", c["subject"], self._cut(c["text"], ask), c["at"], c["project"], mine=True,
                                                                    private=(kept := not projects.is_shared(c["project"]) or projects.mentions_private(c["text"])), kept=kept,
                                                                    open={"commit": [c["project"], c["commit"]]})) for c in found), ask)

    async def _mails(self, ask: Ask) -> list[Item]:
        boxes, out, failed = self.app.signals.mailboxes(), [], []
        projects = self.app.worklog.projects()
        client = self.app.signals._client(projects)
        words = [*ask.words, *(w for w in ask.person.split() if w not in ask.words)]

        def look(box: Mailbox) -> list[dict]:
            known = box.with_person(ask.person, EACH) if words == ask.person.split() else []
            return list({m["message_id"]: m for m in [*box.find(words, ask.since, ask.until, EACH), *known]}.values())

        for box, found in zip(boxes, await asyncio.gather(*(asyncio.to_thread(look, b) for b in boxes), return_exceptions=True), strict=True):
            if isinstance(found, BaseException):
                failed.append(found)
                continue
            for m in found:
                about = " ".join((m["from"], m["to"], m["subject"]))
                out.append(Item("mail", "", m["subject"], self._cut(m.get("body", ""), ask), m["date"], client(about), m["to"] if m["from_me"] else m["from"], True, m["from_me"],
                                open={"mail": [box.account, *m["place"]]}))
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
            return None if one is None else {"title": one["name"], "text": await self.app.documents.text(str(doc))}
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

        for r in listed("duty", await store.fetchall("SELECT text, source, project, person, private, since, first_seen, closed_at FROM signals WHERE first_seen > ? OR closed_at > ? ORDER BY first_seen DESC LIMIT ?",
                                      (since, since, NEWS_EACH + 1))):
            duty = self._duty(r)
            items.append(replace(duty, at=r["closed_at"] or duty.at))
        for r in listed("event", await store.fetchall(  # by when it was read: a mail may have been written before the last look
                "SELECT source, project, private, at, text FROM signal_events WHERE first_seen > ? AND at > ? AND mine = 0 ORDER BY at DESC LIMIT ?", (since, oldest, NEWS_EACH + 1))):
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
        return {"since": since, "until": now.isoformat(timespec="seconds"), "more": more, "first": not await store.get_meta(LOOKED), "items": [asdict(i) for i in sorted(items, key=lambda i: i.at, reverse=True)]}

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
        reads = [("commits", asyncio.to_thread(readers.commits, mine, since, 500))]
        if work.claude_code_dir:
            reads.append(("sessions", asyncio.to_thread(readers.sessions, mine, work.claude_code_dir, since, 500)))
        if not work.enabled:
            reads = []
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
