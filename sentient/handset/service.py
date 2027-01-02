"""Messages and calls the user's phone announces, for the user's own screen only.

They live in a database file of their own, like meeting texts and for the same reason: whatever hands text to a model reads
the main database and cannot reach this one. This package calls no model and has no tool. A message is sifted before it
is written (``sift``). Nothing is sent to the phone."""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import re
from collections import Counter, OrderedDict
from collections.abc import Collection
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from sentient import paths
from sentient.handset import contacts, linked, sift
from sentient.handset.contacts import digits as _digits
from sentient.handset.events import (
    WHATSAPP,
    Call,
    Gone,
    NoPhone,
    Other,
    Reach,
    Shared,
    Showing,
    Sms,
)
from sentient.services import Service
from sentient.store.db import Store
from sentient.worklog import readers

log = logging.getLogger(__name__)

BEAT_S = 60
SILENT = timedelta(minutes=3)      # no sign of life for so long: this program or the computer was off or asleep
SHORT = timedelta(minutes=1)       # a break this short is not worth a word
CATCHING_UP = timedelta(minutes=1)  # what shows up right after the phone came back was there before
RINGS = timedelta(minutes=2)       # a line that opens this soon after the ringing is that call, answered
SAME_SMS = timedelta(minutes=10)   # a short message and its notification
SAME_CALL = timedelta(minutes=3)   # the call and its notification
SAME_CALL_LATE = timedelta(days=1)
STILL_OPEN = timedelta(days=14)
CLEARED = timedelta(minutes=1)     # taken away and shown again this soon is the same notification
ANSWERED_WITHIN = timedelta(hours=1)  # a short message this soon after one about a password may be the password
SMS_FROM = "handset.sms_from"  # when the phone's own store was first read
WHATSAPP_FROM = "handset.whatsapp_from"
LINKED = "handset.whatsapp"  # yes, or why it ended
LETTER_MESSAGES = 30
TAIL = 30                          # messenger notifications hold at most the last 25 messages
RETRY_S = 30

_COUNT = re.compile(r"\s*\((?:\d+|\d+ [^()]{1,30})\)\s*$")  # "Family (3 messages)"
_MISSED = re.compile(r"cevapsız[^\n:]*(?:arama|çağrı)\w*|missed (?:(?:voice|video|group|phone) )*calls?|verpasste[rs]?[^\n:]*anrufe?|entgangene[rs]? anrufe?",
                     re.IGNORECASE)
_SENDER = re.compile(r"^<b>(.*?)</b>\n", re.DOTALL)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def messages(note: Showing) -> list[tuple[str, str]]:
    """``(who, text)`` of each message a notification shows, oldest first. KDE Connect joins them into one text and names a
    sender only where it changes."""
    if not note.chat:
        return [(note.title, note.text)] if note.text.strip() else []
    who, out = "" if note.group else _COUNT.sub("", note.title), []
    for piece in note.text.split("<br/>"):
        if m := _SENDER.match(piece):
            who, piece = html.unescape(m[1]), piece[m.end():]
        if piece.strip():
            out.append((who, html.unescape(piece)))
    return out


def chat_id(note: Showing) -> str:
    """The same conversation keeps its id. Android's tag keeps two people with one name apart, and the name keeps two people
    apart whose app gives every notification the same tag."""
    tag = note.key.split("|", 3)[3].rsplit("|", 1)[0]
    return hashlib.sha256(f"{note.app}\n{tag}\n{_COUNT.sub('', note.title).casefold()}".encode()).hexdigest()[:24]


def fresh(before: list[tuple[str, str]], now: list[tuple[str, str]]) -> list[int]:
    """Which of the messages showing now weren't there before."""
    steps = SequenceMatcher(None, before, now, autojunk=False).get_opcodes()
    return [i for what, _, _, start, end in steps if what in ("insert", "replace") for i in range(start, end)]


def is_number(text: str) -> bool:
    return len(_digits(text)) >= 5 and not re.search(r"[^\W\d_]", text)


