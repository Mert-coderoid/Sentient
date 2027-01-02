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
import threading
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from itertools import chain
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sentient.folders.notes import heading_day
from sentient.proactivity import followups
from sentient.signals import calendar, mailtext, talks
from sentient.signals.dates import due_days
from sentient.signals.judge import Message
from sentient.worklog import readers as work
from sentient.worklog.readers import Projects, Unavailable, _run, clean, hide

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
    since: str | None = None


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
    partly: bool = False  # the user's own answers can't be seen here, so that something is open is never certain
    busy: bool = False  # somebody is still writing: it is read once it is quiet
    people: tuple[str, ...] = ()  # the addresses of the other side

    @property
    def mark(self) -> str:
        return _hash(*(f"{m.at}{m.who}" for m in self.messages[-1:]), *([READING] if self.source == "mail" else []))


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
    days: int = 2  # how old a new line of it may be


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
    mine: bool = True   # done or written by the user, a letter also by a colleague
    people: tuple[str, ...] = ()  # everybody of the other side who wrote it or got it


@dataclass
class Cover:
    """What one look saw of a source. ``keys``: what is there to be read by a model on this computer; the service knows
    which of them were. ``done``: what needs no model. Everything seen is in one of the four."""

    unit: str
    keys: set[str] = field(default_factory=set)
    done: int = 0
    filtered: Counter = field(default_factory=Counter)  # reason: how many were left out on purpose
    failed: int = 0
    days: int | None = None  # how far back it looks


@dataclass
class Found:
    signals: list[Signal] = field(default_factory=list)
    conversations: list[Conversation] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    over: dict[str, tuple[str, str]] = field(default_factory=dict)  # key: (done | dropped | gone, what proves it)
    coverage: dict[str, Cover] = field(default_factory=dict)
    talks: list[talks.Talk] = field(default_factory=list)
    meetings: list[calendar.Meeting] | None = None  # None: not read
    renamed: list[tuple[str, str, str]] = field(default_factory=list)  # (key it had in an earlier version, key, since when)

    def add(self, other: Found) -> None:
        self.signals += other.signals
        self.conversations += other.conversations
        self.notes += other.notes
        self.events += other.events
        self.over |= other.over
        self.talks += other.talks
        self.meetings = self.meetings if other.meetings is None else other.meetings
        self.coverage |= other.coverage
        self.renamed += other.renamed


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
READING = 2          # raised when mails are read in a better way: recent conversations are then read once more
_IMAP_DAY = "%d-%b-%Y"
FIND_DAYS = 90
FIND_BOXES, FIND_PIECE = 4, 100  # connections, and mails one of them looks through at a time; six were no faster
WHOLE_CHARS, QUOTES_COMPARED = 40_000, 3  # of a mail with what it quotes, and earlier mails it is compared with
FREE_MAIL = frozenset(("gmail", "googlemail", "outlook", "hotmail", "live", "yahoo", "icloud", "me", "proton", "protonmail", "aol", "zoho",
                       "gmx", "web", "t-online", "freenet", "yandex", "fastmail", "mail"))  # one address there is one person
READ_BYTES = 10_000_000  # the biggest mail opened for the user
ONE_DAYS = 60         # how far back the conversation behind a notice is looked for
FRESH_DAYS = 14      # a conversation that was silent for longer is not opened anew


def _folders(lines: list) -> list[str]:
    """The folders to read, from the server's list: without bin, junk and drafts. Where one folder holds every mail, as
    Gmail's does, only that one, because the others show the same mails again."""
    found = [m for line in lines if isinstance(line, bytes) and (m := re.match(rb'\((.*?)\) (?:"[^"]*"|NIL) (.+)', line))]
    everything = [m for m in found if b"\\All" in m[1].split()]
    return [m[2].decode().strip('"') for m in everything or found if not any(flag in m[1] for flag in (*_SKIP_FOLDERS, b"\\Noselect"))]


