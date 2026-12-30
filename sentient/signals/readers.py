"""Read what may matter to the user where it already lives. Everything here runs on this computer, only reads and decides
nothing about meaning: what a conversation or a note says is for the local model (``judge``).

A reader raises :class:`Unavailable` when its source can't be read. It names what is over only when the source itself
says so: an entry that is merely missing is not finished work."""

from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import json
import re
import sqlite3
import time
import tomllib
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sentient.folders.notes import heading_day
from sentient.proactivity import followups
from sentient.signals.dates import due_days
from sentient.signals.judge import Message
from sentient.worklog import readers as work
from sentient.worklog.readers import Projects, Unavailable, _run, clean

HOUR, DAY = 3600, 86400


@dataclass
class Signal:
    """Something a source states by itself, so no judgement is needed."""

    kind: str
    key: str
    source: str
    project: str
    text: str
    private: bool
    value: float
    mark: str = ""
    due_at: str | None = None
    fields: dict[str, Any] = field(default_factory=dict)  # names, numbers and other people's titles for the notice


@dataclass
class Conversation:
    """Messages between the user and somebody, for the local model to read."""

    key: str
    source: str
    project: str
    private: bool
    messages: list[Message]
    person: str = ""
    address: str = ""
    turns: bool = False  # the other side is a program that only speaks when answered: a new message means it was

    @property
    def mark(self) -> str:
        return _hash(*(f"{m.at}{m.who}" for m in self.messages[-1:]))


@dataclass
class Line:
    text: str
    said: date       # the day of the entry it stands in
    due: date | None = None

    def key(self, project: str) -> str:
        return _hash(project, self.text)


@dataclass
class Note:
    """Lines of the user's own notes."""

    source: str
    project: str
    private: bool
    path: str
    lines: list[Line]


@dataclass
class Event:
    """Something that was done: it may be about an open duty."""

    ref: str
    source: str
    project: str
    private: bool
    at: str
    text: str
    stage: str = ""     # when the source itself proves it: a commit is committed, nothing more
    address: str = ""   # the other side of a message
    mine: bool = True   # done or written by the user


@dataclass
class Found:
    signals: list[Signal] = field(default_factory=list)
    conversations: list[Conversation] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    over: dict[str, tuple[str, str]] = field(default_factory=dict)  # key: (done | dropped | gone, what proves it)

    def add(self, other: Found) -> None:
        self.signals += other.signals
        self.conversations += other.conversations
        self.notes += other.notes
        self.events += other.events
        self.over |= other.over


class Everything(Projects):
    """The same projects with nothing held back: for rules on this computer, never for a model."""

    def is_shared(self, project: str) -> bool:
        return True

    def mentions_private(self, *texts: str) -> bool:
        return False


def _hash(*parts: Any) -> str:
    return hashlib.sha256("|".join(map(str, parts)).encode()).hexdigest()[:16]


def nearness(day: date, today: date) -> float:
    left = (day - today).days
    return 0.9 if left <= 1 else 0.8 if left <= 3 else 0.7


# ---------------------------------------------------------------------------- mail
_SKIP_FOLDERS = (b"\\Trash", b"\\Junk", b"\\Drafts")
_HEADERS = ("FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES LIST-UNSUBSCRIBE LIST-ID PRECEDENCE "
            "AUTO-SUBMITTED CONTENT-TYPE")


READ_MESSAGES = 6    # newest messages of a conversation that are read
FRESH_DAYS = 14      # a conversation that was silent for longer is not opened anew


