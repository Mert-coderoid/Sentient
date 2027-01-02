"""One search over every source, for the user's own screen. All people, projects and mails are made up."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient

import sentient
from sentient import find
from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere, open_source
from sentient.find import Find, Item
from sentient.gateway import mcp_token
from sentient.gateway.app import create_app
from sentient.gateway.routes import find as find_routes
from sentient.signals import readers
from sentient.worklog import readers as wl
from sentient.worklog.readers import Unavailable
from tests.conftest import FakeProvider

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
WORD = "zirconium"


@pytest.fixture
async def app(config, isolated_home, tmp_path):
    for name in ("garden", "secret"):
        (tmp_path / f"work/{name}").mkdir(parents=True)
    (tmp_path / "work/garden/journal.md").write_text(f"## 2026-12-20 Shelves\nThe {WORD} shelves came from Mia.\n\n## 2027-01-02 Labels\nThe {WORD} labels are blue.\n")
    (tmp_path / "work/secret/journal.md").write_text(f"## 2027-01-03 Plan\nThe {WORD} plan is not for anybody else.\n")
    for name in ("garden", "secret"):
        os.utime(tmp_path / f"work/{name}/journal.md", (NOW.timestamp(), NOW.timestamp()))
    (tmp_path / "claude/x").mkdir(parents=True)
    said = [{"uuid": "1", "type": "user", "origin": {"kind": "human"}, "message": {"role": "user", "content": f"make the {WORD} page"}},
            {"uuid": "2", "type": "assistant", "message": {"content": [{"type": "text", "text": "The page is there."}]}}]
    (tmp_path / "claude/x/s1.jsonl").write_text("".join(json.dumps(e | {"timestamp": "2027-01-03T10:00:00Z", "cwd": str(tmp_path / "work/garden")}, separators=(",", ":")) + "\n" for e in said))
    config.assistant.timezone = "UTC"
    config.worklog.enabled, config.worklog.roots, config.worklog.shared_projects = True, [str(tmp_path / "work")], ["garden"]
    config.worklog.claude_code_dir, config.worklog.codex_dir, config.handset.enabled = str(tmp_path / "claude"), "", True
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    for name in ("garden", "secret"):
        await a.folders.add(str(tmp_path / f"work/{name}"))
        await a.folders.idle()
    for key, project, text, private, day in (("a", "garden", f"Send Tom the {WORD} list", 0, "2027-01-01"), ("b", "", f"Ann asks about {WORD}", 1, "2027-01-03")):
        await a.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                              (key, "asked_of_you", "journal", project, "", text, private, 0.5, "m", f"{day}T08:00:00+00:00", day, day))
    await a.handset.store.execute("INSERT INTO phone_chats (id, app, name, is_group) VALUES ('c', 'chat.app', 'Eva', 0)")
    await a.handset.store.execute("INSERT INTO phone_messages (chat, who, text, at, late) VALUES ('c', 'Eva', ?, '2027-01-03T12:00:00+00:00', 0)", (f"is the {WORD} here?",))
    chat = await a.store.create_session(title="Shop")
    await a.store.add_message(chat, "user", f"Where is the {WORD}?")
    yield a
    await a.stop()


def by(found: dict, source: str) -> list[dict]:
    return [i for i in found["results"] if i["source"] == source]


async def test_every_source_is_asked_and_what_stays_here_is_marked(app):
    found = await app.find.search(WORD)
    assert {i["source"] for i in found["results"]} == {"file", "duty", "phone", "session", "chat"} and found["unavailable"] == {}
    assert found["off"] == ["meeting", "mail", "document", "note", "task", "photo"]  # told, not passed over
    private = {(i["source"], i["project"]): i["private"] for i in found["results"]}
    assert private[("file", "garden")] is False and private[("file", "secret")] is True and private[("phone", "")] is True


async def test_days_projects_and_people_narrow_it(app):
    found = await app.find.search(WORD, since="2027-01-02", until="2027-01-02")
    assert [i["title"] for i in by(found, "file")] == ["journal · 2027-01-02 Labels"] and not by(found, "duty") and not by(found, "session")
    found = await app.find.search(WORD, project="Garden", sources=["file", "duty", "phone", "session"])
    assert {i["project"] for i in found["results"]} == {"garden"} and {i["source"] for i in found["results"]} == {"file", "duty", "session"}
    assert {i["source"] for i in (await app.find.search(WORD, person="eva"))["results"]} == {"phone"}


async def test_a_person_alone_brings_the_newest_of_every_source(app):
    for n in range(30):
        await app.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since)"
                                " VALUES (?,'asked_of_you','journal','','Éva',?,0,0.5,'m',?,?,?)", (f"e{n}", f"matter {n}", *[f"2027-01-04T08:{n:02}:00+00:00"] * 3))
    found = (await app.find.search("", person="Eva"))["results"]
    assert {i["source"] for i in found[:2]} == {"duty", "phone"}
    assert [i["text"] for i in found if i["source"] == "duty"][:2] == ["matter 29", "matter 28"]


@pytest.fixture
def work(app, tmp_path, monkeypatch):
    """A note with a scanned picture and a finished to-do, two tasks, and a commit in a shared and in a private project."""
    db = tmp_path / "joplin.sqlite"
    with sqlite3.connect(db) as con:
        con.executescript("CREATE TABLE folders(id, title); CREATE TABLE notes(id, title, body, parent_id, user_updated_time, user_created_time, is_todo, todo_due, todo_completed, deleted_time,"
                          " encryption_applied); CREATE TABLE note_resources(note_id, resource_id, is_associated); CREATE TABLE resources(id, ocr_text, encryption_applied);")
        con.executemany("INSERT INTO folders VALUES(?,?)", [("1", "Garden"), ("2", "Diary")])
        con.executemany("INSERT INTO notes VALUES(?,?,?,?,?,0,?,0,?,0,0)", [("n1", "Receipt", "a scan", "1", 1.7e12, 0, 0), ("n2", f"Order {WORD}", "", "1", 1.7e12, 1, 1.7e12), ("n3", f"{WORD} wish", "", "2", 1.7e12, 0, 0)])
        con.execute("INSERT INTO resources VALUES('r', ?, 0)", (f"{WORD} shovel, password: hunter2secret",))
        con.execute("INSERT INTO note_resources VALUES('n1', 'r', 1)")
    tasks = [{"id": i, "project": p, "task": f"{WORD} {i}", "text": "behind the shed", "stage": "", "state": state, "due": "", "starred": False, "created": "2026-12-01T00:00:00+00:00", "changed": "2026-12-02T00:00:00+00:00"}
             for i, p, state in ((1, "House", "01_in_progress"), (2, "House", "1_done"), (3, "Money", "1_done"))]
    monkeypatch.setattr(wl, "odoo_tasks", lambda *a, **k: (tasks, 0))
    for name in ("garden", "secret"):
        git = ["git", "-C", str(tmp_path / f"work/{name}")]
        for args in (["init", "-q"], ["config", "user.email", "me@example.org"], ["config", "user.name", "Me"], ["add", "."], ["commit", "-q", "-m", f"Build shelves\n\nholds the {WORD} boxes in {name}"]):
            subprocess.run([*git, *args], check=True, capture_output=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", f"Count {WORD}"], check=True, capture_output=True)  # no body
    cfg = app.config.worklog
    cfg.joplin_db, cfg.joplin_notebooks, cfg.odoo_database, cfg.odoo_projects = str(db), ["garden"], "mine", ["House"]
    return app


async def test_notes_tasks_and_commits_are_found_and_opened(work):
    found = await work.find.search(WORD, sources=["note", "task", "commit"])
    assert found["unavailable"] == {} and set(found["searched"]) == {"note", "task", "commit"}
    assert {(i["title"], i["kind"], i["kept"]) for i in by(found, "note")} == {("Receipt", "", False), (f"Order {WORD}", "done", False), (f"{WORD} wish", "", True)}
    assert {(i["title"], i["kind"], i["kept"]) for i in by(found, "task")} == {(f"{WORD} 1", "open", False), (f"{WORD} 2", "done", False), (f"{WORD} 3", "done", True)}
    assert sorted((i["project"], i["title"], i["kept"]) for i in by(found, "commit")) == [
        ("garden", "Build shelves", False), ("garden", f"Count {WORD}", False), ("secret", "Build shelves", True), ("secret", f"Count {WORD}", True)]
    texts = {(i["source"], i["title"]): (await work.find.original(i["open"]))["text"] for i in found["results"]}
    assert "shovel" in texts[("note", "Receipt")] and "hunter2secret" not in texts[("note", "Receipt")] + json.dumps(found)
    assert "behind the shed" in texts[("task", f"{WORD} 2")] and "1_done" in texts[("task", f"{WORD} 2")]
    assert "journal.md" in texts[("commit", "Build shelves")]
    for where in ({"note": "n9"}, {"task": 99}, {"commit": ["garden", "--output=x"]}, {"commit": ["elsewhere", "0123456"]}):
        assert await work.find.original(where) is None


async def test_the_screen_may_ask_for_every_source_there_is(app):
    page = (Path(__file__).parent.parent / "desktop/src/features/find/find.ts").read_text(encoding="utf-8")
    there = set(app.find.sources)
    assert there == set(get_args(find_routes.Source)) == set(re.findall(r"'(\w+)'", page.split("GROUPS: FoundSource[][] =")[1].split("\n")[0]))


async def test_a_chat_gets_no_note_task_or_commit_that_is_kept_back(work):
    got = await find_everywhere.fn(work.agent.tool_context(None, "desktop"), words=WORD, sources=["note", "task", "commit"])
    assert {r["title"] for r in got["results"]} == {"Receipt", f"Order {WORD}", f"{WORD} 1", f"{WORD} 2", "Build shelves", f"Count {WORD}"} and got["kept_back"] == 4
    opened = await open_source.fn(work.agent.tool_context(None, "desktop"), ref=next(r["ref"] for r in got["results"] if r["title"] == "Build shelves"))
    assert WORD in opened["text"]


async def test_a_source_that_cannot_be_read_is_named_and_the_others_answer(app, monkeypatch):
    async def gone(*a, **k):
        raise Unavailable("The sessions aren't there.")

    monkeypatch.setattr(app.worklog, "sessions", gone)
    found = await app.find.search(WORD)
    assert found["unavailable"] == {"session": "The sessions aren't there."} and "session" not in found["searched"] and by(found, "file")


async def test_a_result_opens_its_original_and_nothing_else_does(app, tmp_path):
    found = await app.find.search(WORD)
    texts = {s: (await app.find.original(by(found, s)[0]["open"]))["text"] for s in ("file", "session")}
    assert WORD in texts["file"] and f"user\nmake the {WORD} page" in texts["session"] and "The page is there." in texts["session"]
    (tmp_path / "other.txt").write_text("not indexed")
    for where in ({"file": str(tmp_path / "other.txt")}, {"file": "../../other.txt"}, {"session": "../s1", "place": "claude_code"}, {"session": "s1", "place": "/etc"}, {}):
        assert await app.find.original(where) is None


async def test_news_start_where_the_user_last_looked(app):
    first = await app.find.news(NOW)
    assert first["first"] and {"duty", "phone"} <= {i["source"] for i in first["items"]}
    await app.find.looked(datetime(2027, 1, 2, tzinfo=UTC))
    assert [i["text"] for i in (await app.find.news(NOW))["items"] if i["source"] == "duty"] == [f"Ann asks about {WORD}"]
    await app.store.execute("UPDATE signals SET closed_at = '2027-01-04T08:00:00+00:00' WHERE key = 'a'")
    assert [i["kind"] for i in (await app.find.news(NOW))["items"] if i["source"] == "duty"] == ["closed", "open"]
    await app.find.looked(NOW + timedelta(days=3650))
    assert (await app.find.news(NOW))["items"] == []


async def test_what_came_late_or_while_reading_the_list_stays_new(app, monkeypatch):
    event = "INSERT INTO signal_events(ref, source, project, private, at, text, first_seen, mine, stage, address) VALUES(?, 'mail', 'garden', 0, ?, ?, ?, 0, '', '')"
    listed = await app.find.news(NOW)
    await app.store.execute(event, ("late", (NOW - timedelta(hours=3)).isoformat(), "written before the list, read after it", (NOW + timedelta(seconds=5)).isoformat()))
    await app.find.looked(datetime.fromisoformat(listed["until"]))
    later = await app.find.news(NOW + timedelta(minutes=1))
    assert [i["text"] for i in later["items"] if i["source"] not in ("file", "duty", "phone", "calendar")] == ["written before the list, read after it"] and later["more"] == []
    monkeypatch.setattr("sentient.find.NEWS_EACH", 1)
    await app.store.execute(event, ("two", NOW.isoformat(), "another", (NOW + timedelta(seconds=6)).isoformat()))
    assert (await app.find.news(NOW + timedelta(minutes=1)))["more"] == ["event"]


async def test_each_project_says_where_it_was_left(app):
    [one] = await app.find.left_off(NOW)
    assert (one["project"], one["session"]["text"], one["duties"]) == ("garden", f"make the {WORD} page", [f"Send Tom the {WORD} list"])


async def test_only_the_users_own_window_gets_in(app):
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"
    web = TestClient(door)
    mine, other = {"Authorization": "Bearer test-token"}, {"Authorization": f"Bearer {mcp_token.ensure_token()}"}
    for key in ({}, other):
        assert web.post("/api/find", json={"query": WORD}, headers=key).status_code in (401, 403)
    assert web.post("/api/find/open", json={"open": {"file": "/etc/hostname"}}, headers=mine).status_code == 404
    assert web.post("/api/find/open", json={"open": {"mail": ["a", "b", "c", "d"]}}, headers=mine).status_code in (400, 404)
    root = Path(sentient.__file__).parent
    users = {str(p.relative_to(root)) for p in root.rglob("*.py") if re.search(r"\bsentient\.find\b|\)\.find\.(search|original|news|left_off)|app\.find\b", p.read_text(encoding="utf-8"))}
    assert users == {"app.py", "gateway/routes/find.py", "ask_tools.py"}  # the window and the chat, no check-in
    asked = app.agent.tool_context(None, "mcp")
    assert "error" in await find_everywhere.fn(asked, words=WORD)  # another app is not the user


async def test_the_chat_finds_everything_but_a_project_and_an_event_kept_back(app):
    for i, (title, private) in enumerate(((f"{WORD} delivery", 0), (f"{WORD} at the doctor", 1))):
        await app.store.execute("INSERT INTO signal_meetings(id, start, end, all_day, title, private, people, mark, first_seen) VALUES(?,?,?,0,?,?,'[]','1','2026')",
                                (str(i), "2027-01-05T08:00:00+00:00", "2027-01-05T09:00:00+00:00", title, private))
    for key, source, private in (("o", "odoo", 1), ("w", "browser", 0), ("m", "mail", 1)):  # a private task, a visited page, a mail
        await app.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since)"
                                " VALUES (?,'asked_of_you',?,'','',?,?,0.5,'m','2027-01-03','2027-01-03','2027-01-03')", (key, source, f"{WORD} from {source}", private))
    found = await find_everywhere.fn(app.agent.tool_context(None, "desktop"), words=WORD)
    assert {r["source"] for r in found["results"]} == {"file", "duty", "phone", "session", "chat", "calendar"}
    assert "from mail" in str(found) and "from odoo" not in str(found) and "from browser" not in str(found)
    assert found["kept_back"] >= 4 and "doctor" not in str(found) and "anybody else" not in str(found) and "secret" not in str(found)
    journal = next(r for r in found["results"] if r["source"] == "file")
    opened = await open_source.fn(app.agent.tool_context(None, "desktop"), ref=journal["ref"], near="labels")
    assert "labels are blue" in opened["text"]
    assert "error" in await open_source.fn(app.agent.tool_context(None, "desktop"), ref="file-00000000")


class Server:
    """An IMAP server with one folder; it answers a search by the words and days asked for."""

    def __init__(self, mails: dict[int, tuple[str, str]]):
        self.mails, self.searches = mails, []

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" INBOX']

    def select(self, name, readonly):
        assert readonly
        return "OK", [str(len(self.mails)).encode()]

    def response(self, name):
        return name, [b"7"]

    def logout(self):
        pass

    def uid(self, what, *args):
        if what == "search":
            self.searches.append(args)
            days = {args[i]: datetime.strptime(args[i + 1], "%d-%b-%Y").replace(tzinfo=UTC).date().isoformat() for i in range(len(args) - 1) if args[i] in ("SINCE", "BEFORE")}
            words = [args[i + 1].decode().strip('"') for i in range(len(args) - 1) if args[i] == "TEXT"]
            return "OK", [b" ".join(str(n).encode() for n, (day, text) in self.mails.items()
                                    if days.get("SINCE", "") <= day < days["BEFORE"] and all(w in text for w in words))]
        out = []
        for n in args[0].split(","):
            day, text = self.mails[int(n)]
            when = datetime.fromisoformat(day).strftime("%a, %d %b %Y 10:00:00 +0000")
            out.append((f"1 (UID {n} BODY".encode(), f"From: Mia <mia@shop.example>\r\nTo: me@x.example\r\nSubject: No {n}\r\nDate: {when}\r\nMessage-ID: <{n}@x>\r\n\r\n{text}".encode()))
        return "OK", out


@contextmanager
def served(monkeypatch, mails):
    server = Server(mails)
    monkeypatch.setattr(readers.Mailbox, "_open", lambda self: (server, "me@x.example"))
    yield readers.Mailbox("", "me"), server


def test_mail_is_looked_for_in_the_last_months_first(monkeypatch):
    today = datetime.now(UTC).date()
    mails = {n: ((today - timedelta(days=d)).isoformat(), f"the {WORD} boxes") for n, d in ((1, 900), (2, 30), (3, 1), (4, 0))}
    with served(monkeypatch, mails) as (box, server):
        assert [m["subject"] for m in box.find([WORD], most=2)] == ["No 4", "No 3"] and len(server.searches) == 1
        server.searches.clear()
        assert [m["subject"] for m in box.find([WORD])] == ["No 4", "No 3", "No 2", "No 1"] and len(server.searches) == 3  # no day twice
        last_week = (today - timedelta(days=7)).isoformat()
        assert [m["subject"] for m in box.find([WORD], since=last_week)] == ["No 4", "No 3"]
        assert [m["subject"] for m in box.find([WORD], until=last_week)] == ["No 2", "No 1"]
        assert box.find(['"'], most=2) == []


def test_a_big_mailbox_is_read_in_pieces_and_every_connection_is_closed(monkeypatch):
    monkeypatch.setattr(readers, "FIND_PIECE", 2)
    today, opened = datetime.now(UTC).date().isoformat(), []

    class Part(Server):
        out = 0

        def uid(self, what, *args):
            if what == "search":  # only the mails whose place was asked for
                low, high = args[2].split(":")
                places = range(int(low), len(self.mails) + 1 if high == "*" else int(high) + 1)
                whole, self.mails = self.mails, {n: m for i, (n, m) in enumerate(self.mails.items(), 1) if i in places}
                try:
                    return super().uid(what, *args)
                finally:
                    self.mails = whole
            return super().uid(what, *args)

        def logout(self):
            self.out += 1

    def one(self):
        opened.append(Part({n: (today, WORD) for n in range(1, 8)}))
        return opened[-1], "me@x.example"

    monkeypatch.setattr(readers.Mailbox, "_open", one)
    assert sorted(m["subject"] for m in readers.Mailbox("", "me").find([WORD])) == [f"No {n}" for n in range(1, 8)]
    assert 1 <= len(opened) <= readers.FIND_BOXES and [s.out for s in opened] == [1] * len(opened)


async def test_a_result_without_the_words_is_marked_as_only_close_in_meaning(app, monkeypatch):
    real = app.folders._search

    async def nearest(query, **more):  # search by meaning answers with something for every question
        return await real(WORD, **more)

    monkeypatch.setattr(app.folders, "_search", nearest)
    found = await app.find.search("qqxzz")
    assert by(found, "file") and all(i["near"] for i in found["results"])
    found = await app.find.search(f"qqxzz {WORD}")
    assert by(found, "file") and not any(i["near"] for i in found["results"])


def meaning(monkeypatch, app, groups: list[tuple[str, ...]]):
    """Texts that hold a word of the same group mean the same; everything else is far from all of them."""
    async def embed(texts, *, model=None):
        return [[1.0 if any(w in t.lower() for w in g) else 0.0 for g in groups] + [0.1] for t in texts]

    monkeypatch.setattr(app.llm, "embed", embed)
    monkeypatch.setattr("sentient.llm.locality.runs_here", lambda *a: True)


async def test_duties_events_notes_and_tasks_are_found_by_meaning_in_another_language(work, monkeypatch):
    from sentient.memory.vectors import pack

    meaning(monkeypatch, work, [("shovel", "schaufel"), ("shelves", "regal"), ("list", "liste")])
    await work.store.execute("UPDATE signals SET vector = ? WHERE key = 'a'", (pack((await work.llm.embed(["list"]))[0]),))
    await work.store.execute("INSERT INTO signal_events (ref, source, project, private, at, text, stage, address, mine, vector, first_seen) VALUES ('git:1', 'git', 'garden', 0, '2027-01-02T00:00:00+00:00', 'Build shelves', '', '', 1, ?, '2027-01-02')",
                             (pack((await work.llm.embed(["shelves"]))[0]),))
    assert [i["text"] for i in by(await work.find.search("Liste"), "duty")] == [f"Send Tom the {WORD} list"]
    assert [i["near"] for i in by(await work.find.search("Regal"), "event")] == [True]
    assert by(await work.find.search("Schaufel"), "note") == []  # not learned yet
    assert await work.find.learn() == 0
    [note] = by(await work.find.search("Schaufel"), "note")
    assert note["title"] == "Receipt" and "hunter2secret" not in note["text"]


async def test_only_new_notes_are_learned_and_gone_ones_are_forgotten(work, monkeypatch, tmp_path):
    meaning(monkeypatch, work, [("shovel",)])
    await work.find.learn()
    asked, embed = [], work.llm.embed
    monkeypatch.setattr(work.llm, "embed", lambda texts, model=None: (asked.extend(texts), embed(texts))[1])
    kept = len(await work.store.fetchall("SELECT hash FROM find_meanings"))
    await work.find.learn()
    assert asked == []
    with sqlite3.connect(tmp_path / "joplin.sqlite") as con:
        con.execute("DELETE FROM notes WHERE id = 'n3'")
        con.execute("UPDATE notes SET body = 'a new scan' WHERE id = 'n1'")
    await work.find.learn()
    assert len(asked) == 1 and len(await work.store.fetchall("SELECT hash FROM find_meanings")) == kept - 1
    (tmp_path / "joplin.sqlite").unlink()
    await work.find.learn()  # a source that can't be read has lost nothing
    assert len(await work.store.fetchall("SELECT hash FROM find_meanings")) == kept - 1


async def test_other_wordings_find_what_the_first_does_not_and_slow_sources_are_read_once(work, monkeypatch):
    read = []
    sessions = work.worklog.sessions
    monkeypatch.setattr(work.worklog, "sessions", lambda *a, **k: (read.append(1), sessions(*a, **k))[1])
    found = await work.find.search("Zirkonium", also=[WORD, "zirkonyum"])
    assert by(found, "task") and by(found, "session") and by(found, "commit") and by(found, "duty") and read == [1]
    assert not any(i["near"] for i in by(found, "duty"))
    assert found["searched"].count("duty") == 1


async def test_the_same_words_from_two_sources_are_one_proof(work):
    text = f"Count the {WORD} boxes that stand behind the long wall of the shed"
    for ref in ("git:1", "journal:1"):
        await work.store.execute("INSERT INTO signal_events (ref, source, project, private, at, text, stage, address, mine, first_seen) VALUES (?, ?, 'garden', 0, '2027-01-02T00:00:00+00:00', ?, '', '', 1, '2027-01-02')",
                                 (ref, ref.split(":")[0], text))
    assert len([i for i in (await work.find.search(f"{WORD} boxes wall"))["results"] if text in i["text"]]) == 1


async def test_people_papers_and_days_with_the_same_words_stay_apart(work):
    same = f"Please think of the {WORD} meeting on Tuesday at ten in the big room"
    for n, who in (("1", "Ann"), ("2", "Tom")):
        await work.handset.store.execute("INSERT INTO phone_chats (id, app, name, is_group) VALUES (?, 'chat.app', ?, 0)", (n, who))
        await work.handset.store.execute("INSERT INTO phone_messages (chat, who, text, at, late) VALUES (?, ?, ?, '2027-01-03T12:00:00+00:00', 0)", (n, who, same))
        await work.store.execute("INSERT INTO signals (key, kind, source, project, person, text, private, value, mark, first_seen, last_seen, since) VALUES (?, 'asked_of_you', 'mail', '', ?, ?, 0, 0.5, 'm', '2027-01-01', '2027-01-01', '2027-01-01')", (f"d{n}", who, same))
        await work.store.execute("INSERT INTO signal_meetings (id, start, end, all_day, title, private, people, mark, first_seen) VALUES (?, ?, ?, 0, ?, 0, '', '', '')", (n, f"2027-01-0{n}T09:00:00+00:00", f"2027-01-0{n}T10:00:00+00:00", f"{WORD} weekly"))
    found = await work.find.search(f"{WORD} meeting Tuesday")
    assert {i["person"] for i in by(found, "phone") if same in i["text"]} == {"Ann", "Tom"}
    told = {(i["person"], s["id"]) for i in by(found, "phone") for s in i["same_in"]}
    assert told == {("Ann", "d1"), ("Tom", "d2")}  # what each of them asks for repeats their own message, never the other's
    assert {i["id"] for i in by(found, "calendar")} == {"1", "2"}
    again = await work.find.search(f"{WORD} meeting Tuesday", also=[f"{WORD} weekly room", f"{WORD} Dienstag"])
    ids = [(i["source"], i["id"]) for i in again["results"]]
    assert len(ids) == len(set(ids)) and all(i for _, i in ids)  # one record found by several wordings is one result


def test_papers_that_begin_alike_stay_two_and_an_event_joins_its_own_commit_only():
    def once(*items):
        return [(i.id, i.same_in) for _, _, i in Find._once([(1.0 - n / 10, "", i) for n, i in enumerate(items)], {(i.source, i.id): i.text for i in items})]

    head = "General terms and conditions of Nordfunk Ltd " * 5
    assert len(once(*(Item("document", "", "scan", head + x, open={"document": x}, id=x) for x in "ab"))) == 2
    event = Item("event", "git", "", "Fix the label", project="garden", id="commit:1234567890ab")
    commits = [Item("commit", "", "", "Fix the label", project="garden", open={"commit": ["garden", sha]}, id=f"garden@{sha}") for sha in ("7654321", "1234567")]
    assert once(event, *commits) == [("garden@1234567", [{"source": "event", "id": "commit:1234567890ab"}]), ("garden@7654321", [])]
    said = "A sentence that is long enough to be no chance at all"
    assert len(once(Item("phone", "", "", said, person="Ann", id="1"), Item("duty", "", "", said, person="Tom", id="1"))) == 2
    assert len(once(Item("phone", "", "", said, person="Ann", id="1"), Item("duty", "", "", said, person="Ann", id="1"))) == 1


async def test_without_other_wordings_the_model_on_this_computer_gives_them(work, monkeypatch):
    asked = []

    async def translate(client, url, text, language):
        asked.append(language)
        if language == "German":
            raise find.NotJudged("the same words")
        return WORD

    monkeypatch.setattr(find, "translate", translate)
    cfg = work.config.signals
    assert not by(await work.find.search("zirkonyum", local=True), "duty") and asked == []  # switched off
    cfg.translator_url, cfg.search_languages, work.config.assistant.language = "http://127.0.0.1:1", ["tr", "de", "en"], "tr"
    for _ in range(2):
        assert by(await work.find.search("zirkonyum", local=True), "duty")
    assert asked == ["Turkish", "German", "English"]  # each question once
    await work.find.search("zirkonyum", also=["something"], local=True)
    told = await find_everywhere.fn(work.agent.tool_context(None, "desktop"), words="zirkonyum", sources=["duty"])
    assert told["results"]  # the chat asks for it by itself
    await work.find.search("4711 22", local=True)
    cfg.translator_url = "http://somewhere.example:1"
    assert (await work.find.search("raflar", local=True))["unavailable"] == {} and asked == ["Turkish", "German", "English"]  # never off this computer


def test_one_mail_search_asks_for_every_wording(monkeypatch):
    today = datetime.now(UTC).date().isoformat()
    with served(monkeypatch, {1: (today, WORD)}) as (box, server):
        box.find(["blue", "box"], most=1, others=[["kutu"], ["blau", "kiste"]])
    asked = " ".join(a.decode() if isinstance(a, bytes) else str(a) for a in server.searches[0])
    assert asked.endswith('OR (TEXT "blue" TEXT "box") OR (TEXT "kutu") (TEXT "blau" TEXT "kiste")'), asked


async def test_news_hold_no_secret(app):
    await app.store.execute("UPDATE signals SET text = 'the password: hunter2secret is new', first_seen = '2027-01-03T08:00:00+00:00' WHERE key = 'a'")
    assert "hunter2secret" not in json.dumps((await app.find.news(NOW))["items"])