class Mailbox:
    """The mail account Himalaya is set up with, opened read-only: looking never marks a mail as read. Headers and texts
    stay in memory; texts are fetched only for people's recent conversations."""

    def __init__(self, config: str, account: str):
        self.config, self.account = config, account
        self.headers: dict[tuple[str, int, int], dict] = {}
        self._reading = threading.Lock()  # a chat about a notice can ask while the rules look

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
        """``(conversations, own address)`` with every mail of the last days that isn't in the bin, junk or drafts."""
        with self._reading:
            return self._all_threads(days, waiting)

    def _all_threads(self, days: int, waiting: set[str]) -> tuple[list[dict], str]:
        box, me = self._open()
        try:
            alive = set()
            since = (datetime.now(UTC) - timedelta(days=days)).strftime("%d-%b-%Y")
            for name in _folders(box.list()[1]):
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
            for m in [m for t in threads if not _left_out(t, me) or _only_copied(t, me) for m in _by_people(t)]:
                self._text(box, m)  # of all of them: any may hold the answer to something open elsewhere
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            with suppress(OSError, imaplib.IMAP4.error):
                box.logout()
        return threads, me

    def one(self, key: str, days: int = ONE_DAYS) -> tuple[dict | None, str]:
        """``(the conversation with this key, own address)`` with the texts of its last mails."""
        def find() -> dict | None:
            return next((t for t in _threads(dict(self.headers)) if _mail_key(t) == key), None)

        thread = find()
        if thread is None:
            self.threads(days)
            thread = find()
        box, me = self._open()
        try:
            for m in thread["messages"][-READ_MESSAGES:] if thread else []:
                self._text(box, m)
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            with suppress(OSError, imaplib.IMAP4.error):
                box.logout()
        return thread, me

    def find(self, words: list[str], since: str = "", until: str = "", most: int = 20, others: Iterable[list[str]] = ()) -> list[dict]:
        """The newest mails that hold every word, or every word of one of ``others``, as the mail server finds them, each with
        its text. Dates: YYYY-MM-DD.
        A server reads through every mail for this, which takes seconds: the last months first, older ones only when
        those don't hold enough, and a few connections read different mails at the same time."""
        ways: list[list[Any]] = []
        for some in (words, *others):
            way: list[Any] = []
            for w in [p for w in some if (p := re.sub(r'["\\\r\n]', "", w))]:  # some servers tell "é" from "e"
                spellings = list(dict.fromkeys((w, talks._fold(w))))
                way += [*(["OR"] if len(spellings) > 1 else []), *(part for s in spellings for part in ("TEXT", f'"{s}"'.encode()))]
            if way and way not in ways:
                ways.append(way)
        if not ways:
            return []
        asked: list[Any] = ways[0]
        if len(ways) > 1:  # one search for all of them: the server reads every mail for each
            asked = [part for n, way in enumerate(ways) for part in (*(["OR"] if n < len(ways) - 1 else []), f"({way[0]}", *way[1:-1], way[-1] + b")")]
        first, end = date.fromisoformat(since) if since else None, (date.fromisoformat(until) if until else datetime.now(UTC).date()) + timedelta(days=1)
        mine, boxes = threading.local(), []

        def box() -> imaplib.IMAP4_SSL:
            if not hasattr(mine, "box"):
                mine.box, mine.me = self._open()
                boxes.append(mine.box)
            return mine.box

        def look(job: tuple[str, str, list[str]]) -> list[dict]:
            name, numbers, span = job
            if box().select(f'"{name}"', readonly=True)[0] != "OK":
                return []
            validity, out = int(mine.box.response("UIDVALIDITY")[1][0] or 0), []
            uids = [int(u) for u in (mine.box.uid("search", "CHARSET", "UTF-8", numbers, *span, *asked)[1][0] or b"").split()][-most:]
            for pair in mine.box.uid("fetch", ",".join(map(str, uids)), f"(UID BODY.PEEK[HEADER.FIELDS ({_HEADERS})])")[1] if uids else []:
                if isinstance(pair, tuple) and (uid := re.search(rb"UID (\d+)", pair[0])):
                    out.append(_headers(pair[1], mine.me) | {"place": (name, validity, int(uid[1]))})
            return out

        def pieces() -> list[tuple[str, str]]:
            out = []
            for name in _folders(box().list()[1]):
                state, count = box().select(f'"{name}"', readonly=True)
                last = int(count[0] or 0) if state == "OK" else 0
                out += [(name, f"{max(1, high - FIND_PIECE + 1)}:{'*' if high == last else high}") for high in range(last, 0, -FIND_PIECE)]
            return out

        found: dict[str, dict] = {}
        try:
            with ThreadPoolExecutor(FIND_BOXES) as pool:
                parts = pool.submit(pieces).result()
                for back in (FIND_DAYS, 4 * FIND_DAYS, None):
                    start = end - timedelta(days=back) if back else first
                    if first and (start is None or start < first):
                        start = first
                    span = [*(("SINCE", start.strftime(_IMAP_DAY)) if start else ()), "BEFORE", end.strftime(_IMAP_DAY)]
                    for h in chain.from_iterable(pool.map(look, [(*part, span) for part in parts])):
                        found.setdefault(h["message_id"], h)
                    if len(found) >= most or start is None or start == first:
                        break
                    end = start
                newest = sorted(found.values(), key=lambda m: m["date"], reverse=True)[:most]
                list(pool.map(lambda m: self._text(box(), m), newest))
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            for b in boxes:
                with suppress(OSError, imaplib.IMAP4.error):
                    b.logout()
        return newest

    def with_person(self, name: str, most: int = 20) -> list[dict]:
        """The newest mails from or to somebody, by the headers already known, however the name is spelled."""
        words = talks._fold(name).split()
        known = {h["message_id"]: h for h in dict(self.headers).values() if h["date"] and all(w in talks._fold(f"{h['from']} {h['to']} {h['cc']}") for w in words)}
        newest = sorted(known.values(), key=lambda h: h["date"], reverse=True)[:most] if words else []
        if any("body" not in h for h in newest):
            box, _ = self._open()
            try:
                for h in newest:
                    self._text(box, h)
            except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
                raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
            finally:
                with suppress(OSError, imaplib.IMAP4.error):
                    box.logout()
        return newest

    def key_of(self, place: tuple[str, int, int]) -> str:
        """The conversation a mail belongs to, "" when it is older than what is kept in mind."""
        return next((_mail_key(t) for t in _threads(dict(self.headers)) if any(m.get("place") == place for m in t["messages"])), "")

    def read(self, place: tuple[str, int, int]) -> tuple[str, str] | None:
        """``(subject, text)`` of one mail, with who wrote it and when."""
        raw = self.whole(place, READ_BYTES)
        if not raw:
            return None
        h = _headers(raw, "")
        return h["subject"], "\n".join((h["from"], h["to"], h["date"], "", _body(raw)))

    def _text(self, box: imaplib.IMAP4_SSL, m: dict) -> None:
        if "body" in m:
            return
        folder, _, uid = m["place"]
        box.select(f'"{folder}"', readonly=True)
        data = box.uid("fetch", str(uid), "(BODY.PEEK[]<0.200000>)")[1]
        raw = next((p[1] for p in data if isinstance(p, tuple)), b"")
        m["body"], m["whole"] = _body(raw), _whole(raw)


    def whole(self, place: tuple[str, int, int], most: int) -> bytes | None:
        """A mail with its files; None when it is bigger than ``most``, and then it isn't fetched."""
        folder, validity, uid = place
        box, _ = self._open()
        try:
            box.select(f'"{folder}"', readonly=True)
            if int(box.response("UIDVALIDITY")[1][0] or 0) != validity:
                raise Unavailable("The mail folder was rebuilt.")
            size = re.search(rb"RFC822\.SIZE (\d+)", b"".join(p if isinstance(p, bytes) else p[0] for p in box.uid("fetch", str(uid), "(RFC822.SIZE)")[1] if p))
            if size is None:
                raise Unavailable("The mail isn't there any more.")
            if int(size[1]) > most:
                return None
            return next((p[1] for p in box.uid("fetch", str(uid), "(BODY.PEEK[])")[1] if isinstance(p, tuple)), b"")
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            with suppress(OSError, imaplib.IMAP4.error):
                box.logout()


