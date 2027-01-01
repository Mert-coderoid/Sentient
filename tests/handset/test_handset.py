"""What the phone announces is kept once, by conversation, for the user alone; times are simulated, all people made up."""

import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import sentient
from sentient.app import SentientApp
from sentient.gateway import mcp_token
from sentient.gateway.app import create_app
from sentient.handset.events import Call, Gone, Reach, Showing
from sentient.handset.service import HandsetService, fresh
from tests.conftest import FakeProvider

T0 = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
CHAT, SMS, DIALER = "chat.app", "sms.app", "dialer.app"
WORD = "zirconium"


def note(title: str, text: str, tag: str = "t1", app: str = CHAT, chat: bool = True, group: bool = False) -> Showing:
    return Showing(f"0|{app}|1|{tag}|10001", app, title, text, app.split(".")[0], chat, group)


def said(*texts: str) -> str:
    return "<br/>".join(texts)


class Clock:
    """Hands events to the service at a time that only moves on."""

    def __init__(self, service: HandsetService):
        self.service, self.now = service, T0

    async def __call__(self, event, after: float = 0) -> None:
        end = self.now + timedelta(minutes=after)
        while end - self.now > timedelta(minutes=1):  # the sign of life each minute
            self.now += timedelta(minutes=1)
            await self.service.take(Reach(self.service._here), self.now)
        self.now = end
        await self.service.take(event, self.now)


@pytest.fixture
async def app(config, isolated_home):
    config.handset.enabled = True
    config.handset.message_apps, config.handset.call_apps = [CHAT, SMS], [DIALER]
    a = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "main.db", enable_background=False)
    await a.start()
    a.handset._beat = T0  # the clock of these tests starts here
    yield a
    await a.stop()


@pytest.fixture
async def tell(app) -> Clock:
    clock = Clock(app.handset)
    await clock(Reach(True))
    await clock(Reach(True), 5)
    return clock


async def texts(app, name: str) -> list[str]:
    chat = next((c for c in (await app.handset.overview())["chats"] if c["name"] == name), None)
    return [m["text"] for m in await app.handset.chat(chat["id"])] if chat else []


# ------------------------------------------------------------------ messages
async def test_a_changed_notification_adds_only_what_is_new(app, tell):
    await tell(note("Eva", "Hello"))
    await tell(note("Eva", "Hello"), 1)
    await tell(note("Eva (2 messages)", said("Hello", "Are you there?")), 1)
    await tell(note("Eva", said("Are you there?", "Tom &amp; Mia wait")), 1)  # a messenger shows only the last ones
    assert await texts(app, "Eva") == ["Hello", "Are you there?", "Tom & Mia wait"]


async def test_the_same_word_said_twice_is_two_messages_and_a_changed_one_is_added(app, tell):
    await tell(note("Eva", "ok"))
    await tell(note("Eva", said("ok", "ok")), 1)
    await tell(note("Eva", said("ok", "ok, on Friday")), 1)
    assert await texts(app, "Eva") == ["ok", "ok", "ok, on Friday"]
    assert fresh([("a", "1"), ("a", "2")], [("a", "2"), ("a", "3")]) == [1]


async def test_a_notification_shown_again_after_it_was_read_counts_and_a_flicker_does_not(app, tell):
    n = note("Eva", "ok")
    await tell(n)
    await tell(Gone(n.key), 1)
    await tell(n, 0.2)
    assert await texts(app, "Eva") == ["ok"]
    await tell(Gone(n.key), 1)
    await tell(n, 10)
    assert await texts(app, "Eva") == ["ok", "ok"]


async def test_coming_back_or_starting_again_repeats_nothing(app, tell):
    n = note("Eva", said("Hello", "The gate is green"))
    await tell(n)
    await tell(Reach(False), 5)
    await tell(Reach(True), 30)
    await tell(n)
    again = HandsetService(app)  # the program started again
    await again.open(tell.now)
    clock = Clock(again)
    clock.now = tell.now
    await clock(Reach(True))
    await clock(note("Eva", said("Hello", "The gate is green", "And the fence?")))
    assert await texts(app, "Eva") == ["Hello", "The gate is green", "And the fence?"]
    await again.stop()


async def test_conversations_stay_apart_and_a_group_names_who_speaks(app, tell):
    await tell(note("Family", said("<b>Eva</b>\nDinner at six", "Bring bread", "<b>Tom</b>\nFine"), "g1", group=True))
    await tell(note("Eva", "Only for you", "t1"))
    await tell(note("Eva", "Another Eva", "t2"))
    chats = (await app.handset.overview())["chats"]
    assert [(c["name"], c["group"], c["messages"]) for c in chats] == [("Eva", False, 1), ("Eva", False, 1), ("Family", True, 3)]
    assert [m["who"] for m in await app.handset.chat(chats[2]["id"])] == ["Eva", "Eva", "Tom"]


