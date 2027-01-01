"""One search over every source, for the user's own screen. All people, projects and mails are made up."""

from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import sentient
from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere, open_source
from sentient.gateway import mcp_token
from sentient.gateway.app import create_app
from sentient.signals import readers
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
    assert found["off"] == ["meeting", "mail", "document"]  # told, not passed over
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