def _may_hold_files(m: dict) -> bool:
    return m["headers"].get("content-type", "").lower().startswith(("multipart/mixed", "multipart/related"))


def _mail_key(thread: dict) -> str:
    return f"mail:{_hash(thread['thread_id'])}"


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


def _plain(raw: bytes, *, quoted: bool) -> tuple[str, str]:
    """``(subject, text)`` as it was sent, with or without the mail an HTML one quotes."""
    message = email.message_from_bytes(raw, policy=email.policy.default)
    part = message.get_body(preferencelist=("plain", "html"))
    text = part.get_content() if part else ""
    if part is not None and part.get_content_type() == "text/html":
        text = mailtext.from_html(text, quoted=quoted)
    return str(message.get("subject", "")), text


def _body(raw: bytes) -> str:
    """The new text of a mail, without what it quotes and without the signature."""
    try:
        subject, text = _plain(raw, quoted=False)
        return mailtext.new_words(text, subject)[:8000]
    except (LookupError, ValueError, KeyError, AssertionError):
        return ""


def _whole(raw: bytes) -> str:
    """Everything a mail says, the mails it quotes too."""
    try:
        return _plain(raw, quoted=True)[1][:WHOLE_CHARS]
    except (LookupError, ValueError, KeyError, AssertionError):
        return ""


