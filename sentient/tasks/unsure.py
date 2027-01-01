"""Calls a run had started when it was cut off: a crash, a restart, Cancel, or a time limit in the middle of a call.

The transcript drops a call without its result, so the model would simply make it again, and a mail could go out twice. The run's
log has every call before it starts. What stands there without a result may or may not have happened: the model is told to look
first, and one that reaches the outside is held until the user says yes (``AgentLoop._plan_call``)."""

from __future__ import annotations

import json
from typing import Any

from sentient.tools.base import UNSURE_KEY, Risk, effective_risk

CUT = "cut_off"  # marks in the log where a run carries on
MOST, CHARS = 8, 300
NOTE = (
    "These calls had been started when the run was cut off, and nobody knows whether they went through:\n{calls}\n"
    "Look with a reading tool first. Make one again only when you have seen that it did not happen, and say in your answer what you found."
)


def started_without_result(log: list[dict]) -> list[dict]:
    """Calls that were under way at a cut, oldest first. A later call of the same tool that worked settles them: the user said
    yes to it, or it was the same step made again."""
    under_way: dict[str, dict] = {}
    unsure: list[dict] = []
    after: dict[str, str] = {}
    for entry in log:
        m = entry.get("message") or {}
        kind, ident = m.get("type"), str(m.get("call_id") or m.get("tool_name") or "")
        if m.get(CUT):
            unsure += under_way.values()
            under_way, after = {}, {}
        elif kind == "tool_call":
            under_way[ident] = {"name": m.get("tool_name") or "", "arguments": m.get("parameters") or {}}
            after[ident] = m.get("tool_name") or ""
        elif kind == "tool_result":
            under_way.pop(ident, None)
            if not m.get("is_error"):
                unsure = [c for c in unsure if c["name"] != after.get(ident)]
    return unsure


async def carry_on(svc: Any, task_id: str, run: dict, ctx: Any) -> str:
    """Note the cut in the run's log, hold what must not happen twice, and return what the model has to know ("" for nothing)."""
    log, earlier, seen = [], run.get("retry_of"), {run["id"]}
    while earlier and earlier not in seen:  # a retry carries on another run
        seen.add(earlier)
        before = await svc.repo.get_run(earlier)
        log = [*await svc.repo.events(earlier), {"message": {CUT: True}}, *log]
        earlier = (before or {}).get("retry_of")
    log += [*await svc.repo.events(run["id"]), {"message": {CUT: True}}]
    acted = []
    for call in started_without_result(log):
        tool = svc.app.registry.get(call["name"])
        if tool is not None and not tool.internal and await effective_risk(tool, call["arguments"], ctx) > Risk.read:
            acted.append(call)
    if not acted:
        return ""
    names = ", ".join(dict.fromkeys(c["name"] for c in acted))
    await svc.progress(task_id, run["id"], {
        "type": "info", CUT: True,
        "content": f"Carrying on. It isn't known whether this went through, so it is checked first: {names}"})
    ctx.extra[UNSURE_KEY] = frozenset(c["name"] for c in acted)
    return NOTE.format(calls="\n".join(f"- {c['name']} {json.dumps(c['arguments'], ensure_ascii=False, default=str)[:CHARS]}" for c in acted[-MOST:]))
