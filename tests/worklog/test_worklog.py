"""Recent work: what is read, what is kept back, and that a source that can't be read is never "nothing"."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sentient.app import SentientApp
from sentient.folders.service import FolderError
from sentient.tools.base import ToolContext
from sentient.worklog import readers
from sentient.worklog.tools import work_recent
from tests.conftest import FakeProvider

NOW = datetime.now(UTC).replace(microsecond=0)
FAKE_KEY = "sk-ant-usr-" + "Ab1" * 12  # made up


def git(folder: Path, *args: str, email: str = "me@example.com") -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_AUTHOR_NAME": "x",
           "GIT_COMMITTER_NAME": "x", "GIT_AUTHOR_EMAIL": email, "GIT_COMMITTER_EMAIL": email}
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, env=env)


def repo(root: Path, name: str, *subjects: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    git(folder, "init", "-q")
    git(folder, "config", "user.email", "me@example.com")
    for s in subjects:
        git(folder, "commit", "-q", "--allow-empty", "-m", s)
    return folder


def said(kind: str, text: str, cwd: Path, at: datetime = NOW, **extra) -> dict:
    message = {"content": text} if kind == "user" else {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn"}
    origin = {"origin": {"kind": "human"}} if kind == "user" else {}
    return {"type": kind, "timestamp": at.isoformat().replace("+00:00", "Z"), "cwd": str(cwd), "message": message, **origin, **extra}


def transcript(home: Path, name: str, *entries: dict) -> Path:
    path = home / "p" / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries), encoding="utf-8")
    return path


@pytest.fixture
def root(tmp_path) -> Path:
    (tmp_path / "work").mkdir()
    return tmp_path / "work"


@pytest.fixture
def projects(root) -> readers.Projects:
    return readers.Projects([str(root)], ["garden", "blog-*"], ["Globex"])


@pytest.fixture
async def app(config, root, tmp_path, monkeypatch):
    w = config.worklog
    w.enabled, w.roots, w.shared_projects, w.private_words = True, [str(root)], ["garden", "blog-*"], ["Globex"]
    w.claude_code_dir, w.herdr = str(tmp_path / "claude"), False
    (tmp_path / "claude").mkdir()
    a = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await a.start()
    yield a
    await a.stop()


def test_only_own_commits_of_shared_projects_are_named(root, projects):
    garden = repo(root, "garden", "plan the beds", "call Globex back")
    git(garden, "commit", "-q", "--allow-empty", "-m", "someone else's work", email="other@example.com")
    repo(root, "acme-shop", "secret launch")
    repo(root, "empty")
    items, held, failed = readers.commits(projects, NOW - timedelta(hours=1), 10)
    assert [(c["project"], c["subject"]) for c in items] == [("garden", "plan the beds")]
    assert (held, failed) == (2, 0)
    assert readers.commits(projects, NOW + timedelta(hours=1), 10) == ([], 0, 0)


def test_a_rebased_commit_is_listed_once(root, projects):
    garden = repo(root, "garden", "start")
    git(garden, "checkout", "-q", "-b", "old")
    git(garden, "commit", "-q", "--allow-empty", "-m", "same work")
    git(garden, "checkout", "-q", "-b", "new", "HEAD~1")
    git(garden, "commit", "-q", "--allow-empty", "-m", "between")
    git(garden, "cherry-pick", "--allow-empty", "old")  # as a rebase does: a new commit that keeps the time it was written
    items, _, _ = readers.commits(projects, NOW - timedelta(hours=1), 10)
    assert sorted(c["subject"] for c in items) == ["between", "same work", "start"]
    assert len(readers.commits_about(projects, ["same"], None, 10)) == 1


def test_two_commits_with_the_same_subject_are_two(root, projects):
    garden = repo(root, "garden", "start")
    for day in ("01", "02"):
        git(garden, "commit", "-q", "--allow-empty", "-m", "fix the label", f"--date=2027-01-{day}T00:00:00Z")
    assert [c["subject"] for c in readers.commits(projects, NOW - timedelta(hours=1), 10)[0]].count("fix the label") == 2
    assert len(readers.commits_about(projects, ["label"], None, 10)) == 2


def test_a_broken_repository_is_reported_not_empty(root, projects):
    broken = repo(root, "garden", "one")
    (broken / ".git/HEAD").write_text("nonsense")
    assert readers.commits(projects, NOW - timedelta(hours=1), 10) == ([], 0, 1)


def test_sessions_give_the_last_exchange_without_secrets(root, projects, tmp_path):
    home = tmp_path / "claude"
    transcript(home, "s1", said("user", "old question", root / "garden"),
               said("assistant", "Which bed first?", root / "garden/sub"),
               said("user", f"the north one, key: {FAKE_KEY}, mail bob@example.com", root / "garden", NOW + timedelta(seconds=5)),
               {**said("user", "injected", root / "garden", NOW + timedelta(seconds=9)), "origin": {"kind": "peer"}},
               said("assistant", "from a subagent", root / "garden", isSidechain=True))
    transcript(home, "s2", said("user", "work for a customer", root / "acme-shop"))
    transcript(home, "s3", said("assistant", "Globex answered", root / "garden"))
    transcript(home, "s4", said("user", "somewhere else", tmp_path))
    items, held = readers.sessions(projects, str(home), NOW - timedelta(hours=1), 10)
    assert held == 3 and [s["session"] for s in items] == ["s1"]
    s = items[0]
    assert (s["project"], s["last_speaker"], s["claude_said"]) == ("garden", "user", "Which bed first?")
    assert s["user_said"].startswith("the north one") and FAKE_KEY not in s["user_said"] and "bob@" not in s["user_said"]


def test_a_private_word_outside_the_kept_part_still_holds_the_session_back(root, projects, tmp_path):
    transcript(tmp_path / "claude", "s", said("user", "a " * 900 + "Globex" + " b" * 900, root / "garden"))
    assert readers.sessions(projects, str(tmp_path / "claude"), NOW - timedelta(hours=1), 10) == ([], 1)


def test_only_the_end_of_a_long_transcript_is_read(root, projects, tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "TAIL_BYTES", 600)
    transcript(tmp_path / "claude", "s", said("user", "first " * 200, root / "garden"), said("assistant", "done", root / "garden"))
    items, _ = readers.sessions(projects, str(tmp_path / "claude"), NOW - timedelta(hours=1), 10)
    assert items[0]["claude_said"] == "done" and items[0]["user_said"] == ""


def test_old_sessions_touched_today_are_left_out(root, projects, tmp_path):
    transcript(tmp_path / "claude", "s", said("user", "long ago", root / "garden", NOW - timedelta(days=9)))
    assert readers.sessions(projects, str(tmp_path / "claude"), NOW - timedelta(hours=1), 10) == ([], 0)


def test_herdr_agents(root, projects, monkeypatch):
    listed = [{"cwd": str(root / "garden"), "agent": "claude", "agent_status": "blocked", "terminal_title_stripped": "Beds",
               "agent_session": {"value": "s1"}},
              {"cwd": str(root / "garden"), "terminal_title_stripped": "Globex offer"},
              {"cwd": str(root / "acme-shop"), "terminal_title_stripped": "x"}]
    monkeypatch.setattr(readers, "_run", lambda args, timeout: json.dumps({"result": {"agents": listed}}))
    assert readers.agents(projects) == (
        [{"project": "garden", "agent": "claude", "state": "blocked", "title": "Beds", "session": "s1"}], 2)
    monkeypatch.setattr(readers, "_run", lambda args, timeout: "not json")
    with pytest.raises(readers.Unavailable):
        readers.agents(projects)


def joplin_db(path: Path, *notes: tuple) -> str:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE folders (id TEXT, title TEXT)")
    con.execute("CREATE TABLE notes (title TEXT, body TEXT, user_updated_time INT, parent_id TEXT, deleted_time INT, encryption_applied INT DEFAULT 0, id TEXT,"
                " is_todo INT DEFAULT 0, todo_due INT DEFAULT 0, todo_completed INT DEFAULT 0, user_created_time INT DEFAULT 0)")
    con.execute("CREATE TABLE note_resources (note_id TEXT, resource_id TEXT, is_associated INT)")
    con.execute("CREATE TABLE resources (id TEXT, ocr_text TEXT, encryption_applied INT)")
    con.executemany("INSERT INTO folders VALUES (?, ?)", [("h", "Home"), ("c", "Acme")])
    con.executemany("INSERT INTO notes (title, body, user_updated_time, parent_id, deleted_time) VALUES (?, ?, ?, ?, ?)", notes)
    con.execute("UPDATE notes SET id = 'n' || rowid")
    con.commit()
    con.close()
    return str(path)


def test_joplin_names_only_open_notebooks(tmp_path, projects):
    now, old = int(NOW.timestamp() * 1000), int((NOW - timedelta(days=9)).timestamp() * 1000)
    db = joplin_db(tmp_path / "j.sqlite", ("Paint", "blue, password: x1y2", now, "h", 0), ("Offer", "for Globex", now, "h", 0),
                   ("Launch", "x", now, "c", 0), ("Old", "x", old, "h", 0), ("Gone", "x", now, "h", now))
    items, held = readers.joplin(projects, db, ["home"], NOW - timedelta(hours=1), 5)
    assert [(n["notebook"], n["title"]) for n in items] == [("Home", "Paint")] and "x1y2" not in items[0]["text"] and held == 2
    with pytest.raises(readers.Unavailable):
        readers.joplin(projects, str(tmp_path / "none.sqlite"), ["home"], NOW, 5)
    assert not (tmp_path / "none.sqlite").exists()


def test_joplin_tells_a_finished_todo_from_an_open_one_and_lends_its_own_ocr(tmp_path, projects):
    now = int(NOW.timestamp() * 1000)
    db = joplin_db(tmp_path / "j.sqlite", ("Seeds", "", now, "h", 0), ("Fence", "", now, "h", 0), ("Receipt", "see picture", now, "h", 0))
    with sqlite3.connect(db) as con:
        con.execute("UPDATE notes SET is_todo = 1, todo_due = ?", (now + 86_400_000,))
        con.execute("UPDATE notes SET todo_completed = ? WHERE title = 'Fence'", (now,))
        con.execute("UPDATE notes SET is_todo = 0, todo_due = 0 WHERE title = 'Receipt'")
        con.execute("INSERT INTO resources VALUES ('r', 'Shovel 12.50', 0), ('x', 'not in this note any more', 0)")
        con.execute("INSERT INTO note_resources VALUES ('n3', 'r', 1), ('n3', 'x', 0)")
    items = {n["title"]: n for n in readers.joplin(projects, db, ["home"], NOW - timedelta(hours=1), 5)[0]}
    assert (items["Seeds"]["todo"], items["Seeds"]["due"]) == ("open", (NOW + timedelta(days=1)).astimezone().date().isoformat()) and items["Fence"]["todo"] == "done"
    assert "todo" not in items["Receipt"]
    [receipt] = [n for n in readers.joplin_notes(db, NOW - timedelta(hours=1)) if n.title == "Receipt"]
    assert receipt.pictures == "Shovel 12.50" and receipt.id == "n3"


def test_odoo_tasks(projects, monkeypatch):
    seen = {}
    rows = [{"id": 7, "name": "Buy lime", "text": "<p>for the beds</p>", "project": {"en_US": "House"}, "stage": {"en_US": "Now"},
             "state": "01_in_progress", "due": "2026-12-31", "at": NOW.timestamp(), "created": 0, "starred": False},
            {"id": 8, "name": "Tax", "text": "", "project": {"en_US": "Money"}, "stage": None, "state": None, "due": None, "at": 0, "created": 0, "starred": None},
            {"id": 9, "name": "Call", "text": "Globex", "project": {"en_US": "House"}, "stage": None, "state": None, "due": None, "at": 0, "created": 0, "starred": None}]

    def run(args, timeout, **env):
        seen.update(env, sql=args[-1])
        return "\n".join(map(json.dumps, rows))

    monkeypatch.setattr(readers, "_run", run)
    items, held = readers.odoo_tasks(projects, "mine", ["house"], NOW, 3, 5)
    assert [(t["id"], t["task"], t["text"], t["due"]) for t in items] == [(7, "Buy lime", "for the beds", "2026-12-31")] and held == 2
    assert "read_only=on" in seen["PGOPTIONS"] and "{" not in seen["sql"]


def test_a_missing_program_or_folder_is_unavailable(tmp_path, projects):
    with pytest.raises(readers.Unavailable):
        readers._run(["no-such-program-here"], 1)
    with pytest.raises(readers.Unavailable):
        readers.sessions(projects, str(tmp_path / "nowhere"), NOW, 5)
    with pytest.raises(readers.Unavailable):
        readers.commits(readers.Projects([str(tmp_path / "nowhere")], ["*"], []), NOW, 5)


@pytest.mark.parametrize("text", [
    "password: hunter2x", "şifre `e32JKx`", "Passwort lautet: Abc123", "API KEY: " + FAKE_KEY, "call +49 170 1234567",
    "DE89 3704 0044 0532 0130 00", "postgres://bob:pw1@db.example/x", "ssh 10.20.30.40", "Musterstraße 12", "dein Code: 482913",
])
def test_private_details_are_hidden(text):
    assert readers._HIDDEN in readers.clean(text, 200) or "hidden]" in readers.clean(text, 200)


@pytest.mark.parametrize("text", ["meeting on 2026-12-30 at 14:00", "due 31.12.2026", "fix(core): retry 3 times", "1954 pieces"])
def test_ordinary_text_stays(text):
    assert readers.clean(text, 200) == text


async def _note(app, folder: Path, heading: str, text: str, clipped: str | None = None) -> None:
    fid = folder.name
    await app.store.execute("INSERT OR IGNORE INTO folders (id, path, name, added_at) VALUES (?, ?, ?, '')", (fid, str(folder), fid))
    row = await app.store.fetchone("SELECT id FROM folder_files WHERE folder_id = ?", (fid,))
    if row is None:
        await app.store.execute("INSERT INTO folder_files (folder_id, rel, size, mtime_ns, clipped) VALUES (?, 'journal.md', 1, ?, ?)",
                                (fid, int(NOW.timestamp() * 1e9), clipped))
        row = await app.store.fetchone("SELECT id FROM folder_files WHERE folder_id = ?", (fid,))
    await app.store.execute("INSERT INTO folder_chunks (file_id, folder_id, ord, heading, text) VALUES (?, ?, 0, ?, ?)",
                            (row["id"], fid, heading, text))


async def test_dated_notes_of_that_day_on(app, root):
    today = NOW.astimezone().date().isoformat()
    await _note(app, root / "garden", f"Journal > {today} Beds", "Dug the first one.")
    await _note(app, root / "garden", f"Journal > {today} Beds", "And the second.")
    await _note(app, root / "garden", "Journal > 2020-01-01 Old", "x")
    await _note(app, root / "garden", f"Journal > {today} Offer", "Harmless start.")
    await _note(app, root / "garden", f"Journal > {today} Offer", "Globex pays.")
    await _note(app, root / "acme-shop", f"Journal > {today} Launch", "x")
    await _note(app, root / "blog-a", f"{today} Clip", "a web page", clipped="https://example.com")
    found = await app.worklog.recent(NOW)
    assert [(n["project"], n["heading"], n["text"]) for n in found["notes"]] == [("garden", f"{today} Beds", "Dug the first one.")]
    assert found["held_back"] == {"notes": 2}


async def test_nothing_private_leaves_in_any_field(app, root, tmp_path):
    repo(root, "acme-shop", "acme launch plan")
    transcript(tmp_path / "claude", "s", said("user", "acme prices", root / "acme-shop"))
    await _note(app, root / "acme-shop", f"{NOW.date().isoformat()} acme", "acme")
    found = await app.worklog.recent(NOW - timedelta(hours=1))
    assert "acme" not in json.dumps(found) and found["held_back"] == {"commits": 1, "sessions": 1, "notes": 1}


async def test_a_busy_day_is_cut_to_size_oldest_first(app, root, tmp_path):
    for i in range(12):
        at = NOW - timedelta(minutes=i)
        transcript(tmp_path / "claude", f"s{i}", said("user", "ş" * 900, root / "garden", at), said("assistant", "ü" * 900, root / "garden", at))
    repo(root, "garden", "plan the beds")
    app.config.worklog.max_chars = 4000
    found = await app.worklog.recent(NOW - timedelta(hours=1))
    kept = [s["session"] for s in found["sessions"]]
    assert kept == [f"s{i}" for i in range(len(kept))] and 0 < len(kept) < 12
    assert found["left_out"] == 12 - len(kept) and len(found["commits"]) == 1
    assert len(json.dumps(found, ensure_ascii=False)) < 4600


async def test_the_tool(app, root):
    repo(root, "garden", "plan")
    repo(root, "blog-a", "post")
    ctx = ToolContext(config=app.config, store=app.store, llm=app.llm, extra={"app": app})
    assert len((await work_recent.call(ctx, {"days": 1}))["commits"]) == 2
    assert [c["project"] for c in (await work_recent.call(ctx, {"project": "Garden"}))["commits"]] == ["garden"]
    app.config.worklog.enabled = False
    assert "error" in await work_recent.call(ctx, {})


async def test_off_by_default_and_hidden(config):
    assert config.worklog.enabled is False
    a = SentientApp(config, llm=FakeProvider(), enable_background=False)
    await a.start()
    try:
        assert a.registry.is_hidden("worklog")
        a.config.worklog.enabled = True
        a.save_config()
        assert not a.registry.is_hidden("worklog")
    finally:
        await a.stop()


# ---------------------------------------------------------------- the timed check-in
async def test_check_in_sees_new_work_once(app, root, monkeypatch):
    pro, llm = app.proactivity, app.llm
    app.config.proactivity.quiet_hours = ""
    llm.replies = ["NO_REPLY"] * 5
    await pro.heartbeat(NOW, only_new=True)
    assert llm.text_calls == []  # nothing happened: no model
    garden = repo(root, "garden", "plan the beds")
    await _note(app, garden, f"{NOW.date().isoformat()} Beds", "Dug.")
    await pro.heartbeat(NOW + timedelta(minutes=1), only_new=True)
    assert len(llm.text_calls) == 1
    sent = json.dumps(llm.text_calls[0], default=str)
    assert "plan the beds" in sent and "Dug." in sent and "recent_work is a log" in sent
    await pro.heartbeat(NOW + timedelta(minutes=2), only_new=True)  # the note is still from today, but was seen
    assert len(llm.text_calls) == 1
    # a commit older than the last check stays out; one after it comes in, without the note seen before
    monkeypatch.setenv("GIT_COMMITTER_DATE", NOW.isoformat())
    git(garden, "commit", "-q", "--allow-empty", "-m", "water them")
    await pro.heartbeat(NOW + timedelta(minutes=2), only_new=True)
    assert len(llm.text_calls) == 1
    monkeypatch.setenv("GIT_COMMITTER_DATE", (NOW + timedelta(minutes=3)).isoformat())
    git(garden, "commit", "-q", "--allow-empty", "-m", "harvest")
    await pro.heartbeat(NOW + timedelta(minutes=4), only_new=True)
    assert len(llm.text_calls) == 2
    sent = json.dumps(llm.text_calls[1], default=str)
    assert "harvest" in sent and "Dug." not in sent


async def _index(app, folder: Path, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "journal.md").write_text(text, encoding="utf-8")
    await app.folders.add(str(folder))
    await app.folders.idle()


async def test_check_in_brings_matching_older_notes_along(app, root):
    app.config.proactivity.quiet_hours, app.config.worklog.related_similarity = "", 0.3
    await _index(app, root / "garden", "# Journal\n\n## 2020-05-01 Beds\n\nThe north beds need lime before spring.\n\n"
                 "## 2020-05-02 Offer\n\nGlobex wants the north beds too.\n")
    await _index(app, root / "acme-shop", "# Journal\n\n## 2020-05-03 Acme\n\nThe north beds of acme.\n")
    git(root / "garden", "init", "-q")
    git(root / "garden", "config", "user.email", "me@example.com")
    git(root / "garden", "commit", "-q", "--allow-empty", "-m", "prepare the north beds for spring")
    app.llm.replies = ["NO_REPLY"]
    await app.proactivity.heartbeat(NOW + timedelta(minutes=1), only_new=True)
    [call] = app.llm.text_calls  # the search is local: still one model call
    sent = call["messages"][1]["content"]
    found = json.loads(sent)["related_memory"]
    assert [(r["project"], r["day"], r["heading"]) for r in found] == [("garden", "2020-05-01", "2020-05-01 Beds")]
    assert "Globex" not in sent and "acme" not in sent.lower()


async def test_a_match_has_to_stand_out(app, root, monkeypatch):
    app.config.worklog.related_similarity = 0.5

    def pieces(*sims):
        found = [{"file": str(root / "garden/j.md"), "heading": f"2020-05-{i + 1:02d}", "text": f"t{i}", "similarity": s} for i, s in enumerate(sims)]

        async def search(query, **k):
            return {"results": found}, True
        monkeypatch.setattr(app.folders, "_search", search)

    pieces(0.59, *[0.55] * 8)  # everything is a little alike
    assert await app.worklog.related(["q"]) == []
    pieces(0.59, *[0.45] * 8)
    assert [r["similarity"] for r in await app.worklog.related(["q"])] == [0.59]
    pieces(0.49, *[0.30] * 8)  # stands out, but isn't close
    assert await app.worklog.related(["q"]) == []
    pieces(0.59)  # nothing to compare with: it has to be clearly close
    assert await app.worklog.related(["q"]) == []
    pieces(0.61)
    assert len(await app.worklog.related(["q"])) == 1


async def test_related_leaves_out_what_the_work_already_holds_and_weak_matches(app, root):
    await _index(app, root / "garden", "# Journal\n\n## 2020-05-01 Beds\n\nThe north beds need lime.\n")
    app.config.worklog.related_similarity = 0.2
    assert len(await app.worklog.related(["north beds lime"])) == 1
    assert await app.worklog.related(["north beds lime"], {"notes": [{"project": "garden", "heading": "2020-05-01 Beds"}]}) == []
    app.config.worklog.related_similarity = 1.0
    assert await app.worklog.related(["something else entirely"]) == []


async def test_a_failed_model_call_keeps_the_work_for_the_next_check(app, root, monkeypatch):
    app.config.proactivity.quiet_hours = ""
    repo(root, "garden", "plan the beds")

    async def refuse(*a, **k):
        raise RuntimeError("limit")

    monkeypatch.setattr(app.llm, "complete_text", refuse)
    await app.proactivity.heartbeat(NOW + timedelta(minutes=1), only_new=True)
    work, _ = await app.proactivity._recent_work(NOW + timedelta(minutes=2))
    assert [c["subject"] for c in work["commits"]] == ["plan the beds"]


async def test_held_back_or_unreadable_work_alone_calls_no_model(app, root, tmp_path):
    app.config.proactivity.quiet_hours = ""
    app.config.worklog.claude_code_dir = str(tmp_path / "nowhere")
    repo(root, "acme-shop", "secret launch")
    await app.proactivity.heartbeat(NOW + timedelta(minutes=1), only_new=True)
    assert app.llm.text_calls == []


async def test_turned_off_reads_nothing(app, monkeypatch):
    app.config.worklog.enabled = False
    monkeypatch.setattr(app.worklog, "recent", None)
    assert await app.proactivity._recent_work(NOW) == (None, set())


# ---------------------------------------------------------------- secrets and mails inside the user's own words
@pytest.mark.parametrize("text", [
    "Open it as `ann@example.com` / `green-Horse!`", "admin: Kx7Qp2LmZ9wTa4 works", "the key is Zz9-stored-value here",
    "Pay to DE89 3704 0044 0532 0130 00", "şifre: Horse7", "login code 482913",
])
def test_secrets_are_hidden(text, tmp_path):
    (tmp_path / "shop.env").write_text("SHOP_URL=https://shop.example\nexport SHOP_PASSWORD='Zz9-stored-value'\n")
    assert readers.learn_secrets([str(tmp_path / "*.env")]) == 1
    try:
        out = readers.clean(text, 500)
        assert "[hidden]" in out or "hidden" in out.lower()
        for secret in ("green-Horse!", "Kx7Qp2LmZ9wTa4", "Zz9-stored-value", "3704", "Horse7", "482913"):
            assert secret not in out
    finally:
        readers.learn_secrets([])


def test_a_secret_file_that_cannot_be_read_stops_everything(tmp_path):
    (tmp_path / "shop.env").write_text("SHOP_PASSWORD=Zz9-stored-value\n")
    folder = tmp_path / "folder.env"
    folder.mkdir()  # reading it fails, whoever runs the test
    for pattern in ("*.env", "gone.env", "gone/*.env"):
        with pytest.raises(readers.Unavailable):
            readers.learn_secrets([str(tmp_path / pattern)])


def test_a_mail_inside_a_note_stays_out():
    draft = "Here is the draft:\nHallo Ann,\ndie Rechnung ist falsch.\nViele Grüße\nBob\nShall I change it?"
    out = readers.clean(draft, 500)
    assert "Rechnung" not in out and "Shall I change it?" in out
    quoted = "She answered.\nVon: Ann\nAn: Bob\nBetreff: Offer\nThe price is too high."
    assert "price" not in readers.clean(quoted, 500)
    plain = "Fixed the invoice for sale_order_line in v19.0.1, commit 4f2a9c1b, S24Ultra"
    assert readers.clean(plain, 500) == plain


async def test_note_tools_hide_secrets_of_projects(app, root):
    folder = root / "garden"
    folder.mkdir(parents=True, exist_ok=True)
    text = "## Beds\npassword: Horse7x\nDug."
    assert "Horse7x" not in app.worklog.hide(str(folder / "journal.md"), text)
    assert app.worklog.hide("/somewhere/else.md", text) == text


def test_one_project_under_many_names(root):
    for name in ("garden", "addons_garden", "Blue-Shed", "blue-shed-old", "a-b", "a_b", "secret"):
        (root / name / "sub").mkdir(parents=True)
    p = readers.Projects([str(root)], ["garden", "addons_*", "blue-shed"], [], {"garden": ["addons_garden*", "gardn", "secret"]})
    assert {n: p.named(n) for n in ("garden", "addons_garden_docs", "GARDN", "blueshed", "BLUE SHED", "ab", "unknown", "")} == {
        "garden": "garden", "addons_garden_docs": "garden", "GARDN": "garden", "blueshed": "Blue-Shed", "BLUE SHED": "Blue-Shed",
        "ab": "ab", "unknown": "unknown", "": ""}  # two folders could be "ab": nothing is joined on a guess
    assert p.of(root / "addons_garden" / "sub") == "garden"
    assert p.of(root / "secret") == "secret" and not p.is_shared(p.of(root / "secret"))  # a private folder gets no shared name
    assert p.look_alikes() == [("blue-shed-old", "Blue-Shed")]


def test_journals_are_found_whatever_their_case_and_place(root, projects):
    for path in ("garden/JOURNAL.md", "blog-a/app/Journal.md", "blog-a/app/node_modules/x/journal.md", "blog-b/a/b/c/journal.md", "blog-b/.old/journal.md",
                 "blog-b/journal.txt", "journal.md"):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x")
    assert [(name, str(p.relative_to(root))) for name, p in projects.files(["journal.md"])] == [
        ("blog-a", "blog-a/app/Journal.md"), ("garden", "garden/JOURNAL.md")]


def test_a_mail_pasted_with_its_formatting_is_hidden():
    pasted = '<font color="#1f">From: Ann</font><br>\n<div>To: Mia</div>\n<p>the secret offer</p>'
    assert "offer" not in readers.hide(pasted) and readers.hide("use <name> here") == "use <name> here"


# ---------------------------------------------------------------- where a chat is told to look
def test_projects_named_in_a_text(root):
    for name in ("Birdhouse", "ABC-Garage-Gmbh", "garden", "Acorn"):
        (root / name).mkdir()
    p = readers.Projects([str(root)], ["*"], [], {"ABC-Garage-Gmbh": ["ABC"]})
    assert p.mentioned("Birdhousede en son nerede kaldık?") == ["Birdhouse"]
    assert p.mentioned("was ist bei ABC Garage GmbH offen") == ["ABC-Garage-Gmbh"]
    assert p.mentioned("ABC'de durum ne, and the garden?") == ["ABC-Garage-Gmbh", "garden"]
    assert p.mentioned("a gardenparty, the abcgarden too") == []


async def test_the_overview_names_shared_projects_only(app, root, tmp_path):
    repo(root, "garden", "plan the beds")
    repo(root, "acme-shop", "secret launch")
    transcript(tmp_path / "claude", "s1", said("user", "hello", root / "blog-one"))
    (root / "blog-one").mkdir()
    app.config.signals.clients = ["Blog"]
    text = await app.worklog.overview()
    lines = [line for line in text.splitlines() if line.startswith("- 20") or line.startswith("- earlier")]
    named = {name for line in lines for name in line.split(": ", 1)[1].split(", ")}
    assert named == {"garden", "blog-one*"} and "(* for a client)" in text
    assert "acme" not in text and "work_recent" in text
    app.config.worklog.enabled = False
    assert await app.worklog.overview() == ""


async def test_the_overview_is_read_once_and_never_breaks_a_chat(app, root, monkeypatch):
    repo(root, "garden", "one")
    calls = []
    real = readers.last_worked
    monkeypatch.setattr(readers, "last_worked", lambda *a: calls.append(1) or real(*a))
    await app.worklog.overview()
    await app.worklog.overview()
    assert len(calls) == 1

    async def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(app.worklog, "overview", broken)
    assert await app.agent._work_overview() == ""


async def test_a_chat_that_may_use_memory_reads_the_overview(app, root):
    repo(root, "garden", "plan the beds")
    app.config.chat.incognito_uses_memory = False
    for incognito, there in ((False, True), (True, False)):
        sid = await app.store.create_session(channel="desktop", incognito=incognito)
        async for _ in app.agent.run_turn(sid, "who am I?", channel="desktop"):
            pass
        assert ("Where to look things up about the user" in str(app.llm.calls[-1]["messages"][0]["content"])) is there


# ---------------------------------------------------------------- what Claude Code wrote down about a project
def notes_of(home, folder, **files: str):
    at = home / ".claude" / "projects" / readers._flat(folder) / "memory"
    at.mkdir(parents=True)
    for name, text in files.items():
        (at / f"{name}.md").write_text(text)
    return at


def test_a_note_of_claude_code_belongs_to_the_project_it_was_written_in(root, tmp_path):
    for name in ("garden", "garden-shop", "acme-shop"):
        (root / name).mkdir()
    p = readers.Projects([str(root)], ["garden*"], [], {})
    assert p.of(notes_of(tmp_path, root / "garden") / "a.md") == "garden"
    assert p.of(notes_of(tmp_path, root / "garden-shop" / "addons") / "a.md") == "garden-shop"
    assert p.of(notes_of(tmp_path, tmp_path / "elsewhere") / "a.md") == ""
    assert readers.coding_notes(root / "garden" / "memory" / "a.md") == ""


async def test_notes_of_claude_code_are_found_with_their_project_and_without_secrets(app, root, tmp_path):
    for name in ("garden", "acme-shop"):
        (root / name).mkdir()
    key = "sk-ant-api03-" + "a1B2" * 12
    mine = notes_of(tmp_path, root / "garden", beds=f"# Beds\nPlant the tulips in October, never in spring. Key: {key}")
    kept = notes_of(tmp_path, root / "acme-shop", launch="# Launch\nsecret launch")
    await app.folders.add(str(mine))
    with pytest.raises(FolderError, match="shared projects"):
        await app.folders.add(str(kept))
    await app.folders.idle()
    ctx = ToolContext(store=app.store, config=app.config, llm=app.llm, extra={"app": app})
    found = (await app.registry.get("folder_search").fn(ctx, query="tulips October"))["results"]
    assert found[0]["folder"] == "Claude notes (garden)" and "tulips" in found[0]["text"]
    assert key not in str(found)
