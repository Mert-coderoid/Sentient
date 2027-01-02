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
from sentient.handset import contacts
from sentient.handset.events import Call, Gone, Other, Reach, Showing, Sms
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


# ------------------------------------------------------------------ short messages of the phone's own store
@pytest.fixture
def store_read(app, tell):
    app.config.handset.sms_app = SMS
    app.handset._names = {"700000001": "Eva"}
    return tell


def sms(n: int, text: str, at: datetime, mine: bool = False, number: str = "+49 1700000001", thread: int = 7) -> Sms:
    return Sms(thread, n, number, text, at.timestamp(), mine)


async def history(app, name: str) -> list[tuple[str, bool]]:
    chat = next(c for c in (await app.handset.overview())["chats"] if c["name"] == name)
    return [(m["text"], m["mine"]) for m in await app.handset.chat(chat["id"])]


async def test_a_conversation_is_read_with_the_users_own_part_in_any_order_and_once(app, store_read):
    told = [sms(3, "See you then", T0 - timedelta(days=1), mine=True), sms(1, "Can you come on Friday?", T0 - timedelta(days=3)), sms(2, "At ten", T0 - timedelta(days=2))]
    for one in [*told, *told, sms(9, "Long ago", T0 - timedelta(days=100))]:
        await store_read(one)
    assert await history(app, "Eva") == [("Can you come on Friday?", False), ("At ten", False), ("See you then", True)]
    assert (await app.handset.overview())["chats"][0]["last"]["text"] == "See you then"
    await store_read(sms(4, "Parcel is here", T0, number="Post", thread=8))
    assert await history(app, "Post") == [("Parcel is here", False)]


async def test_a_short_message_and_its_notification_are_one_whichever_comes_first(app, store_read):
    await store_read(note("Eva", "Are you there?", app=SMS))
    await store_read(sms(1, "Are you there?", store_read.now - timedelta(seconds=5)))
    await store_read(sms(2, "Hello?", store_read.now + timedelta(minutes=2)), 2)
    await store_read(note("Eva", said("Are you there?", "Hello?"), app=SMS))
    await store_read(note("Eva", said("Are you there?", "Hello?", "A message of RCS"), app=SMS), 1)
    assert await texts(app, "Eva") == ["Are you there?", "Hello?", "A message of RCS"]
    await store_read(note("Eva", "Are you there?"))  # another app: another conversation
    assert len((await app.handset.overview())["chats"]) == 2


async def test_two_people_with_one_name_stay_two_and_a_new_name_makes_nobody_new(app, store_read):
    await app.handset.named({"700000001": "Eva (0001)", "700000002": "Eva (0002)"})
    other = "0170 0000002"
    await store_read(sms(1, "From the first", T0))
    await store_read(sms(1, "From the second", T0, number=other, thread=8))
    before = {c["name"]: c["id"] for c in (await app.handset.overview())["chats"]}
    assert set(before) == {"Eva (0001)", "Eva (0002)"}
    await app.handset.named({"700000001": "Eva Garden", "700000002": "Eva"})
    await store_read(sms(2, "Still the first", T0 + timedelta(minutes=1), number="0170 0000001", thread=70))  # a new phone counts its conversations anew
    assert {c["name"]: c["id"] for c in (await app.handset.overview())["chats"]} == {"Eva Garden": before["Eva (0001)"], "Eva": before["Eva (0002)"]}
    assert {m["who"] for m in await app.handset.chat(before["Eva (0001)"])} == {"Eva Garden"}


async def test_a_name_two_people_have_leaves_a_notification_open_until_the_store_tells(app, store_read):
    await app.handset.named({"700000001": "Eva (0001)", "700000002": "Eva (0002)"})
    await store_read(sms(1, "Hi from the first", store_read.now - timedelta(hours=1)))
    await store_read(note("Eva", "Who of us is it?", app=SMS, tag="t9"))
    assert await texts(app, "Eva (0001)") == ["Hi from the first"] and await texts(app, "Eva") == ["Who of us is it?"]
    await store_read(sms(1, "Who of us is it?", store_read.now - timedelta(seconds=5), number="+49 1700000002", thread=8))
    assert await texts(app, "Eva (0002)") == ["Who of us is it?"] and await texts(app, "Eva") == []


async def test_a_number_without_a_card_is_one_conversation_however_it_is_written(app, store_read):
    await store_read(note("+49 170 0000009", "Your table is ready", app=SMS))
    await store_read(sms(1, "Your table is ready", store_read.now - timedelta(seconds=5), number="01700000009", thread=9))
    [chat] = (await app.handset.overview())["chats"]
    assert chat["messages"] == 1


async def test_an_answer_about_a_password_goes_also_when_its_notification_was_kept(app, store_read):
    await store_read(sms(1, "What is the password?", store_read.now - timedelta(minutes=3), mine=True))
    await store_read(note("Eva", "moonlight", app=SMS))
    await store_read(sms(2, "moonlight", store_read.now - timedelta(seconds=5)))
    assert "moonlight" not in "\n".join([line async for line in app.handset.store.db.iterdump()])


