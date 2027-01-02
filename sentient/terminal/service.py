"""Commands on this computer (docs/API.md section 18, ADR 0019).

``await app.terminal.run(command, cwd, ctx)`` checks the command in code (turned on, asked for by the user, not on
the blocklist, starting inside an allowed folder), runs it as a fresh shell process with secrets removed from its
environment, streams its output as tool progress and returns a **TerminalResult**. The timeout, the Stop button on
the command (``stop_command``) and Stop everything (``halt``) kill the whole process tree, using the sandbox's process
runner.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sentient import paths
from sentient.outgoing.secret_text import mask
from sentient.sandbox import backends, fence
from sentient.services import Service
from sentient.store.db import new_id, now_iso
from sentient.terminal import guard, handed
from sentient.terminal.handed import Handed
from sentient.tools.base import Risk, ToolContext, is_unprompted, said_yes
from sentient.tools.rules import rule_for, unprompted_message
from sentient.worklog import readers

log = logging.getLogger(__name__)

PLUGIN_ID = "terminal"
TOOL_NAME = "terminal_run"
# Runs nobody can be asked in yet (task runs, helpers, start-up): only commands that never need asking run there.
UNATTENDED_CHANNELS = frozenset({"task", "subagent", "system"})
TARGET_CHARS = 120  # approval cards show at most this much of the folder (``describe_call``)
FULL_OUTPUT_CHARS = 2_000_000  # kept per stream for the saved file; beyond this the output is dropped
BLOCKED_KINDS = [
    "format or wipe a disk",
    "shut down, restart or sign out",
    "delete from the registry",
    "delete a whole drive, system folder or home folder",
    "delete backups or change how the computer starts",
]


BEGINS_MS = 6_000  # a task that was taken shows as work within five seconds
FOLLOWED_MS = 6 * 3_600_000


async def _herdr(*args: str) -> dict | None:
    """What Herdr answers to ``herdr agent …``; None when it says no, isn't there or the time is up."""
    try:
        proc = await asyncio.create_subprocess_exec("herdr", "agent", *args, stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return None
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        return None
    try:
        return json.loads(out).get("result") or {}
    except (ValueError, AttributeError):
        return {}


@dataclass
class Check:
    command: str
    error: str | None = None
    folder: Path | None = None
    allow_listed: bool = False
    unprompted: bool = False


@dataclass
class _Running:
    id: str  # unique per run
    call_id: str | None  # the model's tool call id (the Stop button sends it); may repeat
    command: str
    cwd: str
    started_at: str
    task: asyncio.Task


@dataclass
class _Stream:
    """All output up to ``FULL_OUTPUT_CHARS`` (for the file) and how much of it was streamed live."""

    show: int
    parts: list[str] = field(default_factory=list)
    size: int = 0
    shown: int = 0

    def add(self, text: str) -> tuple[str, bool]:
        """Keep ``text``; return the part to stream live and whether the live limit was just reached."""
        self.parts.append(text)
        self.size += len(text)
        if self.shown >= self.show:
            return "", False
        part = text[: self.show - self.shown]
        self.shown += len(part)
        return part, self.shown >= self.show

    def text(self) -> str:
        return "".join(self.parts)


def _trim(text: str, cap: int) -> tuple[str, bool]:
    """At most ``cap`` characters: the start and the end (where errors usually are), with a note in between."""
    if len(text) <= cap:
        return text, False
    head = cap // 4
    tail = cap - head
    return f"{text[:head]}\n[... {len(text) - cap:,} characters cut here ...]\n{text[-tail:]}", True


class TerminalService(Service):
    name = "terminal"

    def __init__(self, app: Any):
        super().__init__(app)
        self._running: dict[str, _Running] = {}
        self._followed: dict[str, asyncio.Task] = {}  # by coding agent
        self.handed = Handed(app)
        self._stopping = False
        self._shell: tuple[str, str] | None = None
        self._shell_checked = False

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        from sentient.terminal.tool import TerminalPlugin

        if self.app.registry.plugin(PLUGIN_ID) is None:
            self.app.registry.register(TerminalPlugin())
        self._apply_enabled()
        self._loops.append(asyncio.create_task(self._watch_config(), name="terminal:config"))
        self._stopping = False
        await self.handed.start()
        await self._follow_again()

    def _apply_enabled(self) -> None:
        if self.app.registry.plugin(PLUGIN_ID) is not None:
            self.app.registry.set_hidden(PLUGIN_ID, not self.app.config.terminal.enabled)

    async def _watch_config(self) -> None:
        async with self.app.bus.subscribe() as queue:
            while True:
                event = await queue.get()
                if event.get("type") == "config.updated":
                    self._apply_enabled()

    async def stop(self) -> None:
        self._stopping = True
        for task in self._followed.values():
            task.cancel()
        await asyncio.gather(*self._followed.values(), return_exceptions=True)
        await super().stop()

    async def halt(self) -> int:
        """Stop everything: kill every running command (chat replies are cancelled first, which kills theirs)."""
        for task in self._followed.values():
            task.cancel()
        running = [r.task for r in self._running.values() if not r.task.done()]
        for task in running:
            task.cancel()
        if running:
            await asyncio.wait(running, timeout=10)
        return len(running)

    # ------------------------------------------------------------------ checks
    def shell(self) -> tuple[str, str] | None:
        if not self._shell_checked:
            self._shell = guard.find_shell()
            self._shell_checked = True
        return self._shell

    def check(self, command: str, cwd: str | None, ctx: ToolContext | None, purpose: str = "", effect: str = "") -> Check:
        """Every rule that does not depend on who can be asked, in order. Never runs anything."""
        cfg = self.app.config.terminal
        command = str(command or "").strip()
        chk = Check(command=command)
        if not cfg.enabled:
            chk.error = f"Running commands on this computer is turned off. The user can turn it on in {guard.SETTINGS}."
            return chk
        if is_unprompted(getattr(ctx, "origin", None)):
            chk.unprompted = True
            chk.error = unprompted_message("Running a command")
            return chk
        if not command:
            chk.error = "There is no command to run."
            return chk
        if len(command) > guard.MAX_COMMAND_CHARS or "\x00" in command:
            chk.error = f"The command is too long or has characters a shell can't take (at most {guard.MAX_COMMAND_CHARS} characters)."
            return chk
        what = guard.blocked_reason(command)
        if what:
            chk.error = (f"Sentient never runs commands that {what}, so this one was not run. "
                         "This is built in and can't be changed in Settings.")
            return chk
        if never := guard.never_reason(command, cfg.never_commands):
            chk.error = (f"The user set that {never} is never run, not even with their yes. Tell them the command, so they can "
                         "run it themselves.")
            return chk
        folder = guard.resolve_folder(cwd, cfg.allowed_folders, cfg.default_folder)
        if folder.error:
            chk.error = folder.error
            return chk
        chk.folder = folder.path
        chk.allow_listed = guard.is_allow_listed(command, cfg.allowed_commands)
        if cfg.always_ask and not chk.allow_listed and not (str(purpose or "").strip() and str(effect or "").strip()):
            chk.error = "Say in purpose what this command is for and in effect what it changes: the user reads both before they say yes."
        return chk

    def _check_call(self, arguments: dict, ctx: ToolContext) -> Check:
        a = arguments
        return self.check(a.get("command") or "", a.get("cwd"), ctx, a.get("purpose") or "", a.get("effect") or "")

    def risk_for(self, arguments: dict, ctx: ToolContext) -> Risk:
        """``exec``, except: a command that never needs asking is ``read``, and a call the terminal refuses anyway
        (turned off, blocked, outside the allowed folders) is ``read`` too, since it runs nothing and the user
        should not be asked to approve a refusal. Work nobody asked for stays ``exec`` so ADR 0017 refuses it."""
        chk = self._check_call(arguments, ctx)
        if chk.unprompted:
            return Risk.exec
        if chk.error or chk.allow_listed:
            return Risk.read
        return Risk.exec

    def describe(self, arguments: dict, ctx: ToolContext) -> dict:
        """Approval wording: the folder the command runs in (its end, when it is long; the card shows the command)."""
        chk = self._check_call(arguments, ctx)
        folder = str(chk.folder) if chk.folder else None
        if folder and len(folder) > TARGET_CHARS:
            folder = "..." + folder[-(TARGET_CHARS - 3):]
        return {"risk_label": "Runs a command", "target": folder}

    def _unattended_refusal(self, chk: Check, ctx: ToolContext | None) -> str | None:
        """Task runs and helpers can't stop to ask yet: only commands that never need asking run there."""
        if getattr(ctx, "channel", None) not in UNATTENDED_CHANNELS or chk.allow_listed:
            return None
        approvals = self.app.config.tools.approvals
        if self.app.config.terminal.always_ask:
            return "Commands on this computer need the user's yes, and tasks and helpers can't ask. Run it from a chat instead."
        tool = self.app.registry.get(TOOL_NAME)
        if approvals.mode == "off" or (tool is not None and rule_for(approvals.rules, tool) == "allow"):
            return None
        return ("Commands on this computer need the user's yes, and tasks and helpers can't ask yet, so this was "
                "not run. Run it from a chat instead, or the user can add it to the commands that never need "
                f"asking in {guard.SETTINGS}.")

    def needs_yes(self, tool: str, risk: Risk, ctx: ToolContext) -> bool:
        """Whether a call of a task run is a command that only the user's yes lets run. What is refused anyway isn't asked about."""
        return tool == TOOL_NAME and risk >= Risk.exec and not is_unprompted(ctx) and self._unattended_refusal(Check(""), ctx) is not None

    # ------------------------------------------------------------------ running
    async def _shown(self, text: str) -> str:
        """Output as the model may read it. What can't be checked isn't shown."""
        if not self.app.config.terminal.hide_secrets or not text:
            return text
        try:
            return await asyncio.to_thread(readers.hide_in_output, text, self.app.config.worklog.secret_files)
        except readers.Unavailable as exc:
            return f"[the output is held back: {exc}]"

    async def run(self, command: str, cwd: str | None, ctx: ToolContext, purpose: str = "", effect: str = "") -> dict:
        """Check and run one command. Returns a TerminalResult (docs/API.md section 18)."""
        started = time.perf_counter()
        chk = self.check(command, cwd, ctx, purpose, effect)
        shell = self.shell()
        yes = not chk.error and not chk.allow_listed and said_yes(ctx, TOOL_NAME, {"command": command, "cwd": cwd, "purpose": purpose, "effect": effect})
        refusal = chk.error or (None if yes else self._unattended_refusal(chk, ctx))
        if not refusal and not chk.allow_listed and self.app.config.terminal.always_ask and not yes:
            refusal = "The user didn't say yes to this command, so it was not run."
        if not refusal and shell is None:
            refusal = "No command shell was found on this computer, so the command could not run."
        argv: list[str] = []
        if not refusal:
            try:
                argv = await fence.fenced(self.app, guard.shell_argv(shell, chk.command), chk.folder, keep=[paths.files_dir()],
                                          only_reads=chk.allow_listed)
            except fence.NoFence as exc:
                refusal = str(exc)
        result: dict[str, Any] = {
            "ok": False, "command": chk.command, "cwd": str(chk.folder) if chk.folder else None,
            "shell": shell[0] if shell else None, "exit_code": None, "stdout": "", "stderr": "",
            "timed_out": False, "stopped": False, "duration_ms": 0, "output_file": None, "error": refusal,
        }
        if refusal:
            return result
        assert shell is not None and chk.folder is not None
        agent, task = guard.handed_to(chk.command)
        given = await self.handed.give(agent, mask(task), ctx.session_id) if agent else 0
        cfg = self.app.config.terminal
        streams = {"stdout": _Stream(cfg.max_output_chars), "stderr": _Stream(cfg.max_output_chars)}
        progress = getattr(ctx, "progress", None)

        def on_chunk(kind: str, text: str) -> None:
            live, full = streams[kind].add(text)
            if callable(progress):
                if live:
                    progress({"kind": kind, "text": live})
                if full:
                    progress({"kind": "status", "text": "There is more output. All of it will be saved to a file."})

        provider_keys = [p.api_key_env for p in self.app.config.models.providers.values() if p.api_key_env]
        run_id = new_id()
        env = guard.command_env(provider_keys, run_id=run_id, listed=chk.allow_listed)
        outcome: backends.Outcome | None = None
        # copies of the files it could change, so they can be put back from Activity (#142); a command that never
        # needs asking only reads, so it gets none
        snaps = getattr(self.app, "snapshots", None)
        keep = (snaps.guard(snaps.code_roots(chk.folder), ctx, source="terminal", what=chk.command)
                if snaps is not None and not chk.allow_listed else contextlib.nullcontext())
        async with keep:
            task = asyncio.create_task(
                backends.run_command(
                    argv, cwd=chk.folder, env=env,
                    timeout_s=float(cfg.timeout_s), max_chars=FULL_OUTPUT_CHARS, on_chunk=on_chunk,
                    # also processes that left the command's process group (setsid) on POSIX
                    extra_kill=lambda: guard.kill_marked(run_id),
                ),
                name=f"terminal:{run_id}",
            )
            self._running[run_id] = _Running(run_id, ctx.call_id, chk.command, str(chk.folder), now_iso(), task)
            try:
                outcome = await task
            except asyncio.CancelledError:
                me = asyncio.current_task()
                if me is not None and me.cancelling():
                    raise  # the reply or run this belongs to was stopped: the process tree is already gone
                result["stopped"] = True  # the command's own Stop button
            finally:
                self._running.pop(run_id, None)
                # nothing the command started outlives it, even outside its process group
                await asyncio.shield(asyncio.to_thread(guard.kill_marked, run_id))

        # before anything is cut or saved: a cut could hide half a key's pattern, and the saved file can be read again
        stdout, stderr = await self._shown(streams["stdout"].text()), await self._shown(streams["stderr"].text())
        result["stdout"], cut_out = _trim(stdout, cfg.max_output_chars)
        result["stderr"], cut_err = _trim(stderr, cfg.max_output_chars)
        if outcome is not None:
            result["exit_code"] = outcome.exit_code
            result["timed_out"] = outcome.timed_out
            if outcome.spawn_error:
                result["error"] = f"Could not start {shell[0]}: {outcome.spawn_error}"
            elif outcome.timed_out:
                result["error"] = (f"The command took longer than {cfg.timeout_s} seconds and was stopped. "
                                   f"The user can change the time limit in {guard.SETTINGS}.")
            cut_out = cut_out or outcome.stdout_truncated
            cut_err = cut_err or outcome.stderr_truncated
        else:
            result["error"] = "The command was stopped before it finished."
        result["ok"] = outcome is not None and not result["error"] and outcome.exit_code == 0
        if cut_out or cut_err:
            result["output_file"] = await asyncio.to_thread(self._save_output, run_id, chk, shell[0], stdout, stderr)
        result["duration_ms"] = int((time.perf_counter() - started) * 1000)
        if given:
            if result["ok"] or result["timed_out"]:  # with --wait the command may end before the agent does
                await self._follow(given, agent, ctx.session_id)
            else:
                await self.handed.now(given, handed.NOT_GIVEN if outcome is not None else handed.UNKNOWN)
        return result

    # ------------------------------------------------------------------ a task given to a coding agent
    async def _follow(self, given: int, agent: str, session_id: str | None, since: str = "") -> None:
        """``since``: when it was begun before a restart; a task that ended meanwhile is told right away."""
        if (before := self._followed.get(agent)) is not None:
            before.cancel()  # its new task is the one to hear about
        await self.handed.now(given, handed.WORKING)
        left = FOLLOWED_MS - int((datetime.now(UTC) - datetime.fromisoformat(since)).total_seconds() * 1000) if since else FOLLOWED_MS
        task = self._followed[agent] = asyncio.create_task(self._tell_when_done(given, agent, session_id, max(1, left), begun=bool(since)), name=f"terminal:follow:{agent}")

        def over(done: asyncio.Task) -> None:
            if self._followed.get(agent) is done:
                del self._followed[agent]
            if not done.cancelled() and done.exception() is not None:
                log.warning("could not follow a coding agent: %s", type(done.exception()).__name__)

        task.add_done_callback(over)

    async def _follow_again(self) -> None:
        for task in await self.handed.open():
            if task["state"] == handed.WORKING:
                await self._follow(task["id"], task["agent"], task["session_id"], task["begun_at"])

    async def _tell_when_done(self, given: int, agent: str, session_id: str | None, left: int, begun: bool = False) -> None:
        """Herdr reports the change itself, so nothing is asked over and over and no model is called. A task that was
        done before the command returned is in the chat's answer already: only one still being worked on is followed."""
        if not begun and await _herdr("wait", agent, "--until", "working", "--timeout", str(BEGINS_MS)) is None:
            there = (await _herdr("get", agent) or {}).get("agent") or {}
            await self.handed.now(given, handed.ENDED if there.get("agent_status") in ("done", "idle") else handed.UNKNOWN, there.get("cwd") or "")
            return
        if await _herdr("wait", agent, "--timeout", str(left)) is None:
            await self.handed.now(given, handed.UNKNOWN)
            return
        now = (await _herdr("get", agent) or {}).get("agent") or {}
        project = handed.project_of(now.get("cwd") or "", agent)
        waits = now.get("agent_status") == "blocked"
        await self.handed.now(given, handed.WAITS if waits else handed.ENDED, now.get("cwd") or "")
        await self.app.notify(
            "warning" if waits else "info",
            f"The coding agent in {project} {'waits for your answer' if waits else 'has finished your task'}.",
            title="Coding agent", payload={"event": "agent_waits" if waits else "agent_done", "project": project, "session_id": session_id or ""})

    def _save_output(self, run_id: str, chk: Check, shell: str, stdout: str, stderr: str) -> str | None:
        files_root = paths.files_dir()
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in run_id)[:80] or new_id()
        rel = f"outputs/terminal-{safe}.txt"
        body = f"$ {chk.command}\n(in {chk.folder}, {shell})\n\n--- output ---\n{stdout}\n--- errors ---\n{stderr}\n"
        try:
            path = files_root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
        except OSError as exc:
            log.warning("terminal: could not save long output: %s", exc)
            return None
        return rel

    # ------------------------------------------------------------------ control
    def stop_command(self, ident: str) -> bool:
        """Kill a running command by its run id or tool call id (its card's Stop button). The tool returns what
        it printed so far. False when nothing with that id is running."""
        hits = [r for r in self._running.values() if ident in (r.id, r.call_id) and not r.task.done()]
        for running in hits:
            running.task.cancel()
        return bool(hits)

    def status(self) -> dict:
        cfg = self.app.config.terminal
        shell = self.shell()
        return {
            "enabled": cfg.enabled,
            "shell": shell[0] if shell else None,
            "shell_path": shell[1] if shell else None,
            "allowed_folders": list(cfg.allowed_folders),
            "default_folder": str(guard.resolve_folder(None, cfg.allowed_folders, cfg.default_folder).path or "") or None,
            "blocked": list(BLOCKED_KINDS),
            "running": [
                {"id": r.id, "call_id": r.call_id, "command": r.command, "cwd": r.cwd, "started_at": r.started_at}
                for r in self._running.values() if not r.task.done()
            ],
        }
