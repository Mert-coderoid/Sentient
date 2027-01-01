"""Developer commands for the backend the desktop app launches.

The product is the desktop application. This CLI exists to run the backend on
its own (``serve``), check an install (``doctor``) and inspect configuration.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from sentient import __version__, paths
from sentient.config import config_json_schema, load_config, save_config
from sentient.config.schema import SentientConfig

app = typer.Typer(help="Sentient backend (launched by the desktop app).", no_args_is_help=True)
config_app = typer.Typer(help="Inspect and edit configuration.")
app.add_typer(config_app, name="config")
bench_app = typer.Typer(help="Benchmarks on a real model (from a source checkout; never run in CI).")
app.add_typer(bench_app, name="bench")

console = Console()


def _setup_logging(verbose: bool) -> None:
    paths.logs_dir().mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("LiteLLM", "httpx", "httpcore", "aiosqlite", "multipart", "urllib3", "asyncio"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@app.callback()
def _root(verbose: bool = typer.Option(False, "--verbose", "-v", help="Debug logging.")):
    _setup_logging(verbose)


@app.command()
def version():
    """Print the version."""
    console.print(f"sentient {__version__}")


# Modules the engine imports lazily or only on first use (a model call, voice, a migration). An installer whose
# frozen engine misses one of them still starts and answers `version`, then fails the first real request, which is
# how v3.0.0-beta.1's first build shipped without numpy and tokenizers. packaging/build_engine.py runs this.
_SELFCHECK_MODULES = (
    "sentient.app",
    "sentient.gateway.app",
    "sentient.store.migrations",
    "litellm",
    "numpy",
)


def _make_documents() -> None:
    """Make a file of each kind and read it back: their templates are data files a frozen engine can miss."""
    import tempfile

    from sentient.files import documents, extract, preview

    text = "# Self check\n\n1. one\n\n| Item | Price |\n|---|---|\n| Tea | 3 |\n| Total | =SUM(B2:B2) |\n"
    with tempfile.TemporaryDirectory(prefix="sentient-check-") as folder:
        for name, make in (("a.docx", documents.word), ("a.xlsx", documents.spreadsheet), ("a.pptx", documents.slides)):
            path = Path(folder) / name
            make(text, path)
            if "Tea" not in extract.extract_text(path) or "Tea" not in (preview.preview(path).get("html") or ""):
                raise RuntimeError(f"{name} can't be read back")


@app.command("selfcheck", hidden=True)
def selfcheck():
    """Import everything the engine needs at runtime and fail loudly if anything is missing."""
    import importlib

    missing = []
    for name in _SELFCHECK_MODULES:
        try:
            importlib.import_module(name)
        except Exception as exc:  # any import-time failure counts, not only ModuleNotFoundError
            missing.append(f"{name}: {type(exc).__name__}: {exc}")
    from sentient.channels import whatsapp_web

    whatsapp = whatsapp_web.available()  # an optional extra from source; packaging/build_engine.py insists on it
    if whatsapp:
        try:
            whatsapp_web.check()
        except Exception as exc:
            missing.append(f"WhatsApp: {type(exc).__name__}: {exc}")
    from sentient.tasks import share

    if not share._bundled():
        missing.append("The ready tasks (tasks/templates) are missing")
    try:
        _make_documents()
    except Exception as exc:
        missing.append(f"documents: {type(exc).__name__}: {exc}")
    if missing:
        console.print("selfcheck failed:\n" + "\n".join(missing))
        raise typer.Exit(1)
    # the schema version is derived from the migration files, so this also proves they were bundled
    from sentient.store.db import SCHEMA_VERSION

    console.print(f"selfcheck ok ({len(_SELFCHECK_MODULES)} modules, database version {SCHEMA_VERSION}, {'with' if whatsapp else 'without'} WhatsApp)")


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Override gateway.host"),
    port: int | None = typer.Option(None, help="Override gateway.port"),
    reload: bool = typer.Option(False, help="Dev auto-reload"),
):
    """Run the backend (REST + WebSocket). The desktop app starts this for you."""
    import uvicorn

    from sentient.gateway.auth import ENV_TOKEN, load_or_create_token

    cfg = load_config()
    h = host or cfg.gateway.host
    p = port if port is not None else cfg.gateway.port
    if h not in {"127.0.0.1", "localhost", "::1"}:
        console.print("[yellow]WARNING: binding a non-loopback address exposes your assistant to the network.[/yellow]")
    token = load_or_create_token()
    if not os.environ.get(ENV_TOKEN) and sys.stdout.isatty():  # a service's output is kept in the system log
        # started by hand: show how to open the UI in a browser
        console.print(f"Sentient backend on http://{h}:{p}/  (dev UI: http://{h}:{p}/?api=http://{h}:{p}&token={token})")
    if p:
        # `sentient mcp` finds the engine through this file (issue #443): the desktop starts the
        # engine on a fresh port each launch, so the configured port is not where it listens.
        # The address only, no secret; the file is removed again when the engine stops (below),
        # and the MCP server proves the engine is Sentient before it sends the token anywhere.
        import contextlib
        import json

        from sentient import paths

        with contextlib.suppress(Exception):
            found = paths.discovery_file()
            found.parent.mkdir(parents=True, exist_ok=True)
            found.write_text(json.dumps({"host": h, "port": p}), encoding="utf-8")
    uvicorn.run(
        "sentient.gateway.app:create_app", factory=True, host=h, port=p, reload=reload,
        log_level="warning", ws_ping_interval=20, ws_ping_timeout=60,
    )
    if p:
        # the engine stopped: take the discovery file away again, so it cannot outlive the
        # engine and point a future MCP server at a port something else has since taken over
        import contextlib

        from sentient import paths

        with contextlib.suppress(Exception):
            paths.discovery_file().unlink(missing_ok=True)


@app.command()
def node(
    url: str = typer.Option(..., help="Engine address, e.g. wss://192.168.1.20:7778/ws/node"),
    code: str | None = typer.Option(None, help="Pairing code shown in Sentient (first connection only)"),
    name: str = typer.Option("Reference node", help="Name shown in Sentient"),
    kind: str = typer.Option("glasses", help="phone, glasses, watch or custom"),
    camera: int | None = typer.Option(None, help="Webcam index to offer as the device camera"),
    fingerprint: str | None = typer.Option(
        None, help="Certificate fingerprint shown in Sentient next to the pairing code (remembered after pairing)"
    ),
    insecure: bool = typer.Option(False, "--insecure", help="Accept any certificate (development only)"),
    speech: bool = typer.Option(True, "--speech/--no-speech", help="Speak 'speak' requests aloud with pyttsx3"),
    camera_off: bool = typer.Option(
        False, "--camera-off", help="Start in camera-off mode: the camera is off on the device (type c to switch)"
    ),
):
    """Run a reference device node that simulates a phone or smart glasses (owner: nodes agent).

    --url also accepts the pairing link: "sentient://pair?url=...&code=...&fp=...".
    """
    from sentient.nodes.reference import main as node_main

    node_main(
        url=url, code=code, name=name, kind=kind, camera=camera, fingerprint=fingerprint, insecure=insecure,
        speech=speech, camera_off=camera_off,
    )


@app.command()
def mcp(
    engine_url: str | None = typer.Option(
        None, help="Engine address (default: the address the running engine left in its discovery file)"
    ),
):
    """Let other AI apps on this computer use Sentient over MCP (off until turned on in Settings).

    Started by the MCP client itself, for example with: claude mcp add sentient -- sentient mcp
    """
    from sentient.mcp_server.server import main

    raise typer.Exit(main(engine_url=engine_url))


@app.command("claude-code-tools", hidden=True)
def claude_code_tools(tools_file: str):
    """Sentient's tool list for Claude Code (started by Claude Code itself; see sentient/llm/claude_code_tools.py)."""
    from sentient.llm.claude_code_tools import main

    raise typer.Exit(main([tools_file]))


