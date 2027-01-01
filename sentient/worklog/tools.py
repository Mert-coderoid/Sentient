"""The tool over :mod:`sentient.worklog`. Read only."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool
from sentient.worklog.readers import Unavailable

LEAST_CHARS = 5000  # with less, two weeks of work say nothing; a crowded request shortens it further by itself


# Sessions and titles can quote pages and mails, so the result counts as outside content (ADR 0018).
@tool("work_recent", risk=Risk.read, untrusted_output=True)
async def work_recent(ctx: ToolContext, days: int = 1, project: str = "") -> dict:
    """What the user worked on lately: Git commits, Claude Code sessions, open coding agents and what Sentient gave them to do (`given_to_agents`: an ended one is not a checked one), journal entries, Joplin notes
    and their own Odoo tasks. `days`: how far back (1 to 14). `project`: only this project folder; a longer range of all
    projects shows less of each, so name one for details. Ask once for the longest range you need: a shorter one is part of
    it. `held_back` counts work the user keeps from you and `unavailable` names a source that couldn't be read: say so."""
    svc = getattr((ctx.extra or {}).get("app"), "worklog", None)
    if svc is None or not svc.cfg.enabled:
        return {"error": "Looking at your recent work is turned off in the settings."}
    since = datetime.now(UTC) - timedelta(days=min(max(int(days), 1), 14))
    return await svc.recent(since, project,
                            max_chars=max(LEAST_CHARS, ctx.result_limit) if ctx.result_limit else 0)


@tool("sessions_search", risk=Risk.read, untrusted_output=True)
async def sessions_search(ctx: ToolContext, words: str, days: int = 0, project: str = "") -> dict:
    """Search the user's old Claude Code and Codex sessions: what they typed (`who`: user) and what the coding assistant
    answered (`who`: assistant, no decision of the user). For "what did we decide about ...?" when memory and notes don't say.
    `words`: a few words that stand in the text, in the user's language. `days`: how far back (0: everything). `held_back`
    counts hits in projects the user keeps from you."""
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