def address_of(number: str) -> str:
    """What stays the same about the other side, whatever they are called in the contacts and however the number is written. The
    phone's own number for the conversation would start anew on the next phone and then mean somebody else."""
    return _digits(number)[-contacts.ENDS:] if is_number(number) else " ".join(sift.plain(number).split()).casefold()


def same_person(a: dict, b: dict, shared: Collection[str] = ()) -> bool:
    """By the end of the number, because one call says +49 170 and the next 0170; by name only when a number is missing and
    nobody else has that name (``shared``)."""
    if a["number"] and b["number"]:
        return a["number"][-contacts.ENDS:] == b["number"][-contacts.ENDS:]
    return bool(a["name"]) and a["name"].casefold() == b["name"].casefold() and a["name"].casefold() not in shared


class HandsetService(Service):
    name = "handset"

    def __init__(self, app: Any):
        super().__init__(app)
        self.store = Store(paths.home() / "private" / "phone.db")
        self._open = False
        self._here = False
        self._since = datetime.min.replace(tzinfo=UTC)  # when the phone came into reach
        self._beat = datetime.min.replace(tzinfo=UTC)
        self._shown: dict[str, list[tuple[str, str]]] = {}  # what each notification held when last seen: kept words only
        self._cleared: dict[str, datetime] = {}
        self._sifted: OrderedDict[bytes, None] = OrderedDict()  # so that a dropped message is counted once
        self._rings: dict[str, tuple[datetime, dict]] = {}
        self.problem: str | None = None
        self.heard_at: str | None = None
        self._names: dict[str, str] = {}  # end of the number -> name
        self.whatsapp = linked.Linked(self.take, lambda: asyncio.to_thread(readers.learn_secrets, self.app.config.worklog.secret_files))

    @property
    def cfg(self) -> Any:
        return self.app.config.handset

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if not self.cfg.enabled:
            return
        await self.open()
        if self.app.enable_background:
            self._loops.append(asyncio.create_task(self._run(), name="handset:listen"))
            if self.cfg.whatsapp and await self.store.get_meta(LINKED) == "yes":
                self._listen_to_whatsapp(linked=True, days=self.cfg.keep_days)

    async def open(self, now: datetime | None = None) -> None:
        now, file = now or datetime.now(UTC), self.store.path
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        file.parent.chmod(0o700)
        file.touch(mode=0o600)
        await self.store.open()
        await self.store.db.execute("PRAGMA secure_delete = ON")  # what is taken out again leaves no trace in the file
        await self.store.db.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
        await self.store.ensure_column("phone_messages", "mine", "INTEGER NOT NULL DEFAULT 0")
        await self.store.ensure_column("phone_chats", "address", "TEXT NOT NULL DEFAULT ''")
        await self.store.ensure_column("phone_messages", "sms", "INTEGER NOT NULL DEFAULT 0")  # 1: from the phone's own store, so its time is the real one
        self._open = True
        if (last := await self.store.get_meta("handset.beat")) is None:
            await self._sign(now)  # the very first time: nothing was missed before
            return
        self._beat = datetime.fromisoformat(last)
        await self.beat(now)

    async def stop(self) -> None:
        await self.whatsapp.stop()
        await super().stop()
        if self._open:
            self._open = False
            await self.store.close()

    async def _run(self) -> None:
        while True:
            try:
                from jeepney.io.asyncio import (
                    open_dbus_router,  # Linux only, so never when the program starts
                )

                from sentient.handset.bus import Phone

                readers.learn_secrets(self.app.config.worklog.secret_files)  # without them nobody would notice what gets through
                async with open_dbus_router() as router:
                    device = self.cfg.device or await Phone.only_one(router)
                    phone = Phone(router, device, [*self.cfg.message_apps, *self.cfg.call_apps], self.cfg.keep_days if self.cfg.sms_app else 0)
                    await self.named(await asyncio.to_thread(contacts.names, device))
                    async with aclosing(phone.listen()) as events:
                        async for event in events:
                            self.problem = None
                            await self.take(event)
            except (NoPhone, readers.Unavailable) as exc:
                self.problem = str(exc)
            except Exception as exc:
                self.problem = "KDE Connect can't be reached."
                log.warning("the phone can't be heard: %s", type(exc).__name__)  # never its words
            await self.take(Reach(False))
            await asyncio.sleep(RETRY_S)

    # ------------------------------------------------------------------ WhatsApp's linked device
    def _listen_to_whatsapp(self, linked: bool, days: int) -> None:
        self.whatsapp.start(linked, days, self._whatsapp_ended, self._whatsapp_joined)

    async def _whatsapp_joined(self) -> None:
        await self.store.set_meta(LINKED, "yes")

    async def _whatsapp_ended(self, why: str) -> None:
        """Nothing is tried again by itself after that, not even by the next start."""
        await self.store.set_meta(LINKED, why)

    async def link_whatsapp(self, earlier: bool) -> None:
        if not (self._open and self.cfg.whatsapp and linked.available()):
            raise LookupError("Reading WhatsApp isn't switched on.")
        if self.whatsapp.state == "off":
            again = await self.store.get_meta(LINKED) not in (None, "logged_out", "expired") and linked.folder().exists()
            self._listen_to_whatsapp(linked=again, days=self.cfg.keep_days if earlier or again else 0)

    async def unlink_whatsapp(self) -> None:
        await self.whatsapp.unlink()
        await self.store.execute("DELETE FROM meta WHERE key = ?", (LINKED,))

    # ------------------------------------------------------------------ what comes in
    async def take(self, event: Showing | Gone | Call | Reach | Shared | Sms | Other, now: datetime | None = None) -> None:
        now = now or datetime.now(UTC)
        if now - self._beat >= timedelta(seconds=BEAT_S):
            await self.beat(now)
        if isinstance(event, Reach):
            await self._reach(event.here, now)
        elif isinstance(event, Sms):
            await self._sms(event, now)
        elif isinstance(event, Shared):
            if (url := urlsplit(event.url)).scheme == "file":
                self._sent = asyncio.create_task(self.app.documents.sent_from_phone(unquote(url.path)), name="handset:sent")  # reading takes longer than the next ring
        elif isinstance(event, Gone):
            self._cleared[event.key] = now
            await self.store.execute("UPDATE phone_calls SET seen_at = ? WHERE note = ? AND seen_at IS NULL", (_iso(now), event.key))
        elif isinstance(event, Call):
            await self._call(event, now)
        else:
            await self.store.set_meta("handset.notification", _iso(now))  # the phone lets KDE Connect read them
            await self._notification(event, now)

    async def _notification(self, event: Showing | Other, now: datetime) -> None:
        if isinstance(event, Showing) and event.app in {*self.cfg.call_apps, *self.cfg.message_apps}:
            self.heard_at = _iso(now)
            if not event.chat and (m := _MISSED.search(f"{event.title}\n{event.text}")):
                await self._missed_note(event, m[0], now)
            elif event.app == WHATSAPP and self.cfg.whatsapp and (event.group or self.whatsapp.listening):
                pass  # the linked device tells it with the real time, and groups aren't read
            elif event.app in self.cfg.message_apps:
                await self._note(event, now)

    async def beat(self, now: datetime) -> None:
        """A sign of life. A long pause since the last one means nothing was listening."""
        if now - self._beat > SILENT:
            if not await self._gap():
                await self.store.execute("INSERT INTO phone_gaps (since, till, why) VALUES (?, ?, 'off')", (_iso(self._beat), _iso(now)))
            self._rings.clear()
            self._since = now
        await self._sign(now)
        self._rings = {key: ring for key, ring in self._rings.items() if now - ring[0] <= RINGS}
        limit = _iso(now - timedelta(days=self.cfg.keep_days))
        for sql in ("DELETE FROM phone_messages WHERE at < ?", "DELETE FROM phone_calls WHERE at < ?", "DELETE FROM phone_gaps WHERE till < ?",
                    "DELETE FROM phone_sms WHERE at < ?", "DELETE FROM phone_dropped WHERE day < ?"):
            await self.store.execute(sql, (limit,))
        await self.store.execute("DELETE FROM phone_chats WHERE id NOT IN (SELECT chat FROM phone_messages) AND COALESCE(password_at, '') < ?", (limit,))

    async def _sign(self, now: datetime) -> None:
        self._beat = now
        await self.store.set_meta("handset.beat", _iso(now))

    async def _gap(self) -> dict | None:
        row = await self.store.fetchone("SELECT * FROM phone_gaps WHERE till IS NULL")
        return dict(row) if row else None

    async def _reach(self, here: bool, now: datetime) -> None:
        gap = await self._gap()
        if here and not self._here:
            self._since = now
        if here and gap:
            if now - datetime.fromisoformat(gap["since"]) < SHORT:
                await self.store.execute("DELETE FROM phone_gaps WHERE id = ?", (gap["id"],))
            else:
                await self.store.execute("UPDATE phone_gaps SET till = ? WHERE id = ?", (_iso(now), gap["id"]))
        elif not here and not gap:
            await self.store.execute("INSERT INTO phone_gaps (since, why) VALUES (?, 'away')", (_iso(now),))
            self._rings.clear()  # whether it was answered can't be known any more
        self._here = here

    def _late(self, now: datetime) -> bool:
        return now - self._since < CATCHING_UP

    async def _note(self, note: Showing, now: datetime) -> None:
        """Keep what is new in a conversation's notification."""
        title = _COUNT.sub("", sift.plain(note.title)).strip()
        if not title or title.casefold() == note.app_name.strip().casefold():
            return  # the app speaks for itself: "looking for new messages"
        late, known = self._late(now), self._shown.get(note.key)
        chat = await self._sms_chat(title, note) if note.app == self.cfg.sms_app and not note.group else chat_id(note)
        row = await self.store.fetchone("SELECT password_at FROM phone_chats WHERE id = ?", (chat,))
        asked = bool(row and row["password_at"] and now - datetime.fromisoformat(row["password_at"]) < ANSWERED_WITHIN)
        kept: list[tuple[str, str]] = []
        password = False
        for who, text in messages(note):
            why = sift.why_not(f"{title}\n{who}", text, after_password=asked or password)
            password = sift.tells_password(text)
            if why:
                await self._drop(note.key, text, why, now)
            else:
                kept.append((readers.clean(who, 120), sift.keep(text)))
        cleared = self._cleared.pop(note.key, None)
        if known is None and late:  # it may have been here before this program started
            rows = await self.store.fetchall("SELECT who, text FROM phone_messages WHERE chat = ? ORDER BY at DESC, id DESC LIMIT ?", (chat, TAIL))
            known = [(r["who"], r["text"]) for r in reversed(rows)]
        elif cleared and now - cleared > CLEARED and not late:
            known = None
        self._shown[note.key] = kept
        new = [kept[i] for i in fresh(known or [], kept)]
        if not new and not password:
            return
        await self.store.execute(
            "INSERT INTO phone_chats (id, app, name, is_group, password_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "name = CASE WHEN address = '' THEN excluded.name ELSE name END, is_group = excluded.is_group, password_at = excluded.password_at",
            (chat, note.app, title[:120], note.group, _iso(now) if password else None),
        )
        for who, text in new:
            if note.app == self.cfg.sms_app and await self.store.fetchone(
                    "SELECT 1 FROM phone_messages WHERE chat = ? AND sms = 1 AND mine = 0 AND text = ? AND at >= ?", (chat, text, _iso(now - (SAME_CALL_LATE if late else SAME_SMS)))):
                continue  # the phone's store had it first
            await self.store.execute("INSERT INTO phone_messages (chat, who, text, at, late) VALUES (?, ?, ?, ?, ?)", (chat, who, text, _iso(now), late))

    async def named(self, names: dict[str, str]) -> None:
        """What the contacts are called now. A conversation keeps its id and gets the new name."""
        self._names = names
        for r in await self.store.fetchall("SELECT id, name, address FROM phone_chats WHERE address != ''"):
            if (name := names.get(r["address"], "")[:120]) and name != r["name"]:
                await self.store.execute("UPDATE phone_chats SET name = ? WHERE id = ?", (name, r["id"]))
                await self.store.execute("UPDATE phone_messages SET who = ? WHERE chat = ? AND mine = 0", (name, r["id"]))

    def _shared(self) -> set[str]:
        """Names that more than one number has: they don't tell who it is."""
        return {name for name, n in Counter(contacts.bare(label).casefold() for label in self._names.values()).items() if n > 1}

    def _store_chat(self, address: str, app: str = "") -> str:
        return hashlib.sha256(f"{app or self.cfg.sms_app}\naddress {address}".encode()).hexdigest()[:24]

    async def _sms_chat(self, title: str, note: Showing) -> str:
        """The conversation a notification of the SMS app belongs to. It knows only the name: when that leaves it open whose it is, the
        message stays apart until the phone's store tells (:meth:`_told`)."""
        if is_number(title):
            return self._store_chat(address_of(title))
        name = title.casefold()
        found = {end for end, label in self._names.items() if contacts.bare(label)[:120].casefold() == name}
        found |= {r["address"] for r in await self.store.fetchall("SELECT name, address FROM phone_chats WHERE app = ? AND address != ''", (self.cfg.sms_app,))
                  if contacts.bare(r["name"]).casefold() == name or r["address"] == address_of(title)}
        return self._store_chat(found.pop()) if len(found) == 1 else chat_id(note)

    async def _told(self, app: str, chat: str, name: str, text: str, at: datetime) -> int | None:
        """The message of a notification that came before the store's own: in the same conversation, or in one that was left open."""
        rows = await self.store.fetchall(
            "SELECT m.id, m.chat, c.name FROM phone_messages m JOIN phone_chats c ON c.id = m.chat WHERE m.sms = 0 AND m.text = ? AND m.at >= ? AND m.at <= CASE WHEN m.late THEN ? ELSE ? END"
            " AND (c.id = ? OR c.app = ? AND c.is_group = 0 AND c.address = '') ORDER BY c.id != ?, m.at, m.id",
            (text, _iso(at - SAME_SMS), _iso(at + SAME_CALL_LATE), _iso(at + SAME_SMS), chat, app, chat))
        return next((r["id"] for r in rows if r["chat"] == chat or contacts.bare(name)[:120].casefold() == r["name"].casefold()), None)

    async def _sms(self, sms: Sms, now: datetime) -> None:
        """Keep a message that came with its real time and its writer. They come in any order, and all of them again after every break."""
        at, app = datetime.fromtimestamp(sms.at, UTC), sms.app or self.cfg.sms_app
        number = f"{app}:{sms.key}" if sms.key else f"{sms.thread}:{sms.id}:{int(sms.at)}"
        if at < now - timedelta(days=self.cfg.keep_days) or await self.store.fetchone("SELECT 1 FROM phone_sms WHERE id = ?", (number,)):
            return
        first = WHATSAPP_FROM if sms.app else SMS_FROM
        if not await self.store.get_meta(first):
            await self.store.set_meta(first, _iso(now))
        address = address_of(sms.number)
        chat = self._store_chat(address, app)
        name = self._names.get(address) or sift.plain(sms.name).strip()
        if not name and sms.app and (row := await self.store.fetchone("SELECT name FROM phone_chats WHERE id = ?", (chat,))):
            name = row["name"]  # the user's own message doesn't say what the other is called
        name = name or sift.plain(sms.number).strip()
        asked = await self.store.fetchone("SELECT 1 FROM phone_sms WHERE chat = ? AND password = 1 AND at <= ? AND at >= ?", (chat, _iso(at), _iso(at - ANSWERED_WITHIN)))
        password = sift.tells_password(sms.text)
        why = sift.why_not(name, sms.text, after_password=bool(asked))
        await self.store.execute("INSERT INTO phone_sms (id, chat, at, password) VALUES (?, ?, ?, ?)", (number, chat, _iso(at), password))
        if password:
            for r in await self.store.fetchall("SELECT id, text FROM phone_messages WHERE chat = ? AND at >= ? AND at <= ?", (chat, _iso(at), _iso(at + ANSWERED_WITHIN))):
                if sift.why_not(name, r["text"], after_password=True):
                    await self.store.execute("DELETE FROM phone_messages WHERE id = ?", (r["id"],))
        text = sift.keep(sms.text)
        told = None if sms.mine else await self._told(app, chat, name, text, at)  # its notification was there first
        if why:
            await self._drop(number, sms.text, why, now)
            if told:  # the notification alone didn't show that it answers a question about a password
                await self.store.execute("DELETE FROM phone_messages WHERE id = ?", (told,))
            return
        if not text.strip():
            return  # a picture alone
        await self.store.execute("INSERT INTO phone_chats (id, app, name, is_group, address) VALUES (?, ?, ?, 0, ?) ON CONFLICT(id) DO UPDATE SET name = excluded.name, address = excluded.address",
                                 (chat, app, name[:120], address))
        if told:
            await self.store.execute("UPDATE phone_messages SET sms = 1, at = ?, late = 0, chat = ?, who = ? WHERE id = ?", (_iso(at), chat, name[:120], told))
        else:
            await self.store.execute("INSERT INTO phone_messages (chat, who, text, at, late, mine, sms) VALUES (?, ?, ?, ?, 0, ?, 1)",
                                     (chat, "" if sms.mine else name[:120], text, _iso(at), sms.mine))

    async def _drop(self, key: str, text: str, why: str, now: datetime) -> None:
        mark = hashlib.sha256(f"{key}\n{text}".encode()).digest()  # in memory only: a code is quickly found from its hash
        if mark in self._sifted:
            return
        self._sifted[mark] = None
        if len(self._sifted) > 1000:
            self._sifted.popitem(last=False)
        await self.store.execute("INSERT INTO phone_dropped (day, why, n) VALUES (?, ?, 1) ON CONFLICT(day, why) DO UPDATE SET n = n + 1",
                                 (now.astimezone().date().isoformat(), why))

    # ------------------------------------------------------------------ calls
    async def _call(self, call: Call, now: datetime) -> None:
        number = _digits(call.number)
        person = {"number": number, "name": "" if _digits(call.name) == number else sift.plain(call.name)[:120]}
        if call.what == "ringing":
            self._rings[number or person["name"]] = (now, person)
            return
        rang = self._rings.pop(number or person["name"], None)
        if call.what == "missed":
            await self._missed(person, "", "", now)
        elif call.what == "talking" and rang and now - rang[0] <= RINGS:  # without the ringing it is a call of the user's own, maybe never answered
            await self._spoken(person, rang[0])

    async def _missed_note(self, note: Showing, words: str, now: datetime) -> None:
        """A missed call from its notification: the only trace of one that came while the phone was out of reach."""
        ours = {w.casefold() for w in (words, note.app_name)}
        said = [_MISSED.sub("", _COUNT.sub("", sift.plain(t))).strip(" :,.·\n") for t in (note.title, note.text)]
        name = next((s for s in said if s and s.casefold() not in ours and not s.isdigit()), "")
        if not name or "\n" in name:
            return  # only how many there were
        person = {"number": _digits(name), "name": ""} if is_number(name) else {"number": "", "name": name[:120]}
        await self._missed(person, note.app if note.app in self.cfg.message_apps else "", note.key, now)

    async def _missed(self, person: dict, app: str, key: str, now: datetime) -> None:
        late = self._late(now)
        since = _iso(now - (SAME_CALL_LATE if late and key else SAME_CALL))
        # the call and its notification are two halves of one row; the newest that lacks this half comes first
        lacks = "note = '' OR note = ?" if key else "rang = 0 AND ? = ''"
        for r in await self.store.fetchall(
            f"SELECT * FROM phone_calls WHERE app = ? AND ({lacks}) AND (at >= ? OR (note != '' AND note = ?)) ORDER BY note != '', id DESC",
            (app, key, since, key),
        ):
            if same_person(dict(r), person):
                await self.store.execute(
                    "UPDATE phone_calls SET number = ?, name = ?, note = ?, rang = ? WHERE id = ?",
                    (r["number"] or person["number"], r["name"] or person["name"], r["note"] or key, r["rang"] or not key, r["id"]))
                return
        await self.store.execute("INSERT INTO phone_calls (at, number, name, app, late, rang, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                 (_iso(now), person["number"], person["name"], app, late, not key, key))

    async def _spoken(self, person: dict, at: datetime) -> None:
        """They called again and the phone says it was answered, so what they had called about is settled."""
        rows = await self.store.fetchall("SELECT * FROM phone_calls WHERE settled_at IS NULL AND at < ? AND at >= ?", (_iso(at), _iso(at - STILL_OPEN)))
        for r in rows:
            if same_person(dict(r), person, self._shared()):
                await self.store.execute("UPDATE phone_calls SET settled_at = ?, settled_as = 'spoken' WHERE id = ?", (_iso(at), r["id"]))

    async def settle(self, number: int, answer: str | None, now: datetime | None = None) -> bool:
        """The user's word about a missed call; None takes it back."""
        if not self._open:
            return False
        at = _iso(now or datetime.now(UTC)) if answer else None
        done = await self.store.execute("UPDATE phone_calls SET settled_at = ?, settled_as = ? WHERE id = ?", (at, answer, number))
        return done.rowcount > 0

    # ------------------------------------------------------------------ what the user's screen asks
    async def overview(self) -> dict:
        if not self._open:
            return {"enabled": False, "here": False, "problem": None, "heard_at": None, "notified_at": None, "sms": False, "keep_days": self.cfg.keep_days,
                    "chats": [], "calls": [], "gaps": [], "dropped": {}, "whatsapp": None}
        chats = await self.store.fetchall(
            "SELECT c.id, c.app, c.name, c.is_group, COUNT(*) AS n, MAX(m.at) AS last FROM phone_chats c JOIN phone_messages m ON m.chat = c.id "
            "GROUP BY c.id ORDER BY last DESC, MAX(m.id) DESC LIMIT 200")
        lasts = {r["chat"]: {k: r[k] for k in ("id", "who", "text", "at", "late", "mine")} for r in await self.store.fetchall(
            "SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY chat ORDER BY at DESC, id DESC) AS nth FROM phone_messages) WHERE nth = 1")}
        gaps = [dict(g) for g in await self.store.fetchall("SELECT since, till, why FROM phone_gaps ORDER BY id DESC LIMIT 50")]
        for g in gaps:  # what the phone still had to show afterwards
            until = _iso(datetime.fromisoformat(g["till"]) + CATCHING_UP) if g["till"] else ""
            rows = [await self.store.fetchone(f"SELECT COUNT(*) AS n FROM {t} WHERE late = 1 AND at >= ? AND at <= ?", (g["till"] or "", until))
                    for t in ("phone_messages", "phone_calls")]
            g["came_later"] = sum(r["n"] for r in rows) if g["till"] else 0
        dropped = await self.store.fetchall("SELECT why, SUM(n) AS n FROM phone_dropped GROUP BY why")
        return {
            "enabled": True, "here": self._here, "problem": self.problem, "heard_at": self.heard_at or await self._last_heard(),
            "notified_at": await self.store.get_meta("handset.notification"), "sms": bool(self.cfg.sms_app), "keep_days": self.cfg.keep_days,
            "chats": [{"id": c["id"], "app": c["app"], "name": c["name"], "group": bool(c["is_group"]), "messages": c["n"], "last": lasts[c["id"]]} for c in chats],
            "calls": await self._calls(), "gaps": gaps, "dropped": {r["why"]: r["n"] for r in dropped},
            "whatsapp": await self._whatsapp_now(),
        }

    async def _whatsapp_now(self) -> dict | None:
        if not self.cfg.whatsapp:
            return None
        ended = None if self.whatsapp.state != "off" else await self.store.get_meta(LINKED)
        return {"state": self.whatsapp.state, "code": self.whatsapp.code, "problem": linked.STOPPED.get(ended or "")}

    async def _last_heard(self) -> str | None:
        row = await self.store.fetchone("SELECT MAX(at) AS at FROM (SELECT at FROM phone_messages UNION ALL SELECT at FROM phone_calls)")
        return row["at"]

    async def _calls(self) -> list[dict]:
        """Missed calls, newest first, each with whether the caller wrote afterwards."""
        rows = [dict(r) for r in await self.store.fetchall("SELECT * FROM phone_calls ORDER BY at DESC, id DESC LIMIT 200")]
        wrote = await self.store.fetchall(
            "SELECT c.name, c.address, MAX(m.at) AS at FROM phone_chats c JOIN phone_messages m ON m.chat = c.id AND m.mine = 0 AND m.who = c.name WHERE c.is_group = 0 GROUP BY c.id")
        shared = self._shared()
        people = [({"number": r["address"] if r["address"].isdigit() else "", "name": contacts.bare(r["name"])}, r["at"]) for r in wrote]
        return [{**{k: r[k] for k in ("id", "at", "number", "name", "app", "seen_at", "settled_at", "settled_as")}, "late": bool(r["late"]),
                 "wrote_at": at if (at := max((at for who, at in people if same_person(r, who, shared)), default="")) > r["at"] else None} for r in rows]

    async def letters(self, since: datetime) -> list[dict]:
        """Chats with one person that have something new since then, each with its last messages. Only for the local model
        of signals (``handset.duties``), which treats them like mail. What the phone's store kept from before it was first read is
        history: it can be searched, but it is no news and asks for nothing."""
        if not self._open:
            raise readers.Unavailable("The phone's messages can't be read right now.")
        firsts = {self.cfg.sms_app: await self.store.get_meta(SMS_FROM) or "", WHATSAPP: await self.store.get_meta(WHATSAPP_FROM) or ""}
        rows = await self.store.fetchall(
            "SELECT c.id, c.app, c.name, c.is_group FROM phone_chats c WHERE EXISTS (SELECT 1 FROM phone_messages m WHERE m.chat = c.id AND m.at >= ? AND (m.sms = 0 OR m.at >= CASE c.app WHEN ? THEN ? ELSE ? END))",
            (_iso(since), WHATSAPP, firsts[WHATSAPP], firsts[self.cfg.sms_app]))
        return [{"id": r["id"], "app": r["app"], "name": r["name"], "group": bool(r["is_group"]), "whole": r["app"] == WHATSAPP and self.whatsapp.listening,
                 "messages": [] if r["is_group"] else [m for m in (await self.chat(r["id"]))[-LETTER_MESSAGES:] if m["at"] >= firsts.get(r["app"], "")]} for r in rows]

    async def chat(self, chat: str) -> list[dict]:
        if not self._open:
            return []
        rows = await self.store.fetchall("SELECT id, who, text, at, late, CASE WHEN sms OR mine THEN mine END AS mine FROM phone_messages WHERE chat = ? ORDER BY at DESC, id DESC LIMIT 300", (chat,))
        return [{**dict(r), "late": bool(r["late"]), "mine": None if r["mine"] is None else bool(r["mine"])} for r in reversed(rows)]  # None: a notification doesn't tell who wrote it