class Mailbox:
    """The mail account Himalaya is set up with, opened read-only: looking never marks a mail as read. Headers and texts
    stay in memory; texts are fetched only for people's recent conversations."""

    def __init__(self, config: str, account: str):
        self.config, self.account = config, account
        self.headers: dict[tuple[str, int, int], dict] = {}

    def _open(self) -> tuple[imaplib.IMAP4_SSL, str]:
        try:
            entry = tomllib.loads(Path(self.config).expanduser().read_text(encoding="utf-8"))["accounts"][self.account]
            server = entry["backend"]
            box = imaplib.IMAP4_SSL(server["host"], server["port"], timeout=30)
            box.authenticate("PLAIN", lambda _: f"\0{server['login']}\0{server['auth']['raw']}".encode())
        except (OSError, KeyError, ValueError, imaplib.IMAP4.error) as exc:
            raise Unavailable(f"The mailbox couldn't be opened ({type(exc).__name__}).") from None
        return box, str(entry.get("email") or server["login"]).lower()

    def threads(self, days: int, waiting: set[str] = frozenset()) -> tuple[list[dict], str]:
        """``(conversations, own address)`` with every mail of the last days that isn't in the bin, junk or drafts. The
        texts of old conversations are fetched only for those still ``waiting`` to be read."""
        box, me = self._open()
        try:
            alive = set()
            since = (datetime.now(UTC) - timedelta(days=days)).strftime("%d-%b-%Y")
            for line in box.list()[1]:
                m = re.match(rb'\((.*?)\) (?:"[^"]*"|NIL) (.+)', line) if isinstance(line, bytes) else None
                if m is None or any(flag in m[1] for flag in (*_SKIP_FOLDERS, b"\\Noselect")):
                    continue
                name = m[2].decode().strip('"')
                if box.select(f'"{name}"', readonly=True)[0] != "OK":
                    continue
                validity = int(box.response("UIDVALIDITY")[1][0] or 0)
                uids = [int(u) for u in (box.uid("search", None, "SINCE", since)[1][0] or b"").split()]
                alive |= {(name, validity, u) for u in uids}
                fresh = [u for u in uids if (name, validity, u) not in self.headers]
                for start in range(0, len(fresh), 200):
                    data = box.uid("fetch", ",".join(map(str, fresh[start:start + 200])),
                                   f"(UID BODY.PEEK[HEADER.FIELDS ({_HEADERS})])")[1]
                    for pair in data:
                        if isinstance(pair, tuple) and (uid := re.search(rb"UID (\d+)", pair[0])):
                            self.headers[(name, validity, int(uid[1]))] = _headers(pair[1], me)
            self.headers = {k: v for k, v in self.headers.items() if k in alive}
            threads = _threads(self.headers)
            fresh = (datetime.now(UTC) - timedelta(days=FRESH_DAYS)).isoformat()
            for t in threads:
                if _to_read(t, me, fresh, waiting):
                    for m in t["messages"][-READ_MESSAGES:]:
                        self._text(box, m)
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            with suppress(OSError, imaplib.IMAP4.error):
                box.logout()
        return threads, me

    def _text(self, box: imaplib.IMAP4_SSL, m: dict) -> None:
        if "body" in m:
            return
        folder, _, uid = m["place"]
        box.select(f'"{folder}"', readonly=True)
        data = box.uid("fetch", str(uid), "(BODY.PEEK[]<0.200000>)")[1]
        raw = next((p[1] for p in data if isinstance(p, tuple)), b"")
        m["body"] = _body(raw)


def _mail_key(thread: dict) -> str:
    return f"mail:{_hash(thread['thread_id'])}"


def _to_read(thread: dict, me: str, fresh: str, waiting: set[str]) -> bool:
    return (thread["messages"][-1]["date"] >= fresh or _mail_key(thread) in waiting) and _between_people(thread, me)


def _headers(raw: bytes, me: str) -> dict:
    message = email.message_from_bytes(raw, policy=email.policy.default)

    def head(name: str) -> str:
        try:
            return " ".join(str(message.get(name, "")).split())
        except Exception:  # one broken header must not lose the mail
            return ""

    try:
        at = parsedate_to_datetime(head("date"))
        at = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(UTC).isoformat()
    except (ValueError, TypeError):
        at = ""
    sender = parseaddr(head("from"))[1].lower()
    ids = re.findall(r"<[^>]+>", head("references") + " " + head("in-reply-to"))
    own = head("message-id") or _hash(raw)
    keep = ("list-unsubscribe", "list-id", "precedence", "auto-submitted", "content-type")
    return {"message_id": own, "thread_id": (ids or [own])[0], "parents": ids, "from": head("from"), "sender_email": sender,
            "to": head("to"), "cc": head("cc"), "subject": head("subject"), "date": at, "from_me": sender == me,
            "headers": {k: head(k) for k in keep if message.get(k)}}


def _threads(headers: dict[tuple[str, int, int], dict]) -> list[dict]:
    """Conversations by reply headers. A reply whose first reference is missing still joins through its other ones."""
    root: dict[str, str] = {}

    def find(i: str) -> str:
        while root.setdefault(i, i) != i:
            i = root[i]
        return i

    messages: dict[str, dict] = {}
    for place, h in headers.items():
        h["place"] = place
        messages.setdefault(h["message_id"], h)  # the same mail in two folders is one mail
        for other in h["parents"]:
            root[find(other)] = find(h["message_id"])
    groups: dict[str, list[dict]] = {}
    for i, h in messages.items():
        if h["date"]:
            groups.setdefault(find(i), []).append(h)
    return [{"thread_id": min(m["thread_id"] for m in g), "messages": sorted(g, key=lambda m: m["date"])} for g in groups.values()]