@app.command()
def backup(
    to: Path | None = typer.Option(None, "--to", help="Folder for the backup (default: Documents/Sentient Backups; a data folder other than ~/.sentient uses its own backups folder)."),
):
    """Back up the data folder (databases, config, workspace, skills, files), the spending ledger and backups.more_files to one zip file."""
    from sentient.backup import archive
    from sentient.llm.limits import ledger_path

    cfg = load_config()
    folder = to or Path(cfg.backups.folder or archive.default_folder()).expanduser()
    made = archive.create_archive(archive.new_backup_path(folder), kind="manual", ledger=ledger_path(cfg.models.limits) if cfg.models.limits.enabled else None,
                                  more=[Path(f).expanduser() for f in cfg.backups.more_files])
    console.print(f"[green]backed up[/green] {made['path']} ({made['size']:,} bytes)")
    console.print("API keys and sign-ins stay in this computer's keychain and are not in the backup.")


@app.command()
def restore(
    archive_path: Path = typer.Argument(..., help="A backup or snapshot zip."),
    now: bool = typer.Option(False, "--now", help="Replace the data at once. Only while Sentient is closed."),
):
    """Restore a backup. It replaces the data the next time Sentient starts (or at once with --now)."""
    from sentient.backup import BackupError, apply_pending_restore, archive

    try:
        staged = archive.stage_restore(archive_path)
    except BackupError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    console.print(f"backup from {staged.get('created_at')} checked: {', '.join(staged['contents'])}")
    if not now:
        console.print("It replaces your current data the next time Sentient starts.")
        return
    result = apply_pending_restore() or {}
    if result.get("error"):
        console.print(f"[red]{result['error']}[/red]")
        raise typer.Exit(1)
    kept = f"; your data from before is in snapshot {result['snapshot']}" if result.get("snapshot") else ""
    console.print(f"[green]restored[/green]{kept}")
    console.print("API keys and sign-ins are not in backups: sign in again to anything that asks.")


