"""The tools over :mod:`sentient.signals`: what is open, and the user's word that something is over."""

from __future__ import annotations

from datetime import UTC, datetime

from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool


def _service(ctx: ToolContext):
    svc = getattr((ctx.extra or {}).get("app"), "signals", None)
    return svc if svc is not None and svc.cfg.enabled else None


# Its texts can quote notes and sessions, so the result counts as outside content (ADR 0018).
@tool("open_duties", risk=Risk.read, untrusted_output=True)
async def open_duties(ctx: ToolContext, days: int = 7) -> dict:
    """What is still open for the user: promises, tasks, things others owe them, contradicting notes, with their day and
    how far each has come, and their calendar of the next `days` (1 to 14). Use it for "what did I promise?", "what am I
    waiting for?", "what is left to do?" or "what do I have tomorrow?". No `calendar` in the result: it isn't connected.
    `unsure`: it may be settled or nobody's duty, so list those apart and say so. `of` is how many there are in all. Whether one was settled since may stand in its source: look before you insist."""
    svc = _service(ctx)
    if svc is None:
        return {"error": "Noticing open duties is turned off in the settings."}
    shown = await svc.shared(limit=1000, asked=ctx.origin == "user")
    out = {"open": [{k: v for k, v in d.items() if k not in ("mark", "value")} for d in shown[:30]], "of": len(shown)}
    if svc.cfg.calendar and svc.cfg.calendar_titles:
        out["calendar"] = await svc.upcoming(datetime.now(UTC), hours=24 * max(1, min(int(days), 14)), limit=30)
    return out


@tool("close_duty", risk=Risk.write, internal=True)
async def close_duty(ctx: ToolContext, key: str, dropped: bool = False) -> dict:
    """Mark something from open_duties as over, only when the user says it is done, or not needed any more
    (`dropped`), or a `key` of work_recent's `given_to_agents` once they have checked the result. That a notice was unwanted is no reason: the duty itself may still be open."""
    if key.startswith("given:"):
        terminal = getattr((ctx.extra or {}).get("app"), "terminal", None) if ctx.origin == "user" else None
        return {"ok": terminal is not None and await terminal.handed.looked_at(key)}
    svc = _service(ctx)
    if svc is None:
        return {"error": "Noticing open duties is turned off in the settings."}
    return {"ok": await svc.close_duty(key, "dropped" if dropped else "done", only_shared=ctx.origin != "user", asked=True)}


@tool("my_sources", risk=Risk.read)
async def my_sources(ctx: ToolContext) -> dict:
    """Which of the user's sources you can read, and what of them is still unread, left out or unreachable. Use it for "what do
    you know about me from?", and before you say that something doesn't exist or never happened: with a source in
    `in_part`, `unreadable_at_times_today` or `turned_off`, say what you couldn't check. Gmail and ChatGPT aren't connected."""
    svc = _service(ctx)
    return await svc.sight(datetime.now(UTC)) if svc else {"error": "Noticing open duties is turned off in the settings."}


class DutiesPlugin(ToolPlugin):
    id = "duties"
    display_name = "Open duties"
    description = "What you promised, what is still to be done and what others owe you."
    category = "core"
    icon = "IconChecklist"
    selection_hint = "calendar, meetings, appointments, promises, open tasks, what the user waits for, what was forgotten, which sources can be read, marking something as done"
    tools = [open_duties, close_duty, my_sources]