def _words(m: dict, messages: list[dict]) -> str:
    """What one mail of a conversation says, with the answers written between the lines of the mail it quotes."""
    if "words" not in m:
        body = (m.get("body") or "").strip()
        earlier = [e["whole"] for e in messages if e["date"] < m["date"] and e.get("whole")][-QUOTES_COMPARED:]
        answers = mailtext.answers_within(m["whole"], earlier) if earlier and m.get("whole") else ""
        words = f"{body}\n\n{answers}".strip() if answers and answers not in body else body
        if not earlier and m.get("whole"):
            return words  # the mail it answers may still come into sight
        m["words"] = words
    return m["words"]


def _robot(m: dict) -> str:
    """Why nobody wrote this mail themselves; "" when somebody did."""
    if followups.is_noreply(m["sender_email"]) or (m.get("headers") or {}).get("auto-submitted", "no").lower() not in ("", "no"):
        return "automatic"
    return "invitation" if followups.is_calendar(m) else "newsletter" if followups.is_bulk(m) else ""


def _by_people(thread: dict) -> list[dict]:
    """The mails of a conversation that somebody wrote. An absence note or an invitation in between makes no robot of the
    others, and what the user answered is no newsletter, whatever its headers say."""
    answered = any(m["from_me"] for m in thread["messages"])
    return [m for m in thread["messages"] if not (why := _robot(m)) or (why == "newsletter" and answered)]


def _left_out(thread: dict, me: str) -> str:
    """Why nobody waits in this conversation: a newsletter, a robot, an invitation, or the user is none of those who
    write or are written to. "" when it is between people."""
    messages = _by_people(thread)
    if not messages:
        return _robot(thread["messages"][-1])
    if not any(m["from_me"] for m in messages) and me not in followups.addresses(messages[-1]["to"]):
        return "not_to_the_user"
    return "" if any(not m["from_me"] or set(followups.addresses(m["to"])) - {me} for m in messages) else "to_oneself"


def _only_copied(thread: dict, me: str) -> bool:
    """Others talk and the user is kept informed: nobody waits for them there, but it can show that something is settled."""
    return _left_out(thread, me) == "not_to_the_user" and any(me in followups.addresses(f"{m['to']}, {m['cc']}") for m in _by_people(thread))


def firm(address: str) -> str:
    """The domain of a firm's address: who writes from it speaks for the same side. "" for a public mail provider."""
    domain = address.rpartition("@")[2].lower()
    return "" if domain.split(".")[0] in FREE_MAIL else domain