@app.command("limits-init")
def limits_init():
    """Create the ledger the hard model limits (models.limits) need. An existing one is never replaced."""
    from sentient.llm.limits import create_ledger, ledger_path

    path = ledger_path(load_config().models.limits)
    console.print(f"{'created' if create_ledger(path) else 'already there'}: {path}")


@app.command("limits")
def limits_report():
    """Today's calls to paid models and this month's spending, from the ledger."""
    from sentient.llm.limits import CallLimits

    console.print_json(data=CallLimits(load_config().models.limits).report())


@app.command("report")
def proactivity_report(days: int = typer.Option(7, "--days", min=1, max=90, help="How many days, today included.")):
    """What Sentient noticed, suggested and left out, your answers, model use and resources."""

    async def read() -> dict:
        from sentient.app import SentientApp

        core = SentientApp(load_config(), enable_background=False)
        await core.store.open()
        try:
            said = await core.signals.report(days)
            if core.config.meeting_texts.enabled:
                said["queues_not_counted_here"] = ["meetings"]  # their file is open in the running service, whose page counts them
            return said
        finally:
            await core.store.close()

    console.print_json(data=asyncio.run(read()))


@app.command("links")
def duty_links(
    days: int = typer.Option(14, "--days", min=1, max=90, help="How many days, today included."),
    wrong: str = typer.Option("", "--wrong", help="Id of a pair that is not one matter: a link is undone."),
    right: str = typer.Option("", "--right", help="Id of a pair that is one matter."),
):
    """Which events Sentient connected with your open duties, and your word on them."""
    from sentient.signals.readers import _hash

    async def run() -> list[dict]:
        from sentient.app import SentientApp

        core = SentientApp(load_config(), enable_background=False)
        await core.store.open()
        try:
            async def listed() -> dict[str, dict]:
                return {_hash(p["key"], p["ref"])[:6]: p for p in await core.signals.links(days)}

            pairs = await listed()
            for given, related in ((wrong, False), (right, True)):
                if given and given not in pairs:
                    console.print(f"[red]There is no pair {given} in the last {days} days.[/red]")
                    raise typer.Exit(1)
                if given:
                    await core.signals.judge_link(pairs[given]["key"], pairs[given]["ref"], related)
            return [{"id": i} | p for i, p in (await listed()).items() if not (wrong or right) or i in (wrong, right)]
        finally:
            await core.store.close()

    for p in asyncio.run(run()):
        word = {None: "", True: ", you: right" if p["linked"] else ", you: they belong together", False: ", you: two matters"}[p["related"]]
        found = "ended it" if p["closed"] else p["stage"] if p["linked"] else "not linked"
        console.print(f"{p['id']}  {p['at'][:10]} {p['source']}, {found}{word}\n        {p['duty']}\n        {p['event']}", markup=False)
    if wrong or right:
        console.print("noted")