def _body(raw: bytes) -> str:
    """The new text of a mail, without what it quotes."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    try:
        part = message.get_body(preferencelist=("plain", "html"))
        text = part.get_content() if part else ""
        if part is not None and part.get_content_type() == "text/html":
            text = re.sub(r"<(style|script).*?</\1>|<[^>]+>", " ", text, flags=re.S | re.I)
    except (LookupError, ValueError, KeyError, AssertionError):
        return ""
    text = re.split(r"(?im)^\s*(?:-{2,}\s*(?:original|ursprüngliche).*|(?:on|am) .{5,120}(?:wrote|schrieb).*|(?:von|from|kimden):\s.+)$", text)[0]
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))[:8000]


def _between_people(thread: dict, me: str) -> bool:
    """Nobody's newsletter, invitation or robot, and the user is one of those who write or are written to."""
    messages = thread["messages"]
    if any(followups.is_bulk(m) or followups.is_noreply(m["sender_email"]) or followups.is_calendar(m) for m in messages):
        return False
    if not any(m["from_me"] for m in messages) and me not in followups.addresses(messages[-1]["to"]):
        return False
    return any(not m["from_me"] or set(followups.addresses(m["to"])) - {me} for m in messages)


def mail(client: Callable[[str], str], box: Mailbox, days: int, name: str, waiting: set[str] = frozenset()) -> Found:
    """Recent conversations with people, and older ones ``waiting`` to be read. What is open in them is for the local model."""
    threads, me = box.threads(days, waiting)
    found = Found()
    for thread in threads:
        read = [m for m in thread["messages"][-READ_MESSAGES:] if (m.get("body") or "").strip()]
        if not read or read[-1] is not thread["messages"][-1] or not _between_people(thread, me):
            continue
        other = next((m for m in reversed(thread["messages"]) if not m["from_me"]), None)
        if other:
            person, address = followups._name_of(other["from"], other["sender_email"])[1], other["sender_email"]
        else:
            address, person = next(((a, followups._name_of(f"{n} <{a}>", a)[1]) for n, a in getaddresses([read[-1]["to"]])
                                    if a and a.lower() != me), ("", ""))
        messages = [Message(name if m["from_me"] else followups._name_of(m["from"], m["sender_email"])[1], m["from_me"], m["date"],
                            f"{m['subject']}\n{m['body'].strip()}" if i == 0 else m["body"].strip(), _receivers(m, me, name))
                    for i, m in enumerate(read)]
        project = client(" ".join(f"{m['from']} {m['to']} {m['subject']}" for m in thread["messages"]))
        found.conversations.append(Conversation(_mail_key(thread), "mail", project, True, messages, person, address.lower()))
        last = thread["messages"][-1]
        found.events.append(Event(f"{_mail_key(thread)}:{_hash(last['message_id'])}", "mail", project, True, last["date"],
                                  f"{last['subject']}\n{last['body'].strip()[:1500]}", "told", address.lower(), last["from_me"]))
    return found


def _receivers(m: dict, me: str, name: str) -> str:
    names = [name if a.lower() == me else followups._name_of(f"{n} <{a}>", a)[1] for n, a in getaddresses([m["to"]]) if a]
    return ", ".join(names[:3]) + (f" and {len(names) - 3} others" if len(names) > 3 else "")


# ---------------------------------------------------------------------------- journals, tasks, sessions, repositories
_NEW_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?")
NEW_DAYS = 2          # entries this recent are read for what they decide or promise
MIN_LINE, MAX_LINE = 25, 500


def note_lines(text: str, today: date, within: int, changed: date | None = None) -> list[Line]:
    """The lines of a note that are new or name a close day: list items and paragraphs under a dated heading, without
    code and tables. ``changed``: the day for lines without a dated heading."""
    out: list[Line] = []
    parts: list[str] = []
    said, code = changed, False

    def close() -> None:
        line = clean(" ".join(parts), MAX_LINE)
        parts.clear()
        if len(line) < MIN_LINE:
            return
        due = next((d for d, _ in due_days(line, today, within)), None)
        if due or (said and today - timedelta(days=NEW_DAYS) <= said <= today):
            out.append(Line(line, min(said or today, today), due))

    for raw in text.splitlines():
        if raw.lstrip().startswith(("```", "~~~")):
            close()
            code = not code
        elif code or raw.lstrip().startswith(("|", ">", "<")):
            close()
        elif raw.startswith("#"):
            close()
            day = heading_day(raw)
            said = date.fromisoformat(day) if day else said if raw.startswith("###") else changed
        elif not raw.strip():
            close()
        else:
            if item := _NEW_ITEM.match(raw):
                close()
                raw = raw[item.end():]
            parts.append(raw.strip())
    close()
    return out