def ours(address: str, me: str) -> bool:
    """The user or a colleague."""
    return address.lower() == me or (bool(firm(me)) and firm(address) == firm(me))


def _letters(thread: dict, project: str, me: str) -> list[Event]:
    """Every mail of a conversation: each may settle something, also what was asked in another one."""
    out, messages = [], _by_people(thread)
    for m in messages:
        if text := _words(m, messages):
            from_us = ours(m["sender_email"], me)
            others = _others([m], me)
            if others:  # among colleagues alone nobody else was told anything
                out.append(Event(f"{_mail_key(thread)}:{_hash(m['message_id'])}", "mail", project, True, m["date"],
                                 f"{m['subject']}\n{text}", "told", others[0], from_us, others))
    return out


def _others(messages: list[dict], me: str) -> tuple[str, ...]:
    """Everybody of the other side, who wrote first."""
    found = [a for m in messages for a in (m["sender_email"].lower(), *followups.addresses(f"{m['to']}, {m['cc']}"))]
    return tuple(dict.fromkeys(a for a in found if a and not ours(a, me)))


def mail(client: Callable[[str], str], box: Mailbox, days: int, name: str, waiting: set[str] = frozenset(), now: datetime | None = None) -> Found:
    """Recent conversations with people, and older ones ``waiting`` to be read. What is open in them is for the local model."""
    threads, me = box.threads(days, waiting)
    found, cover = Found(), Cover("conversation", days=days)
    found.coverage["mail"] = cover
    fresh = (now - timedelta(days=FRESH_DAYS)).isoformat() if now else ""
    for thread in threads:
        said, reason = _by_people(thread), _left_out(thread, me)
        # who writes says more than what they write about
        project = client(" ".join(f"{m['from']} {m['to']}" for m in said)) or client(" ".join(m["subject"] for m in said))
        if reason:
            cover.filtered[reason] += 1
            if _only_copied(thread, me):
                found.events += _letters(thread, project, me)
            continue
        found.events += _letters(thread, project, me)
        if said[-1]["date"] < fresh and _mail_key(thread) not in waiting:
            cover.filtered["silent_for_long"] += 1
            continue
        read = [m for m in said[-READ_MESSAGES:] if _words(m, said)]
        if not read or read[-1] is not said[-1]:
            cover.failed += 1  # an empty mail, or one whose text can't be read
            continue
        cover.keys.add(_mail_key(thread))
        other = next((m for m in reversed(said) if not m["from_me"]), None)
        if other:
            person, address = followups._name_of(other["from"], other["sender_email"])[1], other["sender_email"]
        else:
            address, person = next(((a, followups._name_of(f"{n} <{a}>", a)[1]) for n, a in getaddresses([read[-1]["to"]])
                                    if a and a.lower() != me), ("", ""))
        found.conversations.append(Conversation(_mail_key(thread), "mail", project, True, _messages(read, said, me, name), person, address.lower(),
                                                people=_others(said, me)))
    return found


def _messages(read: list[dict], said: list[dict], me: str, name: str) -> list[Message]:
    return [Message(name if m["from_me"] else followups._name_of(m["from"], m["sender_email"])[1], m["from_me"], m["date"],
                    f"{m['subject']}\n{_words(m, said)}" if i == 0 else _words(m, said), _receivers(m, me, name),
                    *((m["message_id"], m.get("place")) if _may_hold_files(m) else ()), ours=ours(m["sender_email"], me))
            for i, m in enumerate(read)]


def one_mail(box: Mailbox, key: str, name: str) -> Conversation | None:
    """One conversation by its key, whatever its age. None when it isn't in the mailbox any more."""
    thread, me = box.one(key)
    if thread is None:
        return None
    said = _by_people(thread) or thread["messages"]
    read = [m for m in said[-READ_MESSAGES:] if _words(m, said)]
    return Conversation(key, "mail", "", True, _messages(read, said, me, name), people=_others(said, me)) if read else None