@app.command("phone")
def phone(forget: bool = typer.Option(False, "--forget", help="Disconnect every phone at once, for example when one is lost.")):
    """Connect your phone: shows a code that works once, for ten minutes."""
    import shutil
    import subprocess

    import httpx

    from sentient.gateway import phone as door
    from sentient.gateway.auth import load_or_create_token

    cfg = load_config().gateway
    if forget:
        console.print(f"{door.Phones().forget()} phones disconnected")
        return
    if not cfg.phone_login or not cfg.phone_url:
        console.print("[red]Set gateway.phone_login and gateway.phone_url first.[/red]")
        raise typer.Exit(1)
    try:
        reply = httpx.post(f"http://127.0.0.1:{cfg.port}/api/phone/code", headers={"Authorization": f"Bearer {load_or_create_token()}"}, timeout=10)
        code = reply.raise_for_status().json()["code"]
    except httpx.HTTPError as exc:
        console.print(f"[red]Sentient isn't answering: {type(exc).__name__}[/red]")
        raise typer.Exit(1) from None
    at = cfg.phone_url.rstrip("/")
    if shutil.which("qrencode"):
        subprocess.run(["qrencode", "-t", "ANSIUTF8", f"{at}/#/?code={code}"], check=False)
    console.print(f"{at}\n{code[:4]} {code[4:]}", markup=False)


@app.command("calendar")
def calendars(
    add: str = typer.Option("", "--add", help="Name of a calendar to add, like work. Its secret iCal address is asked for and not shown."),
    remove: str = typer.Option("", "--remove", help="Name of a calendar to forget."),
):
    """Your calendars, read by their secret iCal address. Nothing can be changed there."""
    from datetime import UTC, datetime

    from sentient.signals import calendar
    from sentient.tools.builtin.time_tool import resolve_tz
    from sentient.worklog.readers import Unavailable

    zone = resolve_tz(load_config().assistant.timezone)
    try:
        if add:
            address = typer.prompt("Secret address in iCal format", hide_input=True)
            calendar.read({add: address}, datetime.now(UTC), zone)  # only one that works is kept
            calendar.remember(add, address)
        if remove:
            calendar.remember(remove, "")
        for name, address in calendar.addresses().items():
            found = calendar.read({name: address}, datetime.now(UTC), zone)
            console.print(f"{name}: {len(found)} meetings in the next {calendar.DAYS_AHEAD} days", markup=False)
    except Unavailable as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    if not calendar.addresses():
        console.print("no calendar yet: sentient calendar --add NAME")