def journals(projects: Projects, today: date, within: int, max_age_days: int = 120) -> Found:
    """New lines of every project's ``journal.md``, and older ones with a day that comes close."""
    found = Found()
    for root in projects.roots:
        for path in sorted(root.glob("*/journal.md")):
            try:
                age = time.time() - path.stat().st_mtime
                if age > max_age_days * DAY or age < 300:  # someone may still be writing it
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            project = projects.of(path)
            lines = note_lines(text, today, within)
            if lines:
                private = not projects.is_shared(project) or projects.mentions_private(*(line.text for line in lines))
                found.notes.append(Note("journal", project, private, str(path), lines))
    return found


def joplin(projects: Projects, db: str, notebooks: list[str], today: date, within: int) -> Found:
    """Lines of the notes the user changed lately, in the notebooks a model may read."""
    found = Found()
    since = datetime.combine(today - timedelta(days=NEW_DAYS), datetime.min.time(), UTC)
    for title, body, notebook, at in work.joplin_notes(db, since):
        if notebook.lower() not in {n.lower() for n in notebooks}:
            continue
        lines = note_lines(body, today, within, datetime.fromtimestamp(at / 1000, UTC).date())
        if lines:
            found.notes.append(Note("joplin", notebook, projects.mentions_private(title, body), clean(title, 160), lines))
    return found


def odoo_due(projects: Projects, database: str, allowed: list[str], say: Any, now: datetime, today: date, within: int) -> Found:
    found = Found()
    everything = Everything([], [], [])
    tasks, _ = work.odoo_tasks(everything, database, None, now - timedelta(days=FRESH_DAYS), within, 500)
    for t in tasks:
        key = f"task-due:{_hash(t['project'], t['task'])}"
        if t["state"].startswith("1_"):
            found.over[key] = ("dropped" if "cancel" in t["state"] else "done", f"Odoo: {t['stage'] or t['state']}, {t['changed'][:10]}")
            continue
        if not t["due"] or date.fromisoformat(t["due"]) > today + timedelta(days=within):
            continue
        day = date.fromisoformat(t["due"])
        private = t["project"].lower() not in {a.lower() for a in allowed} or projects.mentions_private(t["task"], t["text"])
        found.signals.append(Signal(
            "due_task", key, "odoo", t["project"], say("due_task", project=t["project"], day=day, line=t["task"]), private,
            # long overdue is a stale entry more often than a forgotten duty
            nearness(max(day, today), today) if day >= today - timedelta(days=14) else 0.5, mark=t["due"], due_at=t["due"],
            fields={"subject": clean(t["task"], 200)}))
    return found


def coding(projects: Projects, folder: str, herdr: bool, now: datetime, name: str, known: set[str], days: int = 5) -> Found:
    """What coding sessions ended with: a question of the assistant may wait for the user, and its report may be about
    an open duty. ``known``: the sessions that waited at the last look. One the user closed no longer asks."""
    everything = Everything([str(r) for r in projects.roots], [], [])
    sessions, _ = work.sessions(everything, folder, now - timedelta(days=days), 200)
    try:
        states = {a["session"]: a["state"] for a in work.agents(everything)[0]} if herdr else {}
    except Unavailable:
        states = {}
    found = Found()
    if states:
        found.over = dict.fromkeys(known - {f"session:{s}" for s in states}, ("gone", "Herdr"))
    for s in sessions:
        key = f"session:{s['session']}"
        private = not projects.is_shared(s["project"]) or projects.mentions_private(s["user_said"], s["claude_said"])
        if s["last_speaker"] != "claude":
            found.over[key] = ("done", f"{name}, {s['at'][:10]}")
            continue
        hours = (now - datetime.fromisoformat(s["at"])).total_seconds() / HOUR
        if hours < (0.5 if states.get(s["session"]) == "blocked" else 3):
            continue
        found.events.append(Event(f"{key}:{s['at']}", "claude_code", s["project"], private, s["at"], s["claude_said"]))
        # a session that isn't open any more was often simply dropped
        if s["session"] in states or not states:
            found.conversations.append(Conversation(key, "claude_code", s["project"], private, [
                Message(name, True, s["at"], s["user_said"]), Message("Claude", False, s["at"], s["claude_said"])], "Claude", turns=True))
    return found