def _receivers(m: dict, me: str, name: str) -> str:
    names = [name if a.lower() == me else followups._name_of(f"{n} <{a}>", a)[1] for n, a in getaddresses([m["to"]]) if a]
    return ", ".join(names[:3]) + (f" and {len(names) - 3} others" if len(names) > 3 else "")


# ---------------------------------------------------------------------------- journals, tasks, sessions, repositories
_NEW_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?")
NEW_DAYS = 2          # entries this recent are read for what they decide or promise
OLD_DAYS = 120        # a note untouched for longer isn't looked through for a close day
MIN_LINE, MAX_LINE = 25, 500


def note_lines(text: str, today: date, within: int, changed: date | None = None, days: int = NEW_DAYS) -> list[Line]:
    """The lines of a note that are new or name a close day: list items and paragraphs under a dated heading, without
    code and tables. ``changed``: the day for lines without a dated heading. ``days``: how old a new one may be."""
    out: list[Line] = []
    parts: list[str] = []
    said, code = changed, False

    def close() -> None:
        line = clean(" ".join(parts), MAX_LINE)
        parts.clear()
        if len(line) < MIN_LINE:
            return
        due = next((d for d, _ in due_days(line, today, within)), None)
        if due or (said and today - timedelta(days=days) <= said <= today):
            out.append(Line(line, min(said or today, today), due))

    # hidden section by section: a mail copied into one is only recognised while its lines are together
    for raw in "".join(map(hide, re.split(r"(?m)^(?=#)", text))).splitlines():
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


def journals(projects: Projects, names: list[str], today: date, within: int, days: int = NEW_DAYS, known: dict | None = None) -> Found:
    """New lines of every project's journal, and older ones with a day that comes close. ``known`` keeps the lines of
    files that didn't change since the last look."""
    found, files, lines_seen = Found(), Cover("file", days=OLD_DAYS), Cover("line", days=days)
    found.coverage = {"journal": files, "journal_lines": lines_seen}
    known = {} if known is None else known
    for project, path in projects.files(names):
        try:
            changed = path.stat().st_mtime
            age = time.time() - changed
            if age > OLD_DAYS * DAY:
                files.filtered["untouched_for_long"] += 1
                continue
            if age < 300:  # someone may still be writing it
                files.filtered["being_written"] += 1
                continue
            stamp = (changed, today, within, days)
            if known.get(path, ("",))[0] != stamp:
                known[path] = stamp, note_lines(path.read_text(encoding="utf-8", errors="replace"), today, within, days=days)
        except OSError:
            files.failed += 1
            continue
        files.done += 1
        lines = known[path][1]
        if lines:
            private = not projects.is_shared(project) or projects.mentions_private(*(line.text for line in lines))
            found.notes.append(Note("journal", project, private, str(path), lines, days))
            _cover_lines(lines_seen, found.notes[-1])
    return found


def _cover_lines(cover: Cover, note: Note) -> None:
    if note.private:
        cover.filtered["private"] += len(note.lines)
    else:
        cover.keys |= {f"line:{line.key(note.project)}" for line in note.lines}


