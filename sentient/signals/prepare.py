"""What to know before a meeting: the open matters of that client, on both sides, what was decided and what happened
last. Everything comes from what this computer already keeps; nothing is read anew and no paid model is asked."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sentient.signals import vet
from sentient.signals.readers import Everything
from sentient.worklog.readers import Projects

DECIDED_DAYS, LATELY_DAYS = 90, 14


@dataclass
class Prepared:
    project: str = ""
    mine: list[dict] = field(default_factory=list)       # what the others expect of the user, most pressing first
    theirs: list[dict] = field(default_factory=list)     # what the user waits for
    decided: list[dict] = field(default_factory=list)
    lately: list[dict] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.mine or self.theirs or self.decided)


def project_of(app: Any, projects: Projects, about: str, people: Iterable[str], known: Iterable[str] = ()) -> str:
    """Which project a meeting is about: named in its title, else that of the people in it. "" when nothing says so, or
    two projects are as likely. ``known`` are projects that have no folder, like one in Odoo."""
    whole = projects.named(about)
    if whole in projects.folders or whole in known:
        return whole
    client = app.signals._client(projects)
    if found := client(about):
        return found
    words = [w for w in re.split(r"[\W_]+", about.lower()) if w]
    named = {}
    for folder in {*projects.folders, *known}:
        parts = [w for w in re.split(r"[\W_]+", folder.lower()) if w]
        if len("".join(parts)) >= 4 and any(words[i:i + len(parts)] == parts for i in range(len(words))):
            named[projects.named(folder)] = max(len(parts), named.get(projects.named(folder), 0))
    if named:
        most = max(named.values())
        best = [p for p, n in named.items() if n == most]
        return best[0] if len(best) == 1 else ""
    domains = {client(p.rpartition("@")[2]) for p in people} - {""}
    return domains.pop() if len(domains) == 1 else ""


async def prepare(app: Any, about: str, people: Iterable[str] = (), *, now: datetime | None = None) -> Prepared:
    """What is known about the project or the people of a meeting. Private matters too: this is for the user's own eyes."""
    now, store = now or datetime.now(UTC), app.store
    projects = Everything(app.config.worklog.roots, [], [], app.config.worklog.same_project)
    people = sorted({p.lower() for p in people})
    known = {r["project"] for r in await store.fetchall("SELECT DISTINCT project FROM signals WHERE project != '' AND closed_at IS NULL")}
    out = Prepared(project_of(app, projects, about, people, known))
    marks = ",".join("?" * len(people))
    if not out.project and people:
        rows = await store.fetchall(f"SELECT DISTINCT project FROM signals WHERE LOWER(address) IN ({marks}) AND project != ''", people)
        out.project = rows[0]["project"] if len(rows) == 1 else ""
    if not out.project and not people:
        return out
    whose = " OR ".join(filter(None, ["(? != '' AND project = ?)", f"LOWER(address) IN ({marks})" if people else ""]))
    duties = [dict(r) for r in await store.fetchall(
        f"SELECT * FROM signals WHERE closed_at IS NULL AND source != 'browser' AND kind NOT IN ('conflict', 'unfinished', 'agent_waiting') AND ({whose})"
        " ORDER BY COALESCE(since, first_seen) DESC", (out.project, out.project, *people))]
    duties = [d for d in duties if not vet.doubt(d)]  # only what surely is open is worth saying
    duties.sort(key=lambda d: app.signals._worth(d, app.signals._now_local(now).date()), reverse=True)
    out.mine = [d for d in duties if d["owner"] == "me"]
    out.theirs = [d for d in duties if d["owner"] != "me"]
    if out.project and app.memory is not None:
        begin = f"{out.project}: "
        for f in await app.memory.list_facts():
            day = (f.get("ref") or {}).get("day") or str(f.get("created_at") or "")[:10]
            if f["content"].startswith(begin) and day >= (now - timedelta(days=DECIDED_DAYS)).date().isoformat():
                out.decided.append({"text": f["content"].removeprefix(begin), "day": day})
    if out.project and (texts := getattr(app, "meeting_texts", None)) is not None:
        first = (now - timedelta(days=DECIDED_DAYS)).date().isoformat()
        out.decided += [{"text": p["text"], "day": p["day"]} for p in await texts.agreed(project=out.project, since=first) if p["kind"] in ("decision", "change")]
    if out.decided:
        out.decided.sort(key=lambda d: d["day"], reverse=True)
    if out.project:
        out.lately = [dict(r) for r in await store.fetchall(
            "SELECT source, at, text, private FROM signal_events WHERE project = ? AND source NOT IN ('mail', 'phone') AND at >= ? AND at <= ? ORDER BY at DESC LIMIT 5",
            (out.project, (now - timedelta(days=LATELY_DAYS)).isoformat(), now.isoformat()))]
    return out


def subject(duty: dict) -> str:
    """What a duty is about, in the words it is kept in."""
    return (json.loads(duty["fields"] or "{}").get("subject") or duty["text"]).split("\n")[0]