def repositories(projects: Projects, say: Any, now: datetime) -> Found:
    """The user's commits of the last days, and changes that were left uncommitted for days."""
    found = Found()
    everything = Everything([str(r) for r in projects.roots], [], [])
    commits, _, _ = work.commits(everything, now - timedelta(days=NEW_DAYS), 100)
    for c in commits:
        private = not projects.is_shared(c["project"]) or projects.mentions_private(c["subject"])
        found.events.append(Event(f"commit:{c['commit']}", "git", c["project"], private, c["at"], c["subject"], "committed"))
    for project, folder in projects.repositories():
        try:
            listed = _run(["git", "-C", str(folder), "status", "--porcelain", "-z", "--untracked-files=no"], 10)
        except Unavailable:
            continue
        key, times = f"dirty:{_hash(folder)}", []
        for entry in listed.split("\0"):
            path = folder / entry[3:]
            if len(entry) > 3 and path.is_file():
                times.append(path.stat().st_mtime)
        if not times:
            if not listed.strip("\0"):
                found.over[key] = ("done", f"Git: {folder.name}")
            continue
        days = int((now.timestamp() - max(times)) // DAY)
        if 2 <= days <= 21:
            found.signals.append(Signal(
                "unfinished", key, "git", project, say("unfinished", project=folder.name, count=len(times), days=days),
                not projects.is_shared(project) or projects.mentions_private(folder.name),
                0.7 if len(times) >= 3 else 0.6, mark=str(int(max(times)))))
    return found


def github(projects: Projects, say: Any, known: set[str]) -> Found:
    """Reviews somebody asked the user for and issues given to them, through the ``gh`` program's own sign-in. ``known``:
    the open ones of the last look: over when a complete answer no longer has them."""
    found, complete = Found(), True
    for kind, query in (("review", "review-requested:@me is:open is:pr"), ("assigned", "assignee:@me is:open")):
        answer = json.loads(_run(["gh", "api", "-X", "GET", "search/issues", "-f", f"q={query}", "-f", "per_page=50"], 20))
        items = answer.get("items") or []
        complete = complete and answer.get("incomplete_results") is False and answer.get("total_count") == len(items)
        for i in items:
            repo = i["repository_url"].split("/repos/")[-1]
            found.signals.append(Signal(
                kind, f"github:{_hash(i['html_url'])}", "github", repo, say(kind, project=repo, line=clean(i["title"], 140)),
                projects.mentions_private(repo, i["title"]), 0.8 if kind == "review" else 0.7, mark=i["updated_at"],
                fields={"subject": clean(i["title"], 200)}))
    if complete:
        found.over = dict.fromkeys(known - {s.key for s in found.signals}, ("gone", "GitHub"))
    return found


# ---------------------------------------------------------------------------- what the user looks at right now
_NO_SITE = re.compile(
    r"bank|sparkasse|paypal|klarna|n26|broker|mail|login|auth|account|konto|vault|password|medi|arzt|doctor|health|krank"
    r"|(?:^|\.)(?:google|bing|duckduckgo|ecosia|startpage)\.|chatgpt|claude\.ai|web\.whatsapp|youtube|(?:^localhost$|^[^.]+$)"
    r"|\.(?:local|lan|box|ts\.net|odoo\.sh)$|^\d+(?:\.\d+){3}$", re.IGNORECASE)
_NO_TITLE = re.compile(r"\b(log ?in|sign ?in|anmelde\w*|giriş yap|checkout|warenkorb|sepet|passwor[dt]|şifre|meet)\b", re.IGNORECASE)


def pages(histories: list[str], since: datetime) -> list[str]:
    """Titles of the public pages opened since then, newest first. Addresses are used to skip private sites only."""
    out: dict[str, float] = {}
    start = int((since.timestamp() + 11_644_473_600) * 1_000_000)  # Chromium counts microseconds from 1601
    for pattern in histories:
        home, _, rest = str(Path(pattern).expanduser()).partition("*")
        found = Path(home).glob(f"*{rest}") if rest else [Path(home)]
        for path in found:
            if not path.is_file():
                continue
            try:
                # the browser keeps this file locked; immutable reads it as it is on disk
                with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
                    rows = db.execute("SELECT u.url, u.title, v.visit_time FROM visits v JOIN urls u ON u.id = v.url"
                                      " WHERE v.visit_time > ? ORDER BY v.visit_time DESC LIMIT 200", (start,)).fetchall()
            except sqlite3.Error:
                continue
            for url, title, at in rows:
                parts = urlsplit(url)
                host = (parts.hostname or "").lower()
                if parts.scheme in ("http", "https") and title and not _NO_SITE.search(host) and not _NO_TITLE.search(title):
                    out[clean(title, 140)] = max(at, out.get(title, 0))
    return sorted(out, key=lambda t: out[t], reverse=True)