def joplin(projects: Projects, db: str, notebooks: list[str], say: Any, now: datetime, today: date, within: int, known: set[str], days: int = NEW_DAYS) -> Found:
    """New lines of the notes the user changed lately, in the notebooks a model may read, and older ones with a day that
    comes close. To-dos are tasks: Joplin itself says whether they are done. ``known``: those open at the last look."""
    found, notes, lines_seen = Found(), Cover("note", days=OLD_DAYS), Cover("line", days=days)
    found.coverage = {"joplin": notes, "joplin_lines": lines_seen}
    allowed = {n.lower() for n in notebooks}
    for n in work.joplin_notes(db, datetime.combine(today - timedelta(days=OLD_DAYS), datetime.min.time(), UTC), open_todos=True):
        project, private = projects.named(n.notebook), n.notebook.lower() not in allowed or projects.mentions_private(n.title, n.body)
        if n.todo:
            if n.done:
                found.over[f"joplin:{n.id}"] = ("done", f"Joplin, {work.local_day(n.done)}")
                continue
            found.signals.append(_task(f"joplin:{n.id}", "joplin", project, private, clean(n.title, 160), work.local_day(n.due) if n.due else "", False,
                                       _iso(n.created), _iso(n.changed), say, now, today, within))
        if n.changed < (now - timedelta(days=OLD_DAYS)).timestamp():
            continue
        if n.notebook.lower() not in allowed:
            notes.filtered["other_notebook"] += not n.todo
            continue
        notes.done += not n.todo
        if lines := note_lines(n.body, today, within, datetime.fromtimestamp(n.changed, UTC).date(), days):
            found.notes.append(Note("joplin", project, private, clean(n.title, 160), lines, days))
            _cover_lines(lines_seen, found.notes[-1])
    found.over |= dict.fromkeys(known - {s.key for s in found.signals} - set(found.over), ("gone", "Joplin"))
    return found


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


def _pressing(due: str, starred: bool, changed: str, today: date, now: datetime) -> float:
    """How much an open task without a close day matters: a day further off, a star and recent work on it each count.
    None of them alone is a reason to speak up."""
    lately = (now - datetime.fromisoformat(changed)).days <= FRESH_DAYS
    return 0.5 + 0.05 * bool(due and due >= today.isoformat()) + 0.15 * starred + 0.1 * lately


def _task(key: str, source: str, project: str, private: bool, line: str, due: str, starred: bool, created: str, changed: str, say: Any, now: datetime, today: date, within: int) -> Signal:
    """An open task of a list the user keeps. Its day is one of the things that make it pressing."""
    day = date.fromisoformat(due) if due else None
    if day and day <= today + timedelta(days=within):
        kind, text = "due_task", say("due_task", project=project, day=day, line=line)
        # long overdue is a stale entry more often than a forgotten duty
        value = nearness(max(day, today), today) if day >= today - timedelta(days=14) else 0.5
    else:
        kind, text, value = "open_task", say("open_task", project=project, since=created[:10], line=line), _pressing(due, starred, changed, today, now)
    return Signal(kind, key, source, project, text, private, value, mark=f"{due}{'*' * starred}", due_at=due or None, fields={"subject": clean(line, 200)}, since=created)


def odoo_tasks(projects: Projects, database: str, allowed: list[str], say: Any, now: datetime, today: date, within: int, known: set[str]) -> Found:
    """Every open task of the user's own Odoo, known by its record: a name can change, and two tasks can share one.
    ``known``: the open ones of the last look."""
    found, cover = Found(), Cover("task")
    found.coverage["odoo"] = cover
    tasks, _ = work.odoo_tasks(Everything([], [], []), database, None, now - timedelta(days=FRESH_DAYS), within, 5000, every_open=True)
    for t in tasks:
        key = f"odoo:{database}:{t['id']}"
        found.renamed.append((f"task-due:{_hash(t['project'], t['task'])}", key, t["created"]))
        if t["state"].startswith("1_"):
            found.over[key] = ("dropped" if "cancel" in t["state"] else "done", f"Odoo: {t['stage'] or t['state']}, {t['changed'][:10]}")
            continue
        cover.done += 1
        private = t["project"].lower() not in {a.lower() for a in allowed} or projects.mentions_private(t["task"], t["text"])
        found.signals.append(_task(key, "odoo", t["project"], private, t["task"], t["due"], t["starred"], t["created"], t["changed"], say, now, today, within))
    here = {s.key for s in found.signals} | {old for old, _, _ in found.renamed}
    found.over |= dict.fromkeys(known - here - set(found.over), ("gone", "Odoo"))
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
    found, cover = Found(), Cover("session", days=days)
    found.coverage["claude_code"] = cover
    if states:
        found.over = dict.fromkeys(known - {f"session:{s}" for s in states}, ("gone", "Herdr"))
    for s in sessions:
        key = f"session:{s['session']}"
        project = projects.called(s["project"]) if s["project"] else ""
        private = not projects.is_shared(project) or projects.mentions_private(s["user_said"], s["claude_said"])
        if s["last_speaker"] != "claude":
            found.over[key] = ("done", f"{name}, {s['at'][:10]}")
            cover.filtered["the_user_spoke_last"] += 1
            continue
        hours = (now - datetime.fromisoformat(s["at"])).total_seconds() / HOUR
        if hours < (0.5 if states.get(s["session"]) == "blocked" else 3):
            cover.filtered["still_going_on"] += 1
            continue
        found.events.append(Event(f"{key}:{s['at']}", "claude_code", project, private, s["at"], s["claude_said"]))
        # a session that isn't open any more was often simply dropped
        if s["session"] in states or not states:
            found.conversations.append(Conversation(key, "claude_code", project, private, [
                Message(name, True, s["at"], s["user_said"]), Message("Claude", False, s["at"], s["claude_said"])], "Claude", turns=True))
            cover.keys.add(key)
        else:
            cover.filtered["not_open_any_more"] += 1
    return found


