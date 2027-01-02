"""What a command or a script can't see, whatever the user said yes to. With the real bubblewrap."""

import shutil
from pathlib import Path

import pytest

from sentient import paths
from sentient.app import SentientApp
from sentient.sandbox import fence
from sentient.tools.base import ToolContext
from tests.conftest import FakeProvider

pytestmark = pytest.mark.skipif(not shutil.which("bwrap"), reason="needs bubblewrap")


@pytest.fixture
async def app(config, isolated_home, tmp_path):
    work = tmp_path / "work"
    for name, text in {"work/client/meetings/2026-12-01.md": "the offer is 900", "work/client/notes.md": "open notes",
                       "keys/id": "private key"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    config.terminal.enabled, config.terminal.allowed_folders = True, [str(work)]
    config.terminal.hidden_folders = [str(tmp_path / "keys")]
    config.sandbox.backend = "process"  # a container sees none of these folders anyway, so where Docker runs the fence wouldn't be tried
    app = await SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "f.db", enable_background=False).start()
    paths.files_dir().mkdir(parents=True, exist_ok=True)
    (paths.files_dir() / "out.txt").write_text("a saved result")
    (paths.home() / "gateway.token").write_text("the engine's key")
    app.meeting_texts.cfg.enabled = True
    app.config.worklog.roots = [str(work)]
    yield app
    await app.stop()


async def run(app, command: str) -> dict:
    return await app.terminal.run(command, None, ToolContext(store=app.store, config=app.config, llm=app.llm, session_id="s", channel="desktop", extra={"app": app}))


async def test_a_command_works_in_its_folder_and_finds_the_private_ones_empty(app, tmp_path):
    seen = await run(app, "cat client/notes.md && echo more >> client/notes.md")
    assert seen["ok"] and seen["stdout"] == "open notes" and (tmp_path / "work/client/notes.md").read_text() == "open notesmore\n"
    for file in (paths.home() / "gateway.token", paths.home() / "f.db", tmp_path / "keys/id"):
        got = await run(app, f"cat '{file}'")
        assert not got["ok"] and got["stdout"] == "", file
    assert (await run(app, "cat client/meetings/*.md; grep -r offer . | wc -l"))["stdout"].strip() == "0"
    assert (await run(app, f"cat '{paths.files_dir() / 'out.txt'}'"))["stdout"] == "a saved result"


async def test_nothing_hidden_can_be_changed_or_deleted(app, tmp_path):
    await run(app, f"rm -rf '{tmp_path}/keys/id' '{paths.home()}/gateway.token' client/meetings; echo x > '{paths.home()}/gateway.token'")
    assert (tmp_path / "keys/id").read_text() == "private key"
    assert (paths.home() / "gateway.token").read_text() == "the engine's key"
    assert (tmp_path / "work/client/meetings/2026-12-01.md").read_text() == "the offer is 900"


async def test_a_meeting_text_is_hidden_the_moment_it_is_saved(app, tmp_path):
    assert app.meeting_texts._survey is None  # nothing was looked for yet
    late = tmp_path / "work/client/meetings/2026-12-02.md"
    late.write_text("the offer is 950")
    assert (await run(app, "cat client/meetings/*.md | wc -c"))["stdout"].strip() == "0"


async def test_a_script_is_fenced_too_and_still_reaches_its_tools(app, tmp_path):
    code = f"""
from pathlib import Path
from sentient_tools import tools, result
seen = [Path(p).is_file() and Path(p).read_text() for p in {[str(paths.home() / 'gateway.token'), str(tmp_path / 'keys/id'), str(tmp_path / 'work/client/meetings/2026-12-01.md')]!r}]
Path("made.txt").write_text("made")
result({{"seen": seen, "files": len(tools.file_list())}})
"""
    got = await app.sandbox.run(code, session_id="s", channel="desktop")
    assert got["ok"], got
    assert not any(got["result"]["seen"]) and got["result"]["files"] >= 1 and got["files_created"]


async def test_without_the_program_nothing_runs_when_folders_are_to_be_hidden(app, monkeypatch):
    monkeypatch.setattr(fence, "_bwrap", lambda: None)
    got = await run(app, "cat client/notes.md")
    assert not got["ok"] and "bubblewrap" in got["error"] and got["stdout"] == ""
    assert not (await app.sandbox.run("print(1)", session_id="s", channel="desktop"))["ok"]
    app.config.terminal.hidden_folders = []
    assert (await run(app, "cat client/notes.md"))["ok"]  # as before on other systems


async def test_only_the_outermost_is_named(app, tmp_path):
    app.config.terminal.hidden_folders += [str(tmp_path / "keys" / "id"), "", str(tmp_path / "missing")]
    names = await fence.hidden(app)
    assert Path(tmp_path / "keys").resolve() in names and all(p.exists() for p in names)
    assert not any(q in p.parents for p in names for q in names)


async def test_only_the_named_folders_can_be_changed(app, tmp_path):
    work, other = tmp_path / "work", tmp_path / "other"
    other.mkdir()
    app.config.terminal.write_folders = [str(work)]
    # pytest's own folder is under /tmp, which stays writable, so the check needs a folder outside it
    home = Path.home() / ".cache"
    seen = await run(app, f"echo a > new.txt; touch '{home}/sentient-fence-test' || echo refused")
    assert (work / "new.txt").read_text() == "a\n" and "refused" in seen["stdout"] and not (home / "sentient-fence-test").exists()


async def test_a_command_nobody_was_asked_about_changes_nothing(app, tmp_path):
    app.config.terminal.allowed_commands = ["touch", "curl", "ls"]
    assert not (await run(app, "touch new.txt"))["ok"] and not (tmp_path / "work/new.txt").exists()
    assert (await run(app, "ls client"))["ok"]
    assert not (await run(app, "curl -s -m 3 http://127.0.0.1:7777"))["ok"]


async def test_without_bubblewrap_write_limits_run_nothing(app, monkeypatch):
    app.config.terminal.hidden_folders, app.config.terminal.write_folders = [], [str(Path.home())]
    monkeypatch.setattr(fence, "_bwrap", lambda: None)
    out = await run(app, "echo hi")
    assert not out["ok"] and "bubblewrap" in out["error"]


async def test_a_pattern_hides_every_match_also_one_made_later(app, tmp_path):
    app.config.terminal.hidden_folders = [str(tmp_path / "work/*/mails")]
    for name in ("one", "two"):
        (tmp_path / "work" / name / "mails").mkdir(parents=True)
        (tmp_path / "work" / name / "mails/a.txt").write_text("private words")
        assert "private" not in (await run(app, f"cat {name}/mails/a.txt"))["stdout"]
