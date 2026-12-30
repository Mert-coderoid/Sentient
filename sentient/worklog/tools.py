"""The tool over :mod:`sentient.worklog`. Read only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool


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


class WorkLogPlugin(ToolPlugin):
    id = "worklog"
    display_name = "Your recent work"
    description = "Your Git commits, Claude Code sessions, coding agents in Herdr, dated journal entries, Joplin notes and Odoo tasks."
    category = "core"
    icon = "IconGitCommit"
    selection_hint = "what the user worked on, commits, coding sessions, agents waiting for an answer, where they left off"
    tools = [work_recent]