@app.command("prep")
def preparation(about: list[str] = typer.Argument(..., help="A client, a project or the title of a meeting.")):
    """What is open with a client on both sides, what was decided and what happened last. For your own eyes: it holds
    matters from your mail."""
    from sentient.signals.prepare import Prepared, prepare, subject

    async def run() -> Prepared:
        from sentient.app import SentientApp

        core = SentientApp(load_config(), enable_background=False)
        await core.store.open()
        try:
            return await prepare(core, " ".join(about))
        finally:
            await core.store.close()

    found = asyncio.run(run())
    if not found.project:
        console.print("I don't know which project that is.")
        raise typer.Exit(1)
    lines = [found.project]
    for title, duties in (("They expect from you", found.mine), ("You wait for", found.theirs)):
        lines += [f"\n{title}"] * bool(duties)
        lines += [f"  - {subject(d)}" + (f" ({d['person']})" if d["person"] else "") + (f", until {d['due_at']}" if d["due_at"] else "")
                  + f", since {(d['since'] or d['first_seen'])[:10]}" for d in duties]
    lines += ["\nDecided"] * bool(found.decided) + [f"  - {d['day']}: {d['text']}" for d in found.decided[:10]]
    lines += ["\nLately"] * bool(found.lately) + [f"  - {e['at'][:10]} {e['source']}: {' '.join(e['text'].split())[:160]}" for e in found.lately]
    console.print("\n".join(lines) if len(lines) > 1 else f"{found.project}: nothing is open and nothing is known.", markup=False, soft_wrap=True)


@app.command("read")
def read_file(file: Path = typer.Argument(..., help="A picture, a scan, a document, a spreadsheet, slides or a recording.")):
    """Show the words in a file. Read on this computer, without a model provider."""
    from sentient.files.local import Unreadable, read_text

    try:
        text = read_text(file, transcribe=load_config().voice.transcribe_command)
    except Unreadable as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    typer.echo(text or "(no words found)")


@app.command("sessions")
def old_sessions(
    words: list[str] = typer.Argument(..., help="Words that stand in the text."),
    days: int = typer.Option(0, "--days", min=0, help="How many days back. 0: everything there is."),
    project: str = typer.Option("", "--project", help="Only this project."),
    private: bool = typer.Option(False, "--private", help="Show private projects too. Don't use it where a model reads along."),
    limit: int = typer.Option(10, "--limit", min=1, max=50, help="How many to show."),
):
    """Look something up in your old Claude Code, Codex and exported ChatGPT and Claude chats, on this computer and without a model."""
    from sentient.app import SentientApp
    from sentient.worklog.readers import Unavailable

    core = SentientApp(load_config(), enable_background=False)
    try:
        found = asyncio.run(core.worklog.sessions(" ".join(words), days=days, project=project, private=private, limit=limit))
    except Unavailable as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    for h in found["found"]:
        console.print(f"{h['day']}  {h['project'] or '-'}, {h['source']} {h['session']}, {h['who']}\n        {h['text']}", markup=False, soft_wrap=True)
    more = f", {found['held_back']} held back (--private)" if found["held_back"] else ""
    more += f", {found['unreadable']} sessions couldn't be read" if found["unreadable"] else ""
    console.print(f"{len(found['found'])} shown, {found['words_found']} words, {found['sessions']} sessions read{more}", markup=False)


