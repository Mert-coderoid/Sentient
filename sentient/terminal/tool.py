"""The ``terminal`` tool plugin: ``terminal_run`` (docs/API.md section 18)."""

from __future__ import annotations

from typing import Any

from sentient.terminal.guard import IS_WINDOWS
from sentient.terminal.service import TOOL_NAME
from sentient.tools.base import Risk, ToolContext, ToolPlugin, tool

SHELL_WORDS = "PowerShell" if IS_WINDOWS else "bash, zsh or sh"
DESCRIPTION = (
    f"Run a command in a terminal on the user's computer ({SHELL_WORDS}) and get its exit code and output: git, builds, "
    "tests, scripts, file chores in their project folders. `cwd`: the folder to run in (empty: the default folder); each "
    "call is a new shell, so `cd` doesn't carry over. Commands can't answer questions: use flags that don't ask. Unless a "
    "command is on their list, the user approves it on their phone, so always give `purpose` (what for) and `effect` (what "
    "changes on the computer, or that nothing does), one sentence each in the user's language."
)


def _service(ctx: ToolContext | Any) -> Any:
    return getattr((getattr(ctx, "extra", None) or {}).get("app"), "terminal", None)


def _risk(arguments: dict, ctx: ToolContext) -> Risk | None:
    svc = _service(ctx)
    return svc.risk_for(arguments or {}, ctx) if svc is not None else None


def _describe(arguments: dict, ctx: ToolContext) -> dict | None:
    svc = _service(ctx)
    return svc.describe(arguments or {}, ctx) if svc is not None else None


# Every command asks again: "Allow for this chat" never covers the terminal (ADR 0019). Output can carry content
# someone else wrote (a downloaded file, a web page fetched with curl), so it counts as outside content (ADR 0018);
# a command that isn't listed is ``exec``, which counts as able to send data out.
@tool(
    TOOL_NAME, risk=Risk.exec, description=DESCRIPTION, risk_fn=_risk, describe_fn=_describe, allow_for_chat=False,
    untrusted_output=True,
)
async def terminal_run(ctx: ToolContext, command: str, cwd: str | None = None, purpose: str = "", effect: str = "") -> dict:
    svc = _service(ctx)
    if svc is None:
        return {"ok": False, "error": "Running commands on this computer is not available right now."}
    return await svc.run(command, cwd, ctx, purpose, effect)


class TerminalPlugin(ToolPlugin):
    id = "terminal"
    display_name = "Terminal"
    description = "Run commands on this computer in the folders you allow, after you approve them."
    category = "utilities"
    icon = "IconTerminal2"
    selection_hint = (
        "running commands on this computer: git, builds, tests, npm or pip, scripts, files and folders in a project"
    )
    tools = [terminal_run]


PLUGIN = TerminalPlugin()
