"""The tools over :mod:`sentient.signals`: what is open, and the user's word that something is over."""

from __future__ import annotations

from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool


def _service(ctx: ToolContext):
    svc = getattr((ctx.extra or {}).get("app"), "signals", None)
    return svc if svc is not None and svc.cfg.enabled else None


# Its texts can quote notes and sessions, so the result counts as outside content (ADR 0018).
@tool("open_duties", risk=Risk.read, untrusted_output=True)
async def open_duties(ctx: ToolContext) -> dict:
    """What is still open for the user: promises, tasks, things others owe them, contradicting notes, with their day and
    how far each has come. Use it for "what did I promise?", "what am I waiting for?" or "what is left to do?".
    `kept_back` counts what the user keeps from you, such as mail: say so, never guess what it is."""
    svc = _service(ctx)
    if svc is None:
        return {"error": "Noticing open duties is turned off in the settings."}
    shown = await svc.shared(limit=30)
    kept = sum(d["private"] for d in await svc.duties())
    return {"open": [{k: v for k, v in d.items() if k not in ("mark", "value")} for d in shown], "kept_back": kept}


@tool("close_duty", risk=Risk.write, internal=True)
async def close_duty(ctx: ToolContext, key: str, dropped: bool = False) -> dict:
    """Mark something from open_duties as over, only when the user says it is done, or not needed any more
    (`dropped`). That a notice was unwanted is no reason: the duty itself may still be open."""
    svc = _service(ctx)
    if svc is None:
        return {"error": "Noticing open duties is turned off in the settings."}
    return {"ok": await svc.close_duty(key, "dropped" if dropped else "done", only_shared=True)}


class DutiesPlugin(ToolPlugin):
    id = "duties"
    display_name = "Open duties"
    description = "What you promised, what is still to be done and what others owe you."
    category = "core"
    icon = "IconChecklist"
    selection_hint = "promises, open tasks, what the user waits for, what was forgotten, marking something as done"
    tools = [open_duties, close_duty]
