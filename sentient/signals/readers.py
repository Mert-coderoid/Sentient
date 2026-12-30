"""Notice things that may need the user, with rules and without a model. Everything here runs on this computer and only
reads. A reader raises :class:`Unavailable` when its source can't be read, so nothing is taken for solved by mistake."""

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
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sentient.proactivity import followups
from sentient.signals.dates import due_days
from sentient.worklog import readers as work
from sentient.worklog.readers import Projects, Unavailable, _run, clean

HOUR, DAY = 3600, 86400


@dataclass
class Signal:
    kind: str
    key: str
    source: str
    project: str
    text: str
    private: bool
    value: float
    mark: str = ""
    due_at: str | None = None
    # What others wrote, and what it is. Only the local model reads it: it is never stored nor told as it stands.
    item: str = ""
    about: str = ""
    fields: dict[str, Any] = field(default_factory=dict)  # names and numbers for the notice
    dates: tuple[str, ...] = ()  # days the item names: a deadline must be one of them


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


def _mark(day: date, today: date) -> str:
    """Worth hearing twice: once ahead of time, and again on the day before."""
    return f"{day}{' soon' if day <= today + timedelta(days=1) else ''}"


# ---------------------------------------------------------------------------- mail
_SKIP_FOLDERS = (b"\\Trash", b"\\Junk", b"\\Drafts")
_HEADERS = ("FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES LIST-UNSUBSCRIBE LIST-ID PRECEDENCE "
            "AUTO-SUBMITTED CONTENT-TYPE")


class Mailbox:
    """The mail account Himalaya is set up with, opened read-only: looking never marks a mail as read. Headers stay in
    memory; the text is fetched only for the few conversations that seem to wait."""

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

    def threads(self, days: int) -> tuple[list[dict], str]:
        """``(conversations, own address)`` with every mail of the last days that isn't in the bin, junk or drafts."""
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
            for t in threads:
                self._text(box, t["messages"][-1])
        except (OSError, imaplib.IMAP4.error, IndexError, ValueError) as exc:
            raise Unavailable(f"The mailbox stopped answering ({type(exc).__name__}).") from None
        finally:
            with suppress(OSError, imaplib.IMAP4.error):
                box.logout()
        return threads, me

    def _text(self, box: imaplib.IMAP4_SSL, m: dict) -> None:
        if "body" in m or followups.is_bulk(m) or followups.is_noreply(m["sender_email"]):
            return
        folder, _, uid = m["place"]
        box.select(f'"{folder}"', readonly=True)
        data = box.uid("fetch", str(uid), "(BODY.PEEK[]<0.200000>)")[1]
        raw = next((p[1] for p in data if isinstance(p, tuple)), b"")
        m["body"] = _body(raw)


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


def mail(client: Callable[[str], str], box: Mailbox, cfg: Any, say: Any, now: datetime, today: date, due_within: int) -> list[Signal]:
    """Conversations that may wait for the user: one signal each. Whether they really do is for the local model."""
    threads, me = box.threads(cfg.max_age_days)
    out = []
    for thread in threads:
        last = thread["messages"][-1]
        body = f"{last['subject']}\n{last.get('body') or ''}"
        key = f"mail:{_hash(thread['thread_id'])}"
        project = client(" ".join(f"{m['from']} {m['to']} {m['subject']}" for m in thread["messages"]))
        candidate, _ = followups.classify("email_imap", thread, {me}, cfg, now)
        if candidate is not None and candidate.kind == followups.WAITING_ON_THEM:
            subject = clean(followups.clean_subject(last["subject"]) or "-", 90)
            out.append(Signal(candidate.kind, key, "mail", project, say(candidate.kind, person=candidate.person_full, days=candidate.days),
                              True, 0.72, mark=_hash(last["message_id"]), item=subject,
                              fields={"person": candidate.person_full, "days": candidate.days}))
            continue
        personal = not (last["from_me"] or followups.is_bulk(last) or followups.is_noreply(last["sender_email"]))
        days = [d for d, _ in due_days(body, today, due_within)] if personal and me in followups.addresses(last["to"]) else []
        if candidate is None and not days:
            continue
        waited = max(0, (now - datetime.fromisoformat(last["date"])).days)
        asked = bool(followups._ASK_RE.search(body))
        value = 0.76 if not asked else 0.86 if waited >= 5 else 0.8
        person = followups._name_of(last["from"], last["sender_email"])[1]
        others = len(followups.addresses(last["to"])) + len(followups.addresses(last["cc"])) - 1
        out.append(Signal(
            followups.WAITING_ON_YOU, key, "mail", project, say(followups.WAITING_ON_YOU, person=person, days=waited), True,
            max(value, nearness(min(days), today)) if days else value, mark=_hash(last["message_id"]),
            item=f"Subject: {last['subject']}\n\n{(last.get('body') or '').strip()[:1800]}",
            about=f"Email from {person} to {{me}}{f' and {others} others' if others > 0 else ''}, received {waited} days ago.",
            fields={"person": person}, dates=tuple(d.isoformat() for d in days)))
    return out


