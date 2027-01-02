"""Questions with an exact answer: how much, how many, how long, and how it stood on a day.

A search shows the best few hits, so a sum over hits is wrong. Here the whole store is read and plain code counts; the model
picks one of a few fixed questions and never writes SQL. Every answer says what it couldn't count."""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sentient.documents.details import fold
from sentient.documents.links import STRENGTH, same_name
from sentient.memory import scopes as memory_scopes
from sentient.memory.facts import valid_from
from sentient.signals import talks
from sentient.worklog import readers
from sentient.worklog.readers import Unavailable

PAUSE, ALONE = timedelta(minutes=30), timedelta(minutes=5)  # longer without a word or commit is not work; a single one counts for a little
LINES, CHARS, HEAD, UNCLEAR, ADDRESS = 25, 180, 4000, 5, 2
_CREDIT = ("gutschrift", "credit note", "stornorechnung", "iade faturasi")


def _local(at: str) -> date:
    moment = datetime.fromisoformat(at)
    return moment.astimezone().date() if moment.tzinfo else moment.date()


def _amount(value: str) -> tuple[Decimal, str] | None:
    number, _, currency = value.partition(" ")
    try:
        return Decimal(number), currency or "no currency"
    except InvalidOperation:
        return None


def _within(day: str, since: str, until: str) -> bool:
    return (not since or day >= since) and (not until or day <= until)


def spans(moments: Iterable[tuple[datetime, str]]) -> dict[str, dict[str, timedelta]]:
    """``{project: {day: time}}``. The time up to a moment goes to the project of that moment, once: two sessions side by side
    don't make a day longer."""
    out: dict[str, dict[str, timedelta]] = defaultdict(lambda: defaultdict(timedelta))
    before = None
    for at, project in sorted(set(moments)):
        gap = at - before if before else None
        out[project][at.astimezone().date().isoformat()] += gap if gap is not None and gap <= PAUSE else ALONE
        before = at
    return out


@dataclass(frozen=True)
class Paper:
    id: str
    name: str
    content: str  # hash of its words
    text: str
    fields: dict[str, dict]

    def value(self, field: str) -> str:
        return self.fields.get(field, {}).get("value", "")

    @property
    def all_words(self) -> str:
        return f"{self.text} {fold(self.name)} {fold(' '.join(f['value'] for f in self.fields.values()))}"


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", fold(text))


def _best(bill: list[Paper], field: str) -> tuple[str, set[str]]:
    """``(origin, values)`` that the copies of one bill give with the best proof, in whatever order they come."""
    found: dict[str, set[str]] = defaultdict(set)
    for p in bill:
        if p.value(field):
            found[p.fields[field]["origin"]].add(p.value(field))
    origin = max(found, key=lambda o: STRENGTH.get(o, 0), default="")
    return origin, found.get(origin, set())


def same_bills(papers: list[Paper]) -> list[list[Paper]]:
    """The papers, copies of one bill together. Every firm counts from one, so a number makes one bill only for the same sender.
    Where a sender isn't known, day and amount have to be the same too. The order of the files plays no part."""
    def differ(a: Paper, b: Paper) -> bool:
        return all(a.value(f) and b.value(f) and a.value(f) != b.value(f) for f in ("day", "amount"))

    def equal(a: Paper, b: Paper) -> bool:
        return all(a.value(f) and a.value(f) == b.value(f) for f in ("day", "amount"))

    def one_bill(a: Paper, b: Paper) -> bool:
        if a.content == b.content:
            return True
        if not a.value("invoice_number") or fold(a.value("invoice_number")) != fold(b.value("invoice_number")):
            return False
        firm = same_name(a.value("sender"), b.value("sender")) if a.value("sender") and b.value("sender") else None
        return firm is not False and (not differ(a, b) if firm else equal(a, b))

    out: list[list[Paper]] = []
    for p in sorted(papers, key=lambda p: (not p.value("sender"), p.id)):  # those with a sender first: one without can't tie two firms
        near = [b for b in out if any(one_bill(p, q) for q in b)]
        if near and (p.value("sender") or len(near) == 1):
            near[0].extend([*(q for b in near[1:] for q in b), p])
            out = [b for b in out if not any(b is n for n in near[1:])]
        elif not near:
            out.append([p])
        else:
            near[0].append(p)  # a copy of one of them: same number, day and amount
    return [sorted(b, key=lambda p: p.id) for b in out]