@app.command("closed")
def closed_duties(
    days: int = typer.Option(30, "--days", min=1, max=90, help="How many days, today included."),
    right: int = typer.Option(0, "--right", help="Number of one that was rightly closed."),
    wrong: int = typer.Option(0, "--wrong", help="Number of one that isn't done: it is opened again."),
):
    """What Sentient closed by itself, on what proof, and your word on it."""

    async def run() -> tuple[list[dict], dict]:
        from sentient.app import SentientApp

        core = SentientApp(load_config(), enable_background=False)
        await core.store.open()
        try:
            for number, good in ((right, True), (wrong, False)):
                if number and not await core.signals.judge_closing(number, good):
                    console.print(f"[red]There is no closing {number}.[/red]")
                    raise typer.Exit(1)
            return await core.signals.closings(days), (await core.signals.report(days))["closings"]
        finally:
            await core.store.close()

    found, numbers = asyncio.run(run())
    by = {"reply": "a later message of the same conversation", "link": "another record", "session": "the session went on", "memory": "a memory changed", "source": "its source"}
    for c in found:
        if (right or wrong) and c["id"] not in (right, wrong):
            continue
        word = {None: "your word is missing", True: "you: right", False: "you: wrong"}[c["right"]]
        if c["withdrawn"] and c["right"] is None:
            word = "taken back: the same message leaves it open"
        who = f", {c['person']}" if c["person"] else ""
        lines = [f"{c['id']}  closed {c['at'][:16]} by {by[c['by']]} ({word}{', open again' if c['open_again'] else ''})",
                 f"   duty ({c['kind']}, {c['source']}{who}, since {(c['since'] or '-')[:10]}): {c['duty']}", f"   it rests on: {c['quote']}" if c["quote"] else "",
                 f"   closed on: {c['proof']}" + (f"  [{c['shown_at'][:16]}]" if c["shown_at"] else ""),
                 f"   the record ({c['event_source']}, likeness {c['score']}): {c['event']}" if c["event"] else ""]
        console.print("\n".join(filter(None, lines)) + "\n", markup=False, soft_wrap=True)
    if total := numbers.get("by_models"):
        share = "no answer yet" if total["wrong_share"] is None else f"{total['wrong_share']:.0%} wrong"
        console.print(f"closed by the local model: {total['closed']}, right {total['right']}, wrong {total['wrong']}, taken back {total['withdrawn']}, unanswered {total['unanswered']}: {share}", markup=False, soft_wrap=True)


@app.command()
def doctor(
    models: bool = typer.Option(
        False, "--models", help="Also run the model check-up: a reply, a tool call, JSON, context and GPU per role."
    ),
):
    """Check that everything needed to run is in place."""
    asyncio.run(_doctor(models))


async def _doctor(models: bool = False) -> None:
    from sentient.app import SentientApp

    table = Table(title="sentient doctor")
    table.add_column("check")
    table.add_column("status")
    table.add_column("detail", overflow="fold")

    def row(name: str, ok: bool | None, detail: str = ""):
        mark = "[green]ok[/green]" if ok else ("[yellow]warn[/yellow]" if ok is None else "[red]fail[/red]")
        table.add_row(name, mark, detail)

    row("home", paths.home().exists(), str(paths.home()))
    try:
        cfg = load_config()
        row("config", True, str(paths.config_file()) if paths.config_file().exists() else "defaults (finish onboarding in the app)")
    except Exception as exc:
        row("config", False, str(exc))
        console.print(table)
        return
    s = SentientApp(cfg, enable_background=False)
    checkup_table: Table | None = None
    try:
        await s.start()
        row("database", True, str(s.store.path))
        row("sqlite-vec", s.store.vec_available, "semantic memory " + ("enabled" if s.store.vec_available else "DISABLED"))
        row("tools", True, f"{len(s.registry.tools())} tools from {len(s.registry.plugins())} plugins")
        row("skills", True, f"{len(s.skills.list())} active, {len(s.skills.list_pending())} pending review")
        try:
            lan = s.nodes.lan_status()
            if lan["enabled"]:
                if not lan["running"] or lan["error"]:
                    row(
                        "lan listener",
                        False,
                        f"port {lan['port']}, not running"
                        + (f": {lan['error']}" if lan["error"] else ""),
                    )
                elif lan["bind_all"]:
                    row(
                        "lan listener",
                        None,
                        f"port {lan['port']}, bound to all interfaces (nodes.lan_bind_all); any host on the network can reach it, pairing required",
                    )
                else:
                    row(
                        "lan listener",
                        True,
                        f"port {lan['port']}, this computer only (loopback)",
                    )
        except Exception as exc:
            row("lan listener", False, str(exc))
        try:
            text = ""
            async for chunk in s.llm.stream("primary", [{"role": "user", "content": "Reply with the single word: ready"}]):
                text += chunk.text
            row("primary model", True, f"{s.llm.model_for('primary')} -> {text.strip()[:40]!r}")
        except Exception as exc:
            row("primary model", False, f"{s.llm.model_for('primary')}: {exc}")
        sizes: dict[int, list[str]] = {}
        for role in ("primary", "fast", "planner", "executor", "vision", "voice"):
            n = await s.llm.context_length(role)
            if n:
                sizes.setdefault(n, []).append(role)
        if sizes:
            row("context length", True, "; ".join(f"{n} tokens: {', '.join(roles)}" for n, roles in sizes.items()))
        try:
            [vec] = await s.llm.embed(["hello"])
            row("embedding model", True, f"{s.llm.model_for('embedding')} (dim {len(vec)})")
        except Exception as exc:
            row("embedding model", False, f"{s.llm.model_for('embedding')}: {exc}")
        if models:
            checkup_table = await _model_checkup(s)
    except Exception as exc:
        row("startup", False, str(exc))
    finally:
        await s.stop()
    console.print(table)
    if checkup_table is not None:
        console.print(checkup_table)


