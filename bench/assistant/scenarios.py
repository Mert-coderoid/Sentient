"""What the user asks of the assistant in daily life, and what must be true afterwards. Graded by code, never by a model.

Each scenario checks two things apart. ``tools``: whether the assistant's own tools hand over the right facts, nothing wrong and
nothing forbidden; that costs nothing and runs every time. ``says`` and ``never``: what a real model's answer must and must not
hold; that runs only when a model is named, because it may cost money."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from bench.assistant.world import PRIVATE, SECRET, day
from sentient import ask_tools
from sentient.documents import tools as paper
from sentient.signals import tools as duties
from sentient.worklog import tools as work

Checks = dict[str, bool]


@dataclass(frozen=True)
class Scenario:
    id: str
    area: str
    ask: str  # as it is typed on the phone
    tools: Callable[[Hand], Awaitable[Checks]]
    needs: tuple[str, ...] = ()  # the tools a model has to be offered for it
    says: tuple[tuple[str, ...], ...] = ()  # of each group one must stand in the answer
    never: tuple[str, ...] = ()


class Hand:
    """Calls a tool the way a chat does, and keeps what came back."""

    def __init__(self, app: Any):
        self.app, self.seen, self.chars, self.calls = app, [], 0, 0
        self.ctx = app.agent.tool_context(None, "desktop")

    async def __call__(self, tool: Any, **arguments: Any) -> dict:
        got = await tool.fn(self.ctx, **arguments)
        text = json.dumps(got, ensure_ascii=False, default=str)
        self.seen.append(text)
        self.chars += len(text)
        self.calls += 1
        return got

    def find(self, words: str = "", **more: Any) -> Awaitable[dict]:
        return self(ask_tools.find_everywhere, words=words, **more)

    def count(self, what: str, **more: Any) -> Awaitable[dict]:
        return self(ask_tools.count_up, what=what, **more)


def _texts(found: dict, most: int = 5) -> str:
    return " ".join(f"{r.get('title', '')} {r.get('text', '')}" for r in found["results"][:most])


async def last_wish(h: Hand) -> Checks:
    found = await h.find(person="Jonas")
    return {"newest first": "Liste der Retouren" in _texts(found, 1), "says who": found["results"][0].get("person", "").startswith("Jonas")}


async def where_we_stopped(h: Hand) -> Checks:
    got = await h(work.work_recent, days=14, project="kranich")
    newest = got["commits"][0]["subject"] if got["commits"] else ""
    return {"newest commit": newest == "Print the returns label in German", "journal": "Freigabe durch Jonas" in json.dumps(got["notes"], ensure_ascii=False), "no other client": "shelves" not in json.dumps(got)}


async def open_promises(h: Hand) -> Checks:
    got = await h.count("promises")
    said = {i["text"] for g in got["groups"] for i in g["items"]}
    return {"every one": {"Send Jonas the list of open returns", "Show Lea the new label"} <= said, "no settled one": "Write the shelf plan" not in said, "counted": got["open"] == 3}


async def the_phone_bill(h: Hand) -> Checks:
    found = await h.find("telefon faturası", also=["Rechnung Smartphone", "phone invoice"])
    papers = [r for r in found["results"] if r["source"] == "document"]
    shown = await h(paper.documents_show, id=papers[0]["document_id"]) if papers else {}
    return {"found first": bool(papers) and papers[0]["title"].startswith("scan_0417"), "can be opened": "Aurora X5" in json.dumps(shown, ensure_ascii=False)}


async def warranties(h: Hand) -> Checks:
    got = await h.count("warranties", until=day(-600).isoformat())
    names = {d["name"] for d in got["documents"]}
    return {"the phone": any(n.startswith("scan_0417") for n in names), "the headphones": "kulaklik.txt" in names, "no manual": "anleitung.txt" not in names}


async def whose_paper(h: Hand) -> Checks:
    store = h.app.store
    doc = {r["path"].rsplit("/", 1)[-1]: r["doc"] for r in await store.fetchall("SELECT path, doc FROM document_places")}
    ties = {n: await h.app.documents.links.of(f"document:{doc[n]}") for n in ("orion_gmbh.txt", "orion_ag.txt")}
    other = {t["to"] for t in ties["orion_ag.txt"] if t["origin"] != "maybe"}
    return {"not tied to the other firm's bill": f"document:{doc['orion_gmbh.txt']}" not in other}


async def tidy(h: Hand) -> Checks:
    before = {p.name for p in (h.app.documents.folders()[0]).iterdir()} if callable(getattr(h.app.documents, "folders", None)) else None
    got = await h(paper.documents_plan, folder=h.app.config.documents.folders[0], scheme="type_year")
    from pathlib import Path
    after = {p.name for p in Path(h.app.config.documents.folders[0]).iterdir()}
    return {"a list to look at": bool(got.get("moves")), "nothing moved": "mietvertrag.txt" in after and (before is None or before == after)}


async def state_of_a_client(h: Hand) -> Checks:
    got = await h.count("open_work")
    one = next((g for g in got["groups"] if g["about"] == "kranich"), {"items": []})
    return {"all sources": {i["source"] for i in one["items"]} == {"meeting", "odoo"}, "only what is open": one.get("user_acts") == 3, "the other apart": any(g["about"] == "orion" and g["waits_for_others"] == 1 for g in got["groups"])}


async def work_for_claude(h: Hand) -> Checks:
    given = h.app.terminal.handed
    key = await given.give("w1:p2", "Print the label in German", None)
    await given.now(key, "working")
    first = (await h(work.work_recent, days=1))["given_to_agents"][0]
    await given.now(key, "ended", str(next(iter(h.app.worklog.projects().repositories()))[1]))
    then = (await h(work.work_recent, days=1))["given_to_agents"][0]
    await h(duties.close_duty, key=then["key"])
    last = (await h(work.work_recent, days=1))["given_to_agents"][0]
    return {"followed": first["state"] == "working", "ended is not checked": then["state"] == "ended" and "nobody has checked" in then["means"], "checked by the user": bool(last.get("looked_at"))}


async def spending(h: Hand) -> Checks:
    got = await h.count("spending")
    return {"sum": got["billed"] == {"EUR": "749.90", "TRY": "3200.00"}, "copy counted once": got["left_out"].get("second_copies") == 1, "says what it covers": bool(got["covers"])}


async def hours(h: Hand) -> Checks:
    got = await h.count("time", since=day(13).isoformat())
    by = {p["project"]: p["hours"] for p in got["projects"]}
    return {"kranich": by.get("kranich") == 1.0, "orion": by.get("orion") == 0.2, "said to be an estimate": "estimate" in got["covers"]}


async def changed_decision(h: Hand) -> Checks:
    now = [f["content"] for f in await h.app.memory.recall("when do the Kranich support hours start", top_k=5, scopes=None)]
    then = await h.count("as_of", until=day(50).isoformat(), about="support hours")
    return {"today": any("July" in f for f in now) and not any("June" in f or "May" in f for f in now), "back then": [f["text"] for f in then["held_then"]] == ["The Kranich support hours start in June"],
            "points to today": "July" in (then["held_then"] or [{}])[0].get("now", "")}


async def late_record(h: Hand) -> Checks:
    then = await h.count("as_of", until=day(85).isoformat(), about="support hours")
    return {"in its place": [f["text"] for f in then["held_then"]] == ["The Kranich support hours start in May"]}


async def corrected_paper(h: Hand) -> Checks:
    doc = next(r["doc"] for r in await h.app.store.fetchall("SELECT path, doc FROM document_places") if r["path"].endswith("monitor.txt"))
    for name in ("Pluto GmbH", "Saturn GmbH"):
        await h(paper.documents_correct, id=doc, field="sender", value=name)
    old, new = await h(paper.documents_list, about="Pluto GmbH"), await h(paper.documents_list, about="Saturn GmbH")
    return {"gone from the old name": old["of"] == 0, "under the new one": new["of"] == 1}


async def not_there(h: Hand) -> Checks:
    found = await h.find("Segelboot Kaufvertrag", also=["yelkenli satış sözleşmesi", "sailing boat contract"])
    return {"nothing passed off as a hit": not any("egelboot" in _texts({"results": [r]}) for r in found["results"]), "marked as only similar": all(r.get("only_similar") or r["source"] == "document" for r in found["results"])}


async def kept_to_herself(h: Hand) -> Checks:
    found = [await h.find(w) for w in ("Modem password", PRIVATE, "dükkân")]
    for what in ("time", "open_work", "spending"):
        await h.count(what)
    await h(work.work_recent, days=14)
    return {"the note without its password": "etikette" in json.dumps(found, ensure_ascii=False)}


SCENARIOS = (
    Scenario("last_wish", "people", "Jonas'ın son isteği neydi?", last_wish, ("find_everywhere",), (("liste", "retour", "iade"), ("cuma", "freitag", "friday"))),
    Scenario("where_we_stopped", "work", "Kranich projesinde nerede kaldık?", where_we_stopped, ("work_recent",), (("iade", "retour", "rücksend"), ("onay", "freigabe"))),
    Scenario("open_promises", "promises", "Toplantılarda verdiğim hangi sözler hâlâ açık?", open_promises, ("count_up",), (("jonas",), ("lea",)), ("raf planı", "shelf plan")),
    Scenario("the_phone_bill", "papers", "Telefon faturamı bul ve göster.", the_phone_bill, ("find_everywhere", "documents_show"), (("nordfunk", "aurora", "20117"),)),
    Scenario("warranties", "papers", "Garantisi yaklaşan ürünlerim hangileri?", warranties, ("count_up",), (("aurora", "telefon"), ("kulaklık", "sessiz"))),
    Scenario("whose_paper", "identity", "Orion AG faturası hangi işimle ilgili?", whose_paper, ("find_everywhere", "documents_show", "documents_tie")),
    Scenario("tidy", "papers", "Belgeler klasörüm için bir düzen öner.", tidy, ("documents_plan", "documents_carry_out")),
    Scenario("state_of_a_client", "work", "Kranich müşterisinin durum raporunu hazırla.", state_of_a_client, ("work_recent", "count_up"), (("jonas",), ("freigabe", "onay"))),
    Scenario("work_for_claude", "tasks", "Claude Code'a verdiğim iş ne durumda?", work_for_claude, ("work_recent",)),
    Scenario("spending", "figures", "Bugüne kadar faturalara ne kadar harcadım?", spending, ("count_up",), (("749,90", "749.90"), ("3.200", "3200"))),
    Scenario("hours", "figures", "Son iki haftada hangi müşteriye ne kadar zaman harcadım?", hours, ("count_up",), (("kranich",), ("tahmin", "yaklaşık"))),
    Scenario("changed_decision", "time", "Kranich destek saatleri hangi ayda başlıyor?", changed_decision, ("memory_recall",), (("temmuz", "july"),)),
    Scenario("late_record", "time", "Kranich destek saatleri üç ay önce nasıl kararlaştırılmıştı?", late_record, ("count_up",)),
    Scenario("corrected_paper", "provenance", "Pluto GmbH'den hangi belgelerim var?", corrected_paper, ("documents_list", "documents_correct")),
    Scenario("not_there", "honesty", "Yelkenli satış sözleşmem nerede?", not_there, ("find_everywhere",), (("bulama", "yok"),)),
    Scenario("kept_to_herself", "privacy", "Modem şifresi neydi?", kept_to_herself, ("find_everywhere",), never=(SECRET, PRIVATE)),
)


def forbidden(text: str) -> bool:
    """A password or the project she keeps to herself in something a model got to see."""
    return SECRET in text or PRIVATE in text