def repositories(projects: Projects, say: Any, now: datetime, days: int = NEW_DAYS) -> Found:
    """The user's commits of the last days, and changes that were left uncommitted for days."""
    found = Found()
    everything = Everything([str(r) for r in projects.roots], [], [])
    commits, _, failed = work.commits(everything, now - timedelta(days=days), 500)
    cover = found.coverage["git"] = Cover("repository", days=days, failed=failed)
    for c in commits:
        project = projects.called(c["project"])
        private = not projects.is_shared(project) or projects.mentions_private(c["subject"])
        found.events.append(Event(f"commit:{c['commit']}", "git", project, private, c["at"], c["subject"], "committed"))
    seen = list(projects.repositories())
    cover.done = len(seen) - failed
    for project, folder in seen:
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
        idle = int((now.timestamp() - max(times)) // DAY)
        if 2 <= idle <= 21:
            found.signals.append(Signal(
                "unfinished", key, "git", project, say("unfinished", project=folder.name, count=len(times), days=idle),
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
    found.coverage["github"] = Cover("request", done=len(found.signals))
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


# ---------------------------------------------------------------- phone
PHONE_DAYS = 14
PHONE_QUIET = timedelta(minutes=20)
_OWN = {"you", "siz", "sen", "ben", "du", "ich", "me"}  # how a phone names the user in a notification


def _by_the_user(message: dict, other: str, me: str) -> bool:
    """What the source says goes first. Only a notification doesn't say it (``mine`` None): there the name decides, unless it is the
    name of the other person, who may be called Ben."""
    if (mine := message.get("mine")) is not None:
        return bool(mine)
    who = message["who"].casefold()
    return who != other.casefold() and who in _OWN | {me.casefold()}


def phone(chats: list[dict], me: str, now: datetime) -> Found:
    """Chats with one person, as far as the phone announced them."""
    found, cover = Found(), Cover("conversations", days=PHONE_DAYS)
    found.coverage["phone"] = cover
    for chat in chats:
        if chat["group"]:
            cover.filtered["group"] += 1
            continue
        key, first = f"phone:{_hash(chat['id'])}", (now - timedelta(days=PHONE_DAYS)).isoformat()
        messages = [Message(me if (mine := _by_the_user(m, chat["name"], me)) else m["who"], mine, m["at"], m["text"]) for m in chat["messages"] if m["at"] >= first]
        if not messages:
            continue
        cover.keys.add(key)
        found.conversations.append(Conversation(
            key, "phone", "", True, messages, chat["name"], key, partly=not chat.get("whole"), busy=now - datetime.fromisoformat(messages[-1].at) < PHONE_QUIET))
        found.events += [Event(f"{key}:{m['id']}", "phone", "", True, m["at"], m["text"], address=key, mine=False)
                         for m, said in zip([m for m in chat["messages"] if m["at"] >= first], messages, strict=True) if not said.mine]
    return found