async def test_the_app_speaking_for_itself_and_apps_not_on_the_list_are_nothing(app, tell):
    await tell(note("chat", "Looking for new messages", chat=False))
    await tell(note("Eva", "Hi", app="bank.app"))
    assert (await app.handset.overview())["chats"] == []


async def test_a_secret_is_counted_and_never_written(app, tell):
    await tell(note("Shop", "Your verification code is 482913", app=SMS, chat=False))
    await tell(note("Shop", "Your verification code is 482913", app=SMS, chat=False), 1)
    await tell(note("Eva", said("What is the wifi password?", "kedi")))
    await tell(note("Eva", said("What is the wifi password?", "kedi", "See you on Friday at the office")), 1)
    got = await app.handset.overview()
    assert got["dropped"] == {"code": 1, "password": 2} and await texts(app, "Eva") == ["See you on Friday at the office"]
    dump = "\n".join([line async for line in app.handset.store.db.iterdump()])
    assert "482913" not in dump and "kedi" not in dump


# ------------------------------------------------------------------ calls
async def calls(app) -> list[tuple]:
    return [(c["name"] or c["number"], c["app"], c["settled_as"]) for c in (await app.handset.overview())["calls"]]


async def test_a_call_and_its_notification_are_one_and_two_calls_are_two(app, tell):
    missed = note("Missed call", "Eva", app=DIALER, chat=False)
    await tell(Call("ringing", "+49 170 0000001", "Eva"))
    await tell(Call("missed", "+49 170 0000001", "Eva"), 0.5)
    await tell(missed)
    assert await calls(app) == [("Eva", "", None)]
    await tell(Call("missed", "+49 170 0000001", "Eva"), 1)
    await tell(note("2 missed calls", "Eva", app=DIALER, chat=False))
    assert await calls(app) == [("Eva", "", None)] * 2
    await tell(Gone(missed.key), 5)
    assert all(c["seen_at"] for c in (await app.handset.overview())["calls"])


@pytest.mark.parametrize(("title", "text", "who"), [
    ("Cevapsız arama", "Eva", "Eva"), ("Verpasster Anruf", "Eva", "Eva"), ("Missed call", "+49 170 0000001", "491700000001"),
    ("3 cevapsız çağrı", "", None),
])
async def test_a_missed_call_known_from_its_notification_alone(app, tell, title, text, who):
    await tell(note(title, text, app=DIALER, chat=False))
    assert await calls(app) == ([(who, "", None)] if who else [])


async def test_a_missed_call_of_a_messenger_is_a_call_and_no_message(app, tell):
    await tell(note("Eva", "Cevapsız sesli arama", chat=False))
    assert await calls(app) == [("Eva", CHAT, None)] and await texts(app, "Eva") == []


async def test_calling_again_and_being_answered_settles_it(app, tell):
    await tell(Call("missed", "+491700000001", "Eva"))
    await tell(Call("missed", "+491700000002", "Tom"))
    await tell(Call("ringing", "0170 0000001", "Eva"), 60)
    await tell(Reach(True), 4)
    assert dict((n, s) for n, _, s in await calls(app)) == {"Eva": "spoken", "Tom": None}


async def test_a_call_that_rang_while_the_phone_went_away_settles_nothing(app, tell):
    await tell(Call("missed", "+491700000001", "Eva"))
    await tell(Call("ringing", "+491700000001", "Eva"), 60)
    await tell(Reach(False), 0.5)
    await tell(Reach(True), 10)
    assert await calls(app) == [("Eva", "", None)]


async def test_the_users_word_and_a_later_message_of_the_caller(app, tell):
    await tell(Call("missed", "+491700000001", "Eva"))
    await tell(note("Eva", "Call me when you can"), 5)
    call = (await app.handset.overview())["calls"][0]
    assert call["wrote_at"] and call["settled_as"] is None  # writing isn't being called back
    assert await app.handset.settle(call["id"], "returned") and (await calls(app))[0][2] == "returned"
    assert await app.handset.settle(call["id"], None) and (await calls(app))[0][2] is None
    assert not await app.handset.settle(999, "returned")