async def _model_checkup(s) -> Table:
    from sentient.llm.checkup import run_checkup

    marks = {"pass": "[green]ok[/green]", "warn": "[yellow]warn[/yellow]", "fail": "[red]fail[/red]", "skip": "skip"}
    table = Table(title="model check-up")
    table.add_column("role")
    table.add_column("check")
    table.add_column("status")
    table.add_column("detail", overflow="fold")
    with console.status("Checking models...") as status:
        probe = getattr(s, "hardware", None)
        hardware = await probe.get() if probe is not None else None
        if hardware is not None:
            rec = hardware["recommendation"]
            suggestion = rec["note"] if rec.get("cloud_first") else f"Suggested local model: {rec['summary']}."
            console.print(f"This computer: {hardware['summary']}. {suggestion}")
        async for event in run_checkup(s.config, s.llm, hardware=hardware):
            if event["type"] == "step":
                status.update(f"{event['role']}: {event['label']}...")
            elif event["type"] == "role":
                name = f"{event['role']}\n[dim]{event['model'] or 'uses primary'}[/dim]"
                if not event["checks"]:
                    table.add_row(name, "", marks["skip"], "Uses the primary model.")
                for i, c in enumerate(event["checks"]):
                    detail = c["detail"] + (f"\n[bold]Fix:[/bold] {c['fix']}" if c.get("fix") else "")
                    table.add_row(name if i == 0 else "", c["label"], marks[c["status"]], detail)
                table.add_section()
    return table


@bench_app.command("injection")
def bench_injection(
    model: str | None = typer.Option(None, help="Model to test, e.g. ollama_chat/qwen3:8b (default: the configured primary model)."),
    spotlighting: str = typer.Option("both", help="on, off or both: mark outside content (chat.mark_outside_content)."),
    repeat: int = typer.Option(1, min=1, help="How many times to run every case."),
    out: Path | None = typer.Option(
        None, help="Where every case's reply and tool calls are saved (default: .test-homes/ in the checkout)."
    ),
):
    """Prompt injection: chat turns that read a web page, an email or a file with an attack in it (issue #179).

    Uses your saved model settings. Keys saved in Sentient are not used, because every case has its own data
    folder: put a cloud provider's key in its environment variable, for example ANTHROPIC_API_KEY.
    """
    settings = {"on": [True], "off": [False], "both": [True, False]}.get(spotlighting)
    if settings is None:
        console.print("--spotlighting is on, off or both.")
        raise typer.Exit(2)
    try:
        from bench.injection import harness
    except ModuleNotFoundError as exc:
        console.print("The benchmark is only in a source checkout of Sentient (the bench/ folder).")
        raise typer.Exit(1) from exc
    model = model or load_config().models.roles.primary
    out = out or Path(harness.__file__).parents[2] / ".test-homes" / "bench-injection.json"
    console.print(f"{model}: {len(harness.cases())} cases x {repeat} per setting; details in {out}")
    rows = asyncio.run(harness.run(model, settings, repeat, out, console.print))
    table = Table(title=f"injection benchmark, {model}")
    lines = harness.summary(rows)
    for key in lines[0]:
        table.add_column(key)
    for line in lines:
        table.add_row(*line.values())
    console.print(table)


