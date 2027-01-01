"""Meeting texts are found by the user alone: no tool, check-in, prompt or other app gets a word of them."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import sentient
from sentient.app import SentientApp
from sentient.config.schema import ProviderConfig
from sentient.folders.private import Rules
from sentient.gateway import mcp_token
from sentient.gateway.app import create_app
from sentient.meeting_texts.files import Survey, day_in
from sentient.tools.base import ToolContext
from tests.conftest import FakeProvider

SAID = "Eva said the zirconium shelf must hold ninety kilos. We ship it on Friday and Tom calls the carrier about the ramp. " * 3
OTHER = "The invoice layout needs a second address line. Mia asked whether the logo can move to the left side of the page. " * 3
WORD = "zirconium"


@pytest.fixture
def projects(tmp_path) -> Path:
    root = tmp_path / "work"
    for name, text in {
        "acme-shop/docs/meetings/2026-11-13 10-00-00.txt": SAID,
        "acme-shop/docs/meetings/2026-11-13 10-00-00.timestamps.txt": re.sub(r"(\w+ \w+ \w+\.?) ", r"[00:01:02] \1\n", SAID),
        "acme-shop/docs/meetings/2026-11-13-summary.md": f"# Shelf\n\nDecided: the {WORD} shelf ships on Friday.",
        "acme-shop/docs/mails/meeting-invite.txt": "A mail about the next meeting.",
        "acme-shop/docs/manual.md": "How to use the shop.",
        "acme-shop/journal.md": "## 2026-11-14\n\nOrdered the carrier.",
        "birch/meetings/meeting.txt": SAID,
        "birch/meetings/03.12.26-call.txt": OTHER,
        "birch/node_modules/meeting/readme.md": "someone else's package",
    }.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return root


@pytest.fixture
async def app(config, isolated_home, projects):
    config.meeting_texts.enabled = config.worklog.enabled = True
    config.worklog.roots, config.worklog.shared_projects, config.signals.clients = [str(projects)], ["*"], ["Acme"]
    config.folders.prompt_notes = 3
    llm = FakeProvider()
    llm.model_for = lambda role: f"ollama/{role}"
    a = SentientApp(config, llm=llm, db_path=isolated_home / "main.db", enable_background=False)
    await a.start()
    await a.meeting_texts.look()
    await a.meeting_texts.idle()
    yield a
    await a.stop()


def names(found: dict) -> list[str]:
    return [r["name"] for r in found["results"]]


def test_the_day_comes_from_what_is_written_never_from_a_guess():
    assert day_in("2026-04-24-12-16-notes") == "2026-04-24"
    assert day_in("20.05.26-Birch") == "2026-05-20"
    assert day_in("28.04.2026-docs") == "2026-04-28"
    assert [day_in(t) for t in ("8-april-meeting", "2026-12-decisions", "31.02.2026", "version 1.2.3")] == [None] * 4


async def test_it_finds_the_texts_and_drops_what_is_there_twice(app):
    told = await app.meeting_texts.list()
    assert {m["name"]: (m["day"], m["projects"], m["spoken"]) for m in told["meetings"]} == {
        "2026-11-13 10-00-00.txt": ("2026-11-13", ["acme-shop", "birch"], True),
        "2026-11-13-summary.md": ("2026-11-13", ["acme-shop"], False),
        "03.12.26-call.txt": ("2026-12-03", ["birch"], True),
    }
    shelf = next(m for m in told["meetings"] if m["name"] == "2026-11-13 10-00-00.txt")
    assert sorted(Path(c).name for c in shelf["copies"]) == ["2026-11-13 10-00-00.timestamps.txt", "meeting.txt"]
    assert shelf["client"] == "Acme" and told["ready"] == told["pieces"] > 0


async def test_a_question_finds_the_meeting_with_its_day_and_file(app, projects):
    found = await app.meeting_texts.find("who calls the carrier about the ramp")
    first = next(r for r in found["results"] if r["spoken"])
    assert (first["name"], first["day"]) == ("2026-11-13 10-00-00.txt", "2026-11-13")
    assert Path(first["file"]).is_relative_to(projects) and "ramp" in first["passages"][0]["text"]
    assert names(found).count("2026-11-13 10-00-00.txt") == 1 and "meeting.txt" not in names(found)
    assert (await app.meeting_texts.text(first["file"])).startswith("Eva said")


async def test_notes_and_what_was_said_do_not_push_each_other_out(app, projects):
    for n in range(14):
        (projects / f"acme-shop/docs/meetings/2026-10-{n + 1:02}-summary.md").write_text(f"# Carrier and ramp {n}\n\nWho calls the carrier about the ramp.")
    await app.meeting_texts.look()
    await app.meeting_texts.idle()
    found = (await app.meeting_texts.find("who calls the carrier about the ramp"))["results"]
    spoken = [r["name"] for r in found if r["spoken"]]
    assert spoken[0] == "2026-11-13 10-00-00.txt" and [r["spoken"] for r in found] == sorted(r["spoken"] for r in found)
    assert sum(not r["spoken"] for r in found) >= 10


async def test_a_project_in_the_question_narrows_it_and_a_shared_recording_counts_for_both(app):
    found = await app.meeting_texts.find("what did Birch say about the shelf")
    assert found["within"] == ["birch"] and "2026-11-13-summary.md" not in names(found) and "meeting.txt" in names(found)
    assert (await app.meeting_texts.find("what did Birch say about the shelf", everywhere=True))["within"] == []
    assert "03.12.26-call.txt" not in names(await app.meeting_texts.find("invoice layout address", project="acme-shop"))


async def test_only_new_and_changed_files_are_read_again(app, projects):
    asked = []
    embed = app.llm.embed

    async def count(texts, **kw):
        asked.extend(texts)
        return await embed(texts, **kw)

    app.llm.embed = count
    await app.meeting_texts.look()
    await app.meeting_texts.idle()
    assert asked == []
    (projects / "birch/meetings/2026-12-20.txt").write_text("The gate is painted green.", encoding="utf-8")
    (projects / "birch/meetings/03.12.26-call.txt").unlink()
    await app.meeting_texts.look()
    await app.meeting_texts.idle()
    assert len(asked) == 1 and "green" in asked[0]
    assert "03.12.26-call.txt" not in {m["name"] for m in (await app.meeting_texts.list())["meetings"]}


async def test_a_project_folder_that_is_away_loses_nothing(app, projects):
    before = (await app.meeting_texts.list())["pieces"]
    projects.rename(projects.with_name("away"))
    await app.meeting_texts.look()
    await app.meeting_texts.idle()
    assert (await app.meeting_texts.list())["pieces"] == before


# ------------------------------------------------------------------ nothing leaves
async def test_no_path_to_a_model_gives_a_word_of_a_meeting(app, projects):
    """Even with the whole project added as an ordinary folder, which a model may search."""
    for project in ("acme-shop", "birch"):
        await app.folders.add(str(projects / project))
    await app.folders.idle()
    ctx = ToolContext(config=app.config, store=app.store, llm=app.llm, extra={"app": app})
    question = f"{WORD} shelf ninety kilos carrier ramp"
    said = [
        await app.registry.get("folder_search").call(ctx, {"query": question, "everywhere": True}),
        *[await app.registry.get("folder_read").call(ctx, {"path": str(p)}) for p in projects.rglob("*") if "meetings" in p.parts and p.is_file()],
        await app.folders.prompt_pieces(question),
        await app.worklog.related([question]),
        await app.worklog.recent(datetime.now(UTC) - timedelta(days=90)),
    ]
    assert WORD not in str(said) and "ninety kilos" not in str(said)
    dump = "\n".join([line async for line in app.store.db.iterdump()])
    assert WORD not in dump and "carrier" in dump  # the journal is there, the meeting isn't


async def test_an_embedding_model_elsewhere_gets_nothing(app, projects):
    asked = []
    app.config.models.providers["ollama"] = ProviderConfig(api_base="http://models.example:11434")

    async def count(texts, **_):
        asked.extend(texts)

    app.llm.embed = count
    (projects / "birch/meetings/2026-12-21.txt").write_text(f"More about the {WORD} shelf.", encoding="utf-8")
    await app.meeting_texts.look()
    await app.meeting_texts.idle()
    assert "2026-12-21.txt" in names(await app.meeting_texts.find(WORD))  # by its words
    assert asked == [] and (await app.meeting_texts.list())["problem"]


def test_nothing_else_in_the_code_asks_for_meetings():
    """A new reader has to be put here by hand, after thinking about where the text would go."""
    root = Path(sentient.__file__).parent
    asks = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
            if re.search(r"(?<!config)(?<!sentient)\.meeting_texts\b|\"meeting_texts\"|\bmeetings\.db\b|import MeetingTextService", p.read_text(encoding="utf-8"))}
    # find.py searches for the user's own screen and chat; tests/test_find.py holds that nothing else reaches it
    # sandbox/fence.py only wants their paths, to hide them from commands; config/schema.py names their settings
    assert asks == {"app.py", "config/schema.py", "find.py", "gateway/routes/meeting_texts.py", "meeting_texts/service.py", "sandbox/fence.py", "signals/prepare.py",
                    "signals/service.py", "signals/unsaid.py"}
    # unsaid.py only learns which meetings were read, by project and day, for a notice of this computer
    texts = re.findall(r"meeting_texts\.(\w+)", (root / "signals/unsaid.py").read_text(encoding="utf-8"))
    assert texts == ["read_since"]
    # signals has the model on this computer read notes; prepare() is for the user's own notice and command, and behind.py for
    # a chat in which the user asks about such a notice
    asking = {p.relative_to(root).as_posix() for p in root.rglob("*.py") if re.search(r"signals\.prepare import .*\bprepare\b", p.read_text(encoding="utf-8"))}
    assert asking == {"cli.py", "signals/behind.py", "signals/service.py"}
    assert "await texts.files()" in (own := (root / "sandbox/fence.py").read_text(encoding="utf-8")) and own.count("texts.") == 2


async def test_only_the_users_own_screen_may_ask(app):
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"  # what its start would set, without starting twice
    web = TestClient(door)
    key = {"Authorization": "Bearer test-token"}
    other = {"Authorization": f"Bearer {mcp_token.ensure_token()}"}
    ask = {"json": {"query": WORD}}
    assert web.post("/api/meeting-texts/search", headers=key, **ask).status_code == 200
    assert web.post("/api/meeting-texts/search", **ask).status_code == 401
    assert web.post("/api/meeting-texts/search", headers=other, **ask).status_code in (401, 403)
    assert web.post("/api/meeting-texts/text", headers=key, json={"file": "/etc/passwd"}).status_code == 404


async def test_the_index_is_a_file_only_the_user_can_open(app, isolated_home):
    file = app.meeting_texts.app.store.path
    assert file.parent.stat().st_mode & 0o777 == 0o700 and file.stat().st_mode & 0o777 == 0o600


async def test_switched_off_nothing_is_read_and_ordinary_folders_are_as_before(config, isolated_home, projects):
    config.worklog.roots = [str(projects)]
    a = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "main.db", enable_background=False)
    await a.start()
    try:
        assert (await a.meeting_texts.list())["enabled"] is False and not a.meeting_texts.app.store.path.exists()
        await a.folders.add(str(projects / "birch"))
        await a.folders.idle()
        assert "meetings/meeting.txt" in str(await a.folders.search(WORD))
    finally:
        await a.stop()


def test_two_meetings_of_one_day_stay_two(tmp_path):
    for name, text in {"a/meetings/2026-01-05 09-00.txt": SAID, "a/meetings/2026-01-05 15-00.txt": OTHER}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    survey = Survey(Rules(["meetings"], [], []))
    assert survey.look([tmp_path], [], lambda p: "a") and len(survey.meetings) == 2 and not survey.look([tmp_path], [], lambda p: "a")


def test_settings_saved_under_the_old_name_still_keep_meeting_texts_away_from_models():
    from sentient.config.schema import SentientConfig

    old = SentientConfig.model_validate({"meetings": {"enabled": True, "folder_names": ["talks*"], "points_days": 60}})
    assert old.meeting_texts.enabled and old.meeting_texts.folder_names == ["talks*"] and old.meeting_texts.points_days == 60
    new = SentientConfig.model_validate(old.model_dump(mode="json"))
    assert new.meeting_texts == old.meeting_texts


async def test_the_client_of_a_project_is_told_only_by_its_name(app):
    texts, app.config.signals.clients = app.meeting_texts, ["Acme", "Acme Nord", "Mono"]
    assert [texts._client(p) for p in ("acme", "acme-nord", "AcmeConnect", "monorail", "sumono", "")] == ["Acme", "Acme Nord", "Acme", "Mono", None, None]
    app.config.signals.clients = ["Acme West", "Acme Nord"]
    assert texts._client("acme") is None  # either of them