# ------------------------------------------------------------------ breaks
async def test_a_break_is_reported_with_what_still_came_and_a_short_one_isnt(app, tell):
    await tell(Reach(False), 5)
    await tell(Reach(True), 0.5)
    assert (await app.handset.overview())["gaps"] == []
    await tell(Reach(False), 5)
    assert [(g["why"], g["till"]) for g in (await app.handset.overview())["gaps"]] == [("away", None)]
    await tell(Reach(True), 45)
    await tell(note("Eva", said("Where are you?", "Hello?")))
    await tell(note("Missed call", "Tom", app=DIALER, chat=False))
    await tell(note("Mia", "Later"), 10)
    gap = (await app.handset.overview())["gaps"][0]
    assert gap["came_later"] == 3 and datetime.fromisoformat(gap["till"]) - datetime.fromisoformat(gap["since"]) == timedelta(minutes=45)
    assert [m["late"] for m in await app.handset.chat((await app.handset.overview())["chats"][0]["id"])] == [False]


async def test_a_silence_of_the_program_is_a_break_too(app, tell):
    later = tell.now + timedelta(hours=7)  # the computer slept
    await app.handset.take(Reach(True), later)
    assert [(g["why"], bool(g["till"])) for g in (await app.handset.overview())["gaps"]] == [("off", True)]


async def test_old_things_are_forgotten(app, tell):
    await tell(note("Eva", "Hello"))
    await tell(Call("missed", "+491700000001", "Eva"))
    await app.handset.take(Reach(True), tell.now + timedelta(days=91))
    got = await app.handset.overview()
    assert got["chats"] == [] and got["calls"] == []


# ------------------------------------------------------------------ nothing leaves
async def test_no_word_reaches_the_main_database_or_a_model(app, tell):
    def never(*_, **__):
        raise AssertionError("a model was asked")

    app.llm.embed = app.llm.complete = app.llm.stream = never
    await tell(note("Eva", f"The {WORD} shelf ships on Friday"))
    await tell(Call("missed", "+491700000001", WORD))
    assert WORD in str(await app.handset.overview())
    assert WORD not in "\n".join([line async for line in app.store.db.iterdump()])
    file = app.handset.store.path
    assert file.parent.stat().st_mode & 0o777 == 0o700 and file.stat().st_mode & 0o777 == 0o600


def test_nothing_else_in_the_code_asks_for_the_phone():
    """A new reader has to be put here by hand, after thinking about where the text would go."""
    root = Path(sentient.__file__).parent
    asks = {p.relative_to(root).as_posix() for p in root.rglob("*.py")
            if re.search(r"(?<!sentient)\.handset\b|\bphone\.db\b|import HandsetService", p.read_text(encoding="utf-8"))}
    # find.py searches for the user's own screen; tests/test_find.py holds that only its route reaches it
    # gateway/trusted.py only wants the name of the paired phone, to send it a sign-in code
    assert asks == {"app.py", "find.py", "gateway/routes/handset.py", "gateway/trusted.py", "handset/service.py", "signals/service.py", "worklog/service.py"}
    assert ".handset.device" in (door := (root / "gateway/trusted.py").read_text(encoding="utf-8")) and door.count(".handset") == 1
    # worklog/service.py only asks whether it is on, to tell a chat that something is kept from it
    assert "config.handset.enabled" in (work := (root / "worklog/service.py").read_text(encoding="utf-8")) and work.count(".handset") == 1
    # signals/service.py hands chats to the model on this computer, as something private, and only when asked to
    assert ".handset.letters" in (duty := (root / "signals/service.py").read_text(encoding="utf-8")) and duty.count(".handset") == 3
    assert duty.count("config.handset.enabled") == 1  # only to say which sources are off
    own = "".join(p.read_text(encoding="utf-8") for p in (root / "handset").glob("*.py"))
    assert not re.search(r"\bllm\b|\bhttpx\b|registry", own)


async def test_only_the_users_own_screen_may_ask(app, tell):
    await tell(Call("missed", "+491700000001", "Eva"))
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"
    web = TestClient(door)
    key, other = {"Authorization": "Bearer test-token"}, {"Authorization": f"Bearer {mcp_token.ensure_token()}"}
    got = web.get("/api/handset", headers=key)
    assert got.status_code == 200 and web.get("/api/handset").status_code == 401 and web.get("/api/handset", headers=other).status_code in (401, 403)
    number = got.json()["calls"][0]["id"]
    assert web.post(f"/api/handset/calls/{number}", headers=key, json={"answer": "no_need"}).status_code == 200
    assert web.post("/api/handset/calls/999", headers=key, json={}).status_code == 404


def test_the_program_starts_where_the_bus_library_is_missing():
    code = "import sys; sys.modules['jeepney'] = None; import sentient.app"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True).returncode == 0


async def test_switched_off_there_is_no_file(config, isolated_home):
    a = SentientApp(config, llm=FakeProvider(), db_path=isolated_home / "main.db", enable_background=False)
    await a.start()
    try:
        assert (await a.handset.overview())["enabled"] is False and not a.handset.store.path.exists()
        assert await a.handset.chat("x") == [] and not await a.handset.settle(1, "returned")
    finally:
        await a.stop()
