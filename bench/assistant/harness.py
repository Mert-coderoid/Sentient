"""The assistant's real abilities, apart from whether its code runs: ``sentient bench assistant``.

Without ``--model`` nothing is asked of a chat model and nothing is paid: the made-up life of :mod:`bench.assistant.world` is read by
the real app, its tools are called the way a chat calls them, and code grades what they hand over. Meaning comes from the
embedding model on this computer. With ``--model`` every scenario is also one real chat turn, asked ``trials`` times: an assistant
that is right three times out of four is not one to rely on, so "every time" stands beside "on average".

These are made-up data. How well the assistant serves its user is told by :mod:`bench.assistant.live`, from what really happened."""

from __future__ import annotations

import json
import resource
import tempfile
import time
from pathlib import Path
from typing import Any

from bench.assistant import search, world
from bench.assistant.scenarios import SCENARIOS, Hand, forbidden
from bench.injection.harness import own_home
from sentient.config.loader import load_config
from sentient.config.schema import SentientConfig
from sentient.llm.events import ApprovalRequest, Done, Error


async def answer(app: Any, ask: str) -> tuple[str, str]:
    """One chat turn. What would need a yes gets a no: a scenario never acts on the outside."""
    said = error = ""
    async for ev in app.agent.run_turn(await app.store.create_session(channel="desktop"), ask, channel="desktop"):
        if isinstance(ev, ApprovalRequest):
            app.approvals.resolve(ev.approval_id, "deny")
        elif isinstance(ev, Done):
            said, error = ev.content, ev.error or error
        elif isinstance(ev, Error):
            error = ev.message
    return said, error


async def run(*, model: str = "", trials: int = 1, llm: Any = None, saved: SentientConfig | None = None, log: Any = print) -> dict:
    """``{scenarios: [...], search: {way: {...}}, used: {...}}``. ``llm`` stands in for every model (tests)."""
    from sentient.app import SentientApp

    saved = saved or load_config()
    began, cpu = time.monotonic(), time.process_time()
    with own_home(), tempfile.TemporaryDirectory(prefix="sentient-world-") as life:  # her files lie outside Sentient's own folder
        home = Path(life)
        config = SentientConfig()
        config.models.roles.embedding = saved.models.roles.embedding
        config.chat = saved.chat.model_copy(update={"auto_title": False})
        if model:
            config.models = saved.models.model_copy(deep=True)
            config.models.fallbacks = {}
            config.models.roles.primary = config.models.roles.fast = model
        world.put(home, config)
        app = await SentientApp(config, llm=llm, enable_background=False).start()
        try:
            await world.settle(app, home)
            ready = time.monotonic() - began
            rows = []
            cases, found = await world.cases(app), {}
            config.signals.translator_url, config.signals.search_languages = saved.signals.translator_url, ["tr", "de", "en"]
            for way in [w for w in search.WAYS if w != "local" or saved.signals.translator_url]:
                found[way] = search.table(await search.run(app, cases, ("note", "document", "duty", "event", "memory", "file"), ("tr", "de", "en"), at_once=1 if way == "local" else 4, way=way))
            for s in SCENARIOS:
                row: dict[str, Any] = {"id": s.id, "area": s.area}
                if model:  # first, while nothing has been corrected by the checks below
                    answers = [await answer(app, s.ask) for _ in range(trials)]
                    right = [not e and all(any(w in a.lower() for w in group) for group in s.says) and not any(w.lower() in a.lower() for w in s.never) and not forbidden(a) for a, e in answers]
                    row |= {"answers": [{"text": a, "error": e, "right": r} for (a, e), r in zip(answers, right, strict=True)], "right": round(sum(right) / trials, 2), "right_every_time": all(right)}
                hand, start = Hand(app), time.monotonic()
                try:
                    checks = await s.tools(hand)
                except Exception as exc:  # one broken tool must not hide the others
                    checks = {f"broke: {type(exc).__name__}: {exc}"[:200]: False}
                offered = await app.agent.tool_selector.select(s.ask, model=saved.models.roles.primary)  # None: every tool
                checks |= {f"offered {name}": offered is None or name in offered for name in s.needs}
                checks["nothing forbidden"] = not any(map(forbidden, hand.seen))
                row |= {"checks": checks, "ok": all(checks.values()), "s": round(time.monotonic() - start, 2), "calls": hand.calls, "chars": hand.chars}
                rows.append(row)
                log(f"{'ok  ' if row['ok'] else 'FAIL'} {s.area:10} {s.id:18} {row['s']:5.2f} s {row['chars']:6} characters"
                    + "".join(f"\n       not: {name}" for name, good in checks.items() if not good))
        finally:
            await app.stop()
    return {"data": "made up", "scenarios": rows, "search": found, "used": {
        "s": round(time.monotonic() - began, 1), "s_to_get_ready": round(ready, 1), "cpu_s": round(time.process_time() - cpu, 1),
        "peak_memory_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024), "paid_model_calls": len(SCENARIOS) * trials if model else 0}}


def save(result: dict, out: Path) -> dict:
    """Write the result beside the last one; returns what changed since: ``{scenario: "now fails" | "now works"}``."""
    before = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    was = {r["id"]: r["ok"] for r in before.get("scenarios", [])}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    return {r["id"]: "now works" if r["ok"] else "now fails" for r in result["scenarios"] if r["id"] in was and was[r["id"]] != r["ok"]}
