"""The tool over :mod:`sentient.worklog`. Read only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool
from sentient.worklog.readers import Unavailable


# Sessions and titles can quote pages and mails, so the result counts as outside content (ADR 0018).
@tool("work_recent", risk=Risk.read, untrusted_output=True)
async def work_recent(ctx: ToolContext, days: int = 1, project: str = "") -> dict:
    """What the user worked on lately on this computer: their Git commits, Claude Code sessions, coding agents open in
    Herdr, dated journal entries, changed Joplin notes and their own Odoo tasks. Use it for "what did I do today?", "where did I leave off?" or "is an agent
    waiting for me?". `days` is how far back to look (1 to 14). `project` limits it to one project folder by name.
    `held_back` counts work the user keeps from you: say so, never guess what it is. A source in `unavailable`
    couldn't be read: say that too, it doesn't mean nothing happened."""
    svc = getattr((ctx.extra or {}).get("app"), "worklog", None)
    if svc is None or not svc.cfg.enabled:
        return {"error": "Looking at your recent work is turned off in the settings."}
    return await svc.recent(datetime.now(UTC) - timedelta(days=min(max(int(days), 1), 14)), project)


@tool("sessions_search", risk=Risk.read, untrusted_output=True)
async def sessions_search(ctx: ToolContext, words: str, days: int = 0, project: str = "") -> dict:
    """Look something up in the user's old Claude Code and Codex sessions: what they typed (`who`: user) and what the
    coding assistant answered (`who`: assistant). Use it for "what did we decide about ...?" or "how did we solve ...?" when
    memory and notes don't say. `words` are a few words that stand in the text, in the user's language. `days` limits how
    far back (0: everything kept). An answer of the assistant is no decision of the user. `held_back` counts hits in
    projects the user keeps from you."""
    svc = getattr((ctx.extra or {}).get("app"), "worklog", None)
    if svc is None or not svc.cfg.enabled:
        return {"error": "Looking at your sessions is turned off in the settings."}
    try:
        return await svc.sessions(words, days=min(max(int(days), 0), 3650), project=project, limit=6)
    except Unavailable as exc:
        return {"error": str(exc)}


class WorkLogPlugin(ToolPlugin):
    id = "worklog"
    display_name = "Your recent work"
    description = "Your Git commits, Claude Code sessions, coding agents in Herdr, dated journal entries, Joplin notes and Odoo tasks."
    category = "core"
    icon = "IconGitCommit"
    selection_hint = "what the user worked on, commits, coding sessions, agents waiting for an answer, where they left off"
    tools = [work_recent, sessions_search]