def _not_the_users(bill: list[Paper], names: list[list[str]]) -> str:
    """Why a bill isn't known to be one to the user; "" when it is. What a paper states as its recipient goes before its words."""
    def named(words: Iterable[str]) -> bool:
        return any(set(n) <= set(words) for n in names)

    if any(named(_words(p.value("sender"))) for p in bill):
        return "perhaps_written_by_the_user"
    if stated := [_words(p.value("recipient")) for p in bill if p.value("recipient")]:
        part = {w for n in names for w in n}
        return "" if any(map(named, stated)) else "recipient_unknown" if any(part & set(w) for w in stated) else "addressed_to_somebody_else"
    if any(named(_words(next((ln for ln in p.text.splitlines() if ln.strip()), ""))) for p in bill):  # letterhead of the user's own bill, or the address of one to them
        return "perhaps_written_by_the_user"
    # an address is a short line of its own; in a longer one the name is that of a contact, or of who did the work
    lines = [w for p in bill for line in p.text[:HEAD].splitlines() if (w := _words(line))]
    return "" if any(set(n) <= set(w) and len(w) <= len(n) + ADDRESS for w in lines for n in names) else "recipient_unknown"


class Figures:
    def __init__(self, app: Any):
        self.app = app

    # ------------------------------------------------------------------ money
    async def spending(self, since: str = "", until: str = "", about: str = "", ids: Iterable[str] = ()) -> dict:
        """What the user was billed, summed per currency. A bill counts when a paper proves that it is one, that it is the user's and
        what it comes to; every other one is told apart by its reason, also when it was asked for by its id. Whether a bill was paid
        isn't known here."""
        docs, only, words = self.app.documents, set(ids), fold(about).split()
        names = [w for n in (self.app.config.assistant.user_name or "", *self.app.config.meeting_texts.my_names) if len(w := _words(n)) > 1]
        rows = await self.app.store.fetchall(
            "SELECT d.id, d.name, d.read_hash FROM documents d JOIN document_fields f ON f.doc = d.id AND f.name = 'type' AND f.ended_at IS NULL"
            " WHERE d.state = 'read' AND f.value = 'invoice' ORDER BY d.id")
        held = await docs.held("to_claude")
        kept, rows = sum(r["id"] in held for r in rows), [r for r in rows if r["id"] not in held]
        fields = await docs.fields(r["id"] for r in rows)
        papers = [Paper(r["id"], r["name"], r["read_hash"], fold(await docs.text(r["id"])), fields[r["id"]]) for r in rows]
        billed: dict[str, Decimal] = defaultdict(Decimal)
        unproven: dict[str, Decimal] = defaultdict(Decimal)
        left: dict[str, int] = defaultdict(int, kept_back_by_the_users_rules=kept)
        lines, unclear = [], []
        for bill in same_bills(papers):
            if (only and not only & {p.id for p in bill}) or (words and not any(all(w in p.all_words for w in words) for p in bill)):
                continue
            days, amounts = _best(bill, "day"), _best(bill, "amount")
            day = min(days[1], default="")
            if (since or until) and not day:
                left["without_a_day"] += 1
                continue
            if not _within(day, since, until):
                continue
            amount = _amount(next(iter(amounts[1]))) if len(amounts[1]) == 1 else None
            why = _not_the_users(bill, names)
            listed = bool(only) or not why
            if why in ("", "recipient_unknown") and _best(bill, "type")[0] == "guess":
                why = "perhaps_no_bill"  # only a word in its text speaks for it: a time sheet, a screenshot, a table
            if not why:
                left["second_copies"] += len(bill) - 1
                why = ("credit_notes" if any(c in p.text[:HEAD] for p in bill for c in _CREDIT) else "copies_disagree" if len(amounts[1]) > 1
                       else "amount_unknown" if amount is None else "only_read_by_a_model" if "model" in (amounts[0], _best(bill, "type")[0]) else "")
            one = min((p for p in bill if p.value("amount") in amounts[1]), key=lambda p: p.id, default=bill[0])
            line = {k: v for k, v in {"id": one.id, "name": one.name, "day": day, "from": min(_best(bill, "sender")[1], default=""), "product": min(_best(bill, "product")[1], default=""),
                                      "amount": " or ".join(sorted(amounts[1])), "not_counted": why.replace("_", " ")}.items() if v}
            if why == "only_read_by_a_model":
                unproven[amount[1]] += amount[0]
            elif why:
                left[why] += 1
            else:
                billed[amount[1]] += amount[0]
            if listed:
                lines.append(line)
            elif why == "recipient_unknown" and amount:
                unclear.append(line)
        for some in (lines, unclear):
            some.sort(key=lambda x: (x.get("day", ""), x["id"]), reverse=True)
        return {"billed": {c: f"{s:.2f}" for c, s in sorted(billed.items())}, "bills_counted": sum("not_counted" not in x for x in lines), "left_out": {k: n for k, n in left.items() if n},
                **({"only_read_by_a_model": {c: f"{s:.2f}" for c, s in sorted(unproven.items())}} if unproven else {}),
                "bills": lines[:LINES], **({"more": len(lines) - LINES} if len(lines) > LINES else {}), **({"perhaps_the_users": unclear[:UNCLEAR]} if unclear else {}),
                "covers": "what was billed, not what was paid: whether a bill was paid isn't known, and payments without a bill in the user's document folders are missing"}

    # ------------------------------------------------------------------ time
    async def time_spent(self, since: str, until: str = "", project: str = "") -> dict:
        """Time at the computer per project, from when the user typed to a coding assistant and committed. An estimate: no time sheet is kept."""
        log = self.app.worklog
        projects, start = log.projects(), datetime.combine(date.fromisoformat(since), datetime.min.time()).astimezone()
        folders = {"claude_code": log.cfg.claude_code_dir, "codex": log.cfg.codex_dir}

        def read() -> tuple[list[tuple[datetime, str]], int]:
            moments, unread = [], 0
            for source, folder in folders.items():
                base = Path(folder).expanduser() if folder else None
                for path in talks.transcripts(source, base).values() if base and base.is_dir() else ():
                    try:
                        if path.stat().st_mtime >= start.timestamp():
                            moments += [(datetime.fromisoformat(at), projects.of(cwd) if cwd else "") for who, at, cwd, _ in talks.turns(source, path) if who == "user"]
                    except (OSError, Unavailable):
                        unread += 1
            made, _, failed = readers.commits(projects, start, 100_000)
            return moments + [(datetime.fromisoformat(c["at"]), c["project"]) for c in made], unread + failed

        moments, unread = await asyncio.to_thread(read)
        found = spans((at, name) for at, name in moments if at >= start)
        wanted = projects.named(project).lower() if project else ""
        out, kept = [], timedelta()
        for name, days in found.items():
            spent = {d: t for d, t in days.items() if _within(d, since, until)}
            if not spent or (wanted and name.lower() != wanted):
                continue
            if not name or not projects.is_shared(name):
                kept += sum(spent.values(), timedelta())
                continue
            out.append({"project": name, "hours": round(sum(spent.values(), timedelta()).total_seconds() / 3600, 1), "days": len(spent), "last": max(spent)})
        out.sort(key=lambda p: -p["hours"])
        return {"projects": out, "hours_in_projects_kept_back": round(kept.total_seconds() / 3600, 1), **({"unreadable": unread} if unread else {}),
                "covers": "an estimate from the user's messages to Claude Code and Codex and their commits, pauses over 30 minutes left out; "
                          "meetings, mail, phone calls and work in other programs are not in it"}

    # ------------------------------------------------------------------ open work
    async def open_work(self, source: str = "") -> dict:
        """What is open, counted per project or client. ``source``: only what came from there, such as "meeting"."""
        by: dict[str, dict[str, Any]] = {}
        every = [d for d in await self.app.signals.shared(limit=100_000, asked=True) if d["kind"] != "conflict" and (not source or d["source"] == source)]
        for d in every:
            one = by.setdefault(d.get("project") or d.get("person") or "without a project", {"user_acts": 0, "waits_for_others": 0, "oldest": d["since"], "items": []})
            one["user_acts" if d["who_acts"] == "the user" else "waits_for_others"] += 1
            one["oldest"] = min(one["oldest"], d["since"])
            one["items"].append({k: d[k] for k in ("key", "kind", "source", "since", "due_at", "person") if d.get(k)} | {"text": d["text"][:CHARS]})
        rows = sorted(({"about": k} | v for k, v in by.items()), key=lambda o: (-o["user_acts"], -o["waits_for_others"]))
        room = LINES
        for o in rows:
            o["items"], room = o["items"][:room], max(0, room - len(o["items"]))
        return {"open": len(every), "groups": rows, "covers": "what was noticed in the connected sources; something settled by phone or in person may still stand here"}

    async def warranties(self, until: str) -> dict:
        found, held = await self.app.documents.listed(warranty_until=until, limit=LINES), await self.app.documents.held("to_claude")
        unknown = await self.app.store.fetchone(
            "SELECT COUNT(*) AS n FROM documents d JOIN document_fields t ON t.doc = d.id AND t.name = 'type' AND t.ended_at IS NULL AND t.value IN ('invoice', 'order', 'warranty')"
            " WHERE d.state = 'read' AND NOT EXISTS (SELECT 1 FROM document_fields w WHERE w.doc = d.id AND w.name = 'warranty_until' AND w.ended_at IS NULL AND w.value != '')")
        return {"of": found["of"], "documents": [{k: d[k] for k in ("id", "name", "product", "sender", "day", "warranty_until") if d.get(k)} for d in found["documents"] if d["id"] not in held],
                "bills_and_orders_that_name_no_warranty": unknown["n"], "covers": "only papers that state a warranty; the legal one of two years is not in it"}

    # ------------------------------------------------------------------ the past
    async def as_it_stood(self, day: str, about: str = "") -> dict:
        """What was open and what held on a day, and whether it was known then or was learned later."""
        words = fold(about).split()

        def fits(*texts: Any) -> bool:
            said = fold(" ".join(str(t or "") for t in texts))
            return all(w in said for w in words)

        duties, kept = [], {f"document:{d}" for d in await self.app.documents.held("to_claude")}
        for r in await self.app.store.fetchall(
                "SELECT * FROM signals WHERE kind NOT IN ('conflict', 'seen_before') AND (private = 0 AND source != 'browser' OR source IN ('mail', 'phone', 'meeting', 'document'))"):
            began, over = _local(r["since"] or r["first_seen"]).isoformat(), _local(r["closed_at"]).isoformat() if r["closed_at"] else ""
            if began <= day and (not over or over > day) and r["key"] not in kept and fits(r["text"], r["project"], r["person"]):
                learned = _local(r["first_seen"]).isoformat()
                duties.append({k: v for k, v in {
                    "text": r["text"][:CHARS], "project": r["project"], "person": r["person"], "source": r["source"], "since": began, "who_acts": "the user" if r["owner"] == "me" else "somebody else",
                    "over_on": over, "how": r["closed_as"] if over else "", "learned_only_on": learned if learned > day else ""}.items() if v})
        held, projects = [], self.app.worklog.projects()
        facts = {f["id"]: f for f in await self.app.memory.every_state()} if self.app.memory else {}
        for f in facts.values():
            if f["scope"] not in (*memory_scopes.BUILT_IN,) and not projects.is_shared(f["scope"]):
                continue
            began, next_one = valid_from(f), facts.get(f["superseded_by"] or 0)
            first = ((next_one or {}).get("ref") or {}).get("day") or ""  # what replaced it may have been worded anew since
            over = (first if first > began else valid_from(next_one)) if next_one else _local(f["updated_at"]).isoformat() if f["state"] == "superseded" else (f["expires_at"] or "")[:10]
            content, changed = f["content"], (f.get("ref") or {}).get("changed_on", "")
            if changed > day and f["previous_content"]:  # it was worded anew since: what it said before held on that day
                content, over, began = f["previous_content"], changed, min(began, (f.get("ref") or {}).get("day") or _local(f["created_at"]).isoformat())
            if began <= day and (not over or over > day) and fits(content, f["scope"]):
                learned = _local(f["created_at"]).isoformat()
                held.append({k: v for k, v in {"text": content[:CHARS], "for": f["scope"], "since": began, "over_on": over, "source": f["source"].split(":")[0],
                                               "now": (next_one["content"] if next_one else f["content"] if content != f["content"] else "")[:CHARS],
                                               "disputed": f["state"] == "disputed", "learned_only_on": learned if learned > day else ""}.items() if v})
        first = await self.app.store.fetchone("SELECT MIN(first_seen) AS at FROM signals")
        return {"day": day, "open_then": sorted(duties, key=lambda d: d["since"], reverse=True)[:LINES], "open_then_in_all": len(duties),
                "held_then": sorted(held, key=lambda f: f["since"], reverse=True)[:LINES], "held_then_in_all": len(held),
                "covers": f"duties noticed since {(first['at'] or '')[:10] or 'never'}; older days only through what is still open. For the texts of that day search with since and until"}