# ---------------------------------------------------------------------------- journals, tasks, sessions, repositories
def journals(projects: Projects, say: Any, today: date, within: int, max_age_days: int = 120) -> list[Signal]:
    """Days that a project's ``journal.md`` says something is due."""
    out = []
    for root in projects.roots:
        for path in root.glob("*/journal.md"):
            try:
                if time.time() - path.stat().st_mtime > max_age_days * DAY:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            project = projects.of(path)
            for day, line in due_days(text, today, within):
                out.append(Signal("due", f"journal-due:{_hash(project, day, line)}", "journal", project,
                                  say("due_note", project=project, day=day, line=clean(line, 220)),
                                  not projects.is_shared(project) or projects.mentions_private(line), nearness(day, today),
                                  mark=_mark(day, today), due_at=day.isoformat(), item=clean(line, 600), dates=(day.isoformat(),),
                                  about=f"A line from {{me}}'s own notes on the project {project}."))
    return out


def odoo_due(projects: Projects, database: str, allowed: list[str], say: Any, today: date, within: int) -> list[Signal]:
    everything = Everything([], [], [])
    tasks, _ = work.odoo_tasks(everything, database, None, datetime.now(UTC), within, 50)
    out = []
    for t in tasks:
        if not t["due"] or t["state"].startswith("1_"):
            continue
        day = date.fromisoformat(t["due"])
        private = t["project"].lower() not in {a.lower() for a in allowed} or projects.mentions_private(t["task"], t["text"])
        out.append(Signal("due_task", f"task-due:{_hash(t['project'], t['task'])}", "odoo", t["project"],
                          say("due_task", project=t["project"], day=day, line=t["task"]), private,
                          # long overdue is a stale entry more often than a forgotten duty
                          nearness(max(day, today), today) if day >= today - timedelta(days=14) else 0.5,
                          mark=_mark(day, today), due_at=t["due"]))
    return out


def waiting_agents(projects: Projects, folder: str, herdr: bool, say: Any, now: datetime) -> list[Signal]:
    """Coding sessions that end with a question the user hasn't answered, and agents that are blocked."""
    everything = Everything([str(r) for r in projects.roots], [], [])
    sessions, _ = work.sessions(everything, folder, now - timedelta(days=5), 200)
    try:
        states = {a["session"]: a["state"] for a in work.agents(everything)[0]} if herdr else {}
    except Unavailable:
        states = {}
    out = []
    for s in sessions:
        hours = (now - datetime.fromisoformat(s["at"])).total_seconds() / HOUR
        blocked = states.get(s["session"]) == "blocked"
        asked = s["last_speaker"] == "claude" and "?" in s["claude_said"][-220:]
        if not (asked or blocked) or hours < (0.5 if blocked else 3):
            continue
        # a session that is still open in Herdr is work in hand; a closed one was often simply dropped
        value = 0.85 if blocked else 0.75 if s["session"] in states else 0.55
        out.append(Signal("agent_waiting", f"session:{s['session']}", "claude_code", s["project"],
                          say("agent_waiting", project=s["project"], hours=int(hours), line=s["claude_said"][-200:]),
                          not projects.is_shared(s["project"]) or projects.mentions_private(s["user_said"], s["claude_said"]),
                          value, mark=s["at"], item=s["claude_said"],
                          about=f"The last message of a coding assistant to {{me}} in the project {s['project']}."))
    return out


def unfinished(projects: Projects, say: Any, now: datetime) -> list[Signal]:
    """Repositories with changes that were left uncommitted for days."""
    out = []
    for project, folder in projects.repositories():
        try:
            listed = _run(["git", "-C", str(folder), "status", "--porcelain", "-z", "--untracked-files=no"], 10)
        except Unavailable:
            continue
        times = []
        for entry in listed.split("\0"):
            path = folder / entry[3:]
            if len(entry) > 3 and path.is_file():
                times.append(path.stat().st_mtime)
        if not times:
            continue
        days = int((now.timestamp() - max(times)) // DAY)
        if 2 <= days <= 21:
            out.append(Signal("unfinished", f"dirty:{_hash(folder)}", "git", project,
                              say("unfinished", project=folder.name, count=len(times), days=days),
                              not projects.is_shared(project) or projects.mentions_private(folder.name),
                              0.7 if len(times) >= 3 else 0.6, mark=str(int(max(times)))))
    return out


def github(projects: Projects, say: Any) -> list[Signal]:
    """Reviews somebody asked the user for and issues given to them, through the ``gh`` program's own sign-in."""
    out = []
    for kind, query in (("review", "review-requested:@me is:open is:pr"), ("assigned", "assignee:@me is:open")):
        found = json.loads(_run(["gh", "api", "-X", "GET", "search/issues", "-f", f"q={query}", "-f", "per_page=20"], 20))
        for i in found.get("items") or []:
            repo = i["repository_url"].split("/repos/")[-1]
            out.append(Signal(kind, f"github:{_hash(i['html_url'])}", "github", repo,
                              say(kind, project=repo, line=clean(i["title"], 140)),
                              projects.mentions_private(repo, i["title"]), 0.8 if kind == "review" else 0.7, mark=i["updated_at"],
                              item=clean(i["title"], 200)))
    return out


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