async def test_old_short_messages_are_kept_but_ask_for_nothing(app, store_read):
    await store_read(sms(1, "Can you send me the plan?", store_read.now - timedelta(days=3)))
    assert await texts(app, "Eva") == ["Can you send me the plan?"] and await app.handset.letters(store_read.now - timedelta(days=14)) == []
    await store_read(sms(2, "And the key, please?", store_read.now + timedelta(minutes=5)), 6)
    [chat] = await app.handset.letters(store_read.now - timedelta(days=14))
    assert [m["text"] for m in chat["messages"]] == ["And the key, please?"]


async def test_who_wrote_is_told_only_where_the_source_tells_it(app, store_read):
    await store_read(sms(1, "Mine", T0 - timedelta(hours=2), mine=True))
    await store_read(sms(2, "Theirs", T0 - timedelta(hours=1)))
    await store_read(note("Ben", "From a messenger"))
    assert await history(app, "Eva") == [("Mine", True), ("Theirs", False)] and await history(app, "Ben") == [("From a messenger", None)]


@pytest.mark.parametrize("order", [(0, 1, 2, 3), (3, 2, 1, 0), (1, 0, 3, 2)])
async def test_an_answer_about_a_password_is_never_kept_whichever_comes_first(app, store_read, order):
    day = T0 - timedelta(days=2)
    talk = [sms(1, "What is the password?", day), sms(2, "sunflower field", day + timedelta(minutes=2), mine=True),
            sms(3, "And the password of the other one?", day + timedelta(hours=5)), sms(4, "moonlight", day + timedelta(hours=5, minutes=1), mine=True)]
    for i in order:
        await store_read(talk[i])
    await store_read(sms(5, "Thank you, that worked", day + timedelta(hours=6)))
    assert await history(app, "Eva") == [("Thank you, that worked", False)]
    dump = "\n".join([line async for line in app.handset.store.db.iterdump()])
    assert not any(w in dump for w in ("sunflower", "moonlight", "password?"))


def test_names_come_from_the_contact_cards(tmp_path):
    for i, card in enumerate(("FN:Eva\nTEL;CELL:+49 170 0000001\n", "FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:J=C3=BCr=\ngen\nTEL;CELL:0170 0000002\n",
                              "FN:Tom\nTEL;CELL:0170 0000003\n", "FN:Tom\nTEL;CELL:0170 0000004\n", "TEL;CELL:0170 0000005\n")):
        (tmp_path / "kdeconnect-abc").mkdir(exist_ok=True)
        (tmp_path / f"kdeconnect-abc/{i}.vcf").write_text(f"BEGIN:VCARD\n{card}END:VCARD\n", encoding="utf-8")
    assert contacts.names("abc", tmp_path) == {"700000001": "Eva", "700000002": "Jürgen", "700000003": "Tom (0003)", "700000004": "Tom (0004)"}


async def test_whether_the_phone_reports_notifications_at_all_is_known(app, tell):
    assert (await app.handset.overview())["notified_at"] is None
    await tell(Other())  # of an app that isn't on the list
    got = await app.handset.overview()
    assert got["notified_at"] and got["heard_at"] is None and got["chats"] == []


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


async def test_only_a_call_the_phone_says_was_answered_settles_a_missed_one(app, tell):
    for number, name in ((1, "Eva"), (2, "Tom"), (3, "Mia")):
        await tell(Call("missed", f"+49170000000{number}", name))
    await tell(Call("ringing", "0170 0000001", "Eva"), 60)
    await tell(Call("talking", "0170 0000001", "Eva"), 0.2)
    await tell(Call("ended", "0170 0000001", "Eva"), 3)
    await tell(Call("ringing", "+491700000002", "Tom"))  # no word of how it went
    await tell(Reach(True), 5)
    await tell(Call("talking", "+491700000003", "Mia"))  # the user calls back: the line is open while it still rings there
    await tell(Call("ended", "+491700000003", "Mia"), 1)
    assert dict((n, s) for n, _, s in await calls(app)) == {"Eva": "spoken", "Tom": None, "Mia": None}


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


async def test_a_name_two_people_have_settles_no_call(app, tell):
    await app.handset.named({"700000001": "Eva (0001)", "700000002": "Eva (0002)"})
    await tell(note("Missed call", "Eva", app=DIALER, chat=False))
    await tell(note("Eva", "Call me when you can"), 5)
    for what in ("ringing", "talking"):
        await tell(Call(what, "+491700000002", "Eva"), 1)
    call = (await app.handset.overview())["calls"][0]
    assert call["wrote_at"] is None and call["settled_as"] is None  # either of them may have called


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
    # find.py searches for the user's own screen and chat; tests/test_find.py holds that nothing else reaches it
    # gateway/trusted.py only wants the name of the paired phone, to send it a sign-in code
    assert asks == {"app.py", "documents/elsewhere.py", "find.py", "gateway/routes/handset.py", "gateway/trusted.py", "handset/service.py", "signals/service.py"}
    # documents/elsewhere.py only wants to know which phone to read files from
    assert ".handset.device" in (pictures := (root / "documents/elsewhere.py").read_text(encoding="utf-8")) and pictures.count(".handset") == 1
    assert ".handset.device" in (door := (root / "gateway/trusted.py").read_text(encoding="utf-8")) and door.count(".handset") == 1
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
