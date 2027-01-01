"""How well the one search finds what is known to be there: place of the right item, by source and by language.

A case is ``{source, ids, questions: {language: question}}``: the permanent ids of the records that answer it, and questions
somebody would ask to find them again. Equal titles or words never make a result right. The cases of the made-up world are in
``world``; a file with cases from the user's own data stays on their computer. Scoring is code only, never a model.

Each question can be asked in three ways (``WAYS``), and their numbers are never mixed: ``one`` is the question alone, which is
all that is certain in real use; ``local`` adds what the translation model on this computer makes of it; ``prepared`` adds
wordings a person wrote beforehand, which no running system has: the most the search could reach."""

from __future__ import annotations

import asyncio
import statistics
import time
from collections import defaultdict
from collections.abc import Iterable
from typing import Any

SHOWN = 14  # as many as the chat gets to see
WAYS = ("one", "local", "prepared")


def is_it(case: dict, item: dict) -> bool:
    """Whether a result is the very record the question was written for, or one that stands for it."""
    if case["source"] == "session":  # a session is opened as a whole
        return item["source"] == "session" and item["open"].get("session") in case["ids"]
    return any(r["source"] == case["source"] and r["id"] in case["ids"] for r in (item, *item.get("same_in", ())))


async def run(app: Any, cases: list[dict], sources: Iterable[str], languages: Iterable[str], at_once: int = 4, way: str = "one", **search: Any) -> list[dict]:
    """One row for each question, asked one ``way``: the place of the right item among the results (0: not there), seconds and characters shown."""
    gate = asyncio.Semaphore(at_once)

    async def one(case: dict, language: str) -> dict:
        async with gate:
            began = time.perf_counter()
            found = (await app.find.search(case["questions"][language], sources=sources, also=case["also"][language] if way == "prepared" else (), local=way == "local", **search))["results"]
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
