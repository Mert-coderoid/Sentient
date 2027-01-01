"""How well the one search finds what is known to be there: place of the right item, by source and by language.

A case is ``{source, where, text, questions: {language: question}}``: an item that exists and questions somebody would ask
to find it again. The cases of the made-up world are in ``world``; a file with cases from the user's own data stays on their
computer and is given by path. Scoring is code only, never a model."""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

SHOWN = 14  # as many as the chat gets to see
PLACES = {"file": "file", "meeting": "meeting", "document": "document", "note": "note", "task": "task", "commit": "commit", "session": "session"}


def _flat(text: str) -> str:
    return " ".join(str(text).split()).strip("… ")


def is_it(case: dict, item: dict) -> bool:
    """Whether a result is the item the question was written for. One without a place of its own is known by its words."""
    if item["source"] != case["source"]:
        return False
    if "heading" in case:
        return case["heading"] in item["title"]
    if key := PLACES.get(case["source"]):
        place = item["open"].get(key)
        if key == "commit":
            return bool(place) and place[0] == case["where"][0] and str(place[1])[:7] == str(case["where"][1])[:7]
        return place == case["where"] or place in case.get("same", [])
    return bool(said := _flat(item["text"])) and said[:200] in _flat(case["text"])


async def run(app: Any, cases: list[dict], sources: Iterable[str], languages: Iterable[str], at_once: int = 4, **search: Any) -> list[dict]:
    """One row for each question: the place of the right item among the results (0: not there), seconds and characters shown."""
    gate = asyncio.Semaphore(at_once)

    async def one(case: dict, language: str) -> dict:
        async with gate:
            began = time.perf_counter()
            found = (await app.find.search(case["questions"][language], sources=sources, **({"also": case["also"][language]} if "also" in case else {}), **search))["results"]
            took = time.perf_counter() - began
        place = next((n for n, item in enumerate(found, 1) if is_it(case, item)), 0)
        return {"source": case["source"], "language": language, "place": place, "s": took, "chars": sum(len(i["text"][:320]) for i in found[:SHOWN])}

    return list(await asyncio.gather(*(one(c, lang) for c in cases for lang in languages if c["questions"].get(lang))))


def numbers(rows: list[dict]) -> dict:
    places = [r["place"] for r in rows]
    n = max(len(places), 1)
    return {"questions": len(places), "first": round(sum(p == 1 for p in places) / n, 2), "in_5": round(sum(0 < p <= 5 for p in places) / n, 2),
            "shown": round(sum(0 < p <= SHOWN for p in places) / n, 2), "mrr": round(sum(1 / p for p in places if p) / n, 3),
            "s": round(statistics.median(r["s"] for r in rows), 2) if rows else 0.0, "chars": round(statistics.mean(r["chars"] for r in rows)) if rows else 0}


def table(rows: list[dict]) -> dict[str, dict]:
    """The numbers of all questions, of each source and of each language."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        for name in ("all", r["source"], f"in {r['language']}"):
            groups[name].append(r)
    return {name: numbers(group) for name, group in groups.items()}