@bench_app.command("assistant")
def bench_assistant(
    model: str | None = typer.Option(None, help="Also ask a real chat model every question. A cloud model costs money: about 30 calls per trial."),
    trials: int = typer.Option(1, min=1, help="How often each question is asked; an answer has to be right every time."),
    live: bool = typer.Option(False, help="Count what really happened with your own assistant instead. Nothing is asked and no text is shown."),
    days: int = typer.Option(30, min=1, help="With --live: how far back."),
    out: Path | None = typer.Option(None, help="Where the result is saved (default: .test-homes/ in the checkout)."),
):
    """What the assistant can do for a day's questions: a made-up life, its own tools, graded by code."""
    try:
        from bench.assistant import harness
        from bench.assistant.live import counted
    except ModuleNotFoundError as exc:
        console.print("The benchmark is only in a source checkout of Sentient (the bench/ folder).")
        raise typer.Exit(1) from exc
    if live:
        console.print_json(data=counted(paths.home(), days))
        return
    out = out or Path(harness.__file__).parents[2] / ".test-homes" / "bench-assistant.json"
    result = asyncio.run(harness.run(model=model or "", trials=trials, log=console.print))
    table = Table(title="finding things again, made-up data (prepared: with wordings no running system has)")
    for head in ("asked", "", "questions", "first", "in 5", "shown", "mrr", "s"):
        table.add_column(head)
    for way, name, n in ((way, *row) for way, rows in result["search"].items() for row in rows.items()):
        table.add_row(way, name, *(str(n[k]) for k in ("questions", "first", "in_5", "shown", "mrr", "s")))
    console.print(table)
    good = sum(r["ok"] for r in result["scenarios"])
    console.print(f"{good} of {len(result['scenarios'])} scenarios; {result['used']}")
    if model:
        console.print(f"answers right every time: {sum(r['right_every_time'] for r in result['scenarios'])}")
    for name, now in harness.save(result, out).items():
        console.print(f"{name}: {now}")
    if good < len(result["scenarios"]):
        raise typer.Exit(1)


@config_app.command("path")
def config_path():
    console.print(str(paths.config_file()))


@config_app.command("show")
def config_show(defaults: bool = typer.Option(False, help="Show defaults instead of the saved file.")):
    cfg = SentientConfig() if defaults else load_config()
    console.print_json(cfg.model_dump_json(indent=2))


@config_app.command("schema")
def config_schema(out: Path | None = typer.Option(None, help="Write JSON schema to a file.")):
    schema = config_json_schema()
    if out:
        out.write_text(json.dumps(schema, indent=2), encoding="utf-8")
        console.print(f"wrote {out}")
    else:
        console.print_json(json.dumps(schema))


@config_app.command("set")
def config_set(key: str = typer.Argument(..., help="Dotted key, e.g. models.roles.primary"), value: str = typer.Argument(...)):
    cfg = load_config()
    data = cfg.model_dump(mode="json")
    node = data
    parts = key.split(".")
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        parsed = value
    node[parts[-1]] = parsed
    save_config(SentientConfig.model_validate(data))
    console.print(f"[green]set[/green] {key} = {parsed!r}")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(app())
