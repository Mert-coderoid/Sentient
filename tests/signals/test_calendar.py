"""Calendars by their secret address, and what is told before a meeting."""

from __future__ import annotations

import io
import json
import urllib.error
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from sentient.signals import calendar
from sentient.signals.prepare import prepare
from sentient.worklog.readers import Unavailable

pytest.importorskip("recurring_ical_events")

NOW = datetime(2026, 9, 15, 8, 0, tzinfo=UTC)
ZONE = ZoneInfo("Europe/Berlin")
ME = "mia@example.com"
ADDRESS = "https://calendar.example.com/ical/mia%40example.com/private-0123456789abcdef/basic.ics"


def ics(*events: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\r\nDTSTAMP:20260901T000000Z\r\n{e.strip()}\r\nEND:VEVENT\r\n" for e in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//x//y//EN\r\n{body}END:VCALENDAR\r\n".encode()


def event(uid="1", start="DTSTART:20260915T090000Z", end="DTEND:20260915T100000Z", title="Garden plan", *more: str) -> str:
    return "\r\n".join([f"UID:{uid}", start, end, f"SUMMARY:{title}", *more])


def read(*events: str) -> list[calendar.Meeting]:
    return calendar.meetings(ics(*events), "work", NOW, ZONE, {ME})


def test_repeated_moved_and_cancelled_events_come_out_as_they_take_place():
    weekly = event("w", "DTSTART;TZID=Europe/Berlin:20260901T100000", "DTEND;TZID=Europe/Berlin:20260901T110000", "Weekly",
                   "RRULE:FREQ=WEEKLY", "EXDATE;TZID=Europe/Berlin:20260922T100000")
    moved = event("w", "DTSTART;TZID=Europe/Berlin:20260916T150000", "DTEND;TZID=Europe/Berlin:20260916T160000", "Weekly, moved",
                  "RECURRENCE-ID;TZID=Europe/Berlin:20260915T100000")
    found = read(weekly, moved, event("c", title="Off") + "\r\nSTATUS:CANCELLED")
    assert [(m.title, m.start.isoformat()) for m in found] == [("Weekly, moved", "2026-09-16T13:00:00+00:00")]


def test_what_the_user_declined_is_no_meeting_and_a_private_one_is_marked():
    declined = event("d", "DTSTART:20260915T090000Z", "DTEND:20260915T100000Z", "No", f"ATTENDEE;PARTSTAT=DECLINED:mailto:{ME}")
    private = event("p", "DTSTART;VALUE=DATE:20260916", "DTEND;VALUE=DATE:20260917", "Doctor", "CLASS:PRIVATE",
                    f"ATTENDEE:mailto:{ME}", "ATTENDEE:mailto:Ann@Garden.example", "ATTENDEE:mailto:room@resource.calendar.google.com")
    [m] = read(declined, private)
    assert m.private and m.all_day and m.people == ("ann@garden.example",) and m.start == datetime(2026, 9, 15, 22, 0, tzinfo=UTC)
    with pytest.raises(Unavailable):
        calendar.meetings(b"<html>", "work", NOW, ZONE, set())


@pytest.fixture
def chain(monkeypatch):
    """The keychain, in memory."""
    kept: dict = {}
    monkeypatch.setattr(calendar.secrets, "load_json", lambda name: kept.get(name))
    monkeypatch.setattr(calendar.secrets, "save_json", lambda name, data: kept.update({name: data}) or True)
    return kept


def test_the_address_is_kept_in_the_keychain_and_named_in_no_error(chain, monkeypatch):
    calendar.remember("work", "webcal" + ADDRESS[5:])
    assert calendar.addresses() == {"work": ADDRESS} and calendar.owner(ADDRESS) == ME
    for wrong in ("http://x.example/a.ics", "file:///etc/passwd", "https://a:b@x.example/", "nothing"):
        with pytest.raises(Unavailable) as caught:
            calendar.remember("other", wrong)
        assert wrong not in str(caught.value)

    class Refuses:
        def open(self, address, timeout):
            raise urllib.error.HTTPError(address, 404, "gone", {}, io.BytesIO())

    monkeypatch.setattr(calendar.urllib.request, "build_opener", lambda *_: Refuses())
    with pytest.raises(Unavailable) as caught:
        calendar.fetch(ADDRESS)
    assert "private-" not in str(caught.value) and caught.value.__cause__ is None
    calendar.remember("work", "")
    assert calendar.addresses() == {}


@pytest.fixture
def cal(app, chain, monkeypatch):
    """The app with a calendar whose events are ``cal[:]``."""
    events: list[str] = []
    chain[calendar.SECRET] = {"work": ADDRESS}
    monkeypatch.setattr(calendar, "fetch", lambda address: ics(*events))
    app.config.signals.calendar = True
    return events


async def duty(app, key: str, now: datetime, **more) -> None:
    row = {"key": key, "kind": "waiting_on_you", "source": "mail", "project": "garden", "text": f"Send the plan {key}", "private": 1, "value": 0.8, "mark": "1",
           "owner": "me", "person": "Ann", "address": "ann@garden.example", "quote": "please send it", "since": "2026-09-10T00:00:00+00:00",
           "done_when": "reply", "first_seen": now.isoformat(), "last_seen": now.isoformat(), "next_check": (now + timedelta(days=9)).isoformat(),
           "fields": json.dumps({"vetted": {"mark": "1", "upto": "", "doubt": ""}})} | more
    await app.store.execute(f"INSERT INTO signals({', '.join(row)}) VALUES({', '.join('?' * len(row))})", tuple(row.values()))


async def told(app) -> list[str]:
    return [r["description"] for r in await app.store.fetchall("SELECT description FROM proactive_suggestions WHERE item_id LIKE 'meeting:%'")]


async def test_what_is_open_is_told_once_and_in_time(app, local, cal):
    with_ann = "ATTENDEE:mailto:ann@garden.example"
    cal.append(event("1", "DTSTART:20260915T100000Z", "DTEND:20260915T110000Z", "Planning", with_ann))
    await duty(app, "a", NOW)
    await duty(app, "b", NOW, kind="waiting_on_them", owner="them")
    await duty(app, "c", NOW, project="house", address="bob@house.example")
    await app.signals.look(NOW)
    assert await told(app) == []  # two hours to go
    await app.signals.look(NOW + timedelta(minutes=40))
    [text] = await told(app)
    assert "Planning" in text and "garden" in text and "Send the plan a" in text and "Send the plan b" in text and "plan c" not in text
    await app.signals.look(NOW + timedelta(minutes=60))
    assert len(await told(app)) == 1 and app.llm.text_calls == []
    assert (await app.signals.report(400))["meetings"]["prepared"] == 1


async def test_a_meeting_nothing_is_known_about_is_not_told(app, local, cal):
    cal.append(event("1", "DTSTART:20260915T083000Z", "DTEND:20260915T093000Z", "Lunch"))
    await duty(app, "a", NOW)
    await app.signals.look(NOW)
    assert await told(app) == [] and (await app.signals.report(400))["meetings"]["nothing_known"] == 1


async def test_a_cancelled_meeting_goes_and_an_unreadable_calendar_changes_nothing(app, local, cal, monkeypatch):
    cal.append(event("1", "DTSTART:20260916T100000Z", "DTEND:20260916T110000Z", "Planning"))
    await app.signals.look(NOW)
    count = "SELECT COUNT(*) AS n FROM signal_meetings"
    assert (await app.store.fetchone(count))["n"] == 1
    fetch = calendar.fetch

    def fails(address):
        raise Unavailable("The calendar can't be reached.")

    monkeypatch.setattr(calendar, "fetch", fails)
    assert "calendar" in (await app.signals.look(NOW))["unavailable"]
    assert (await app.store.fetchone(count))["n"] == 1
    monkeypatch.setattr(calendar, "fetch", fetch)
    cal.clear()
    await app.signals.look(NOW)
    assert (await app.store.fetchone(count))["n"] == 0


async def test_no_model_hears_of_a_meeting_unless_allowed_and_never_who_is_in_it(app, local, cal):
    app.config.worklog.shared_projects = ["garden"]
    cal += [event("1", "DTSTART:20260915T100000Z", "DTEND:20260915T110000Z", "Garden plan", "ATTENDEE:mailto:ann@garden.example", "DESCRIPTION:inside", "LOCATION:Hall"),
            event("2", "DTSTART:20260915T120000Z", "DTEND:20260915T130000Z", "Doctor", "CLASS:PRIVATE")]
    await app.signals.look(NOW)
    assert await app.signals.upcoming(NOW) == []
    app.config.signals.calendar_titles = True
    shown = json.dumps(await app.signals.upcoming(NOW))
    assert "Garden plan" in shown and not any(w in shown for w in ("Doctor", "ann@", "inside", "Hall"))


async def test_two_projects_as_likely_are_not_guessed(app, tmp_path):
    for name in ("garden", "house"):
        (tmp_path / "p" / name).mkdir(parents=True)
    app.config.worklog.roots = [str(tmp_path / "p")]
    await duty(app, "a", NOW)
    assert (await prepare(app, "The garden plan", now=NOW)).project == "garden"
    assert not await prepare(app, "garden and house", now=NOW)
    assert len((await prepare(app, "Garden", now=NOW)).mine) == 1


async def test_a_project_without_a_folder_is_known_by_its_open_work(app):
    await duty(app, "a", NOW, project="Roof & Co", source="odoo", kind="open_task")
    for about in ("Roof & Co", "Call about roof & co"):
        assert (await prepare(app, about, now=NOW)).project == "Roof & Co"


def begins(app, monkeypatch, *projects: str) -> None:
    """The user writes to a coding assistant in these projects."""
    from sentient.signals import service, talks

    def said(_projects, source, folder, places, start):
        lines = [talks.Said(f"{p}{source}", "s", source, p, NOW.isoformat(), "", "", "/x", sifted="question") for p in projects] if source == "codex" else []
        return service.Found(talks=[talks.Talk(said=lines)])

    monkeypatch.setattr(service, "_messages", said)
    app.config.signals.read_sessions, app.config.worklog.codex_dir = True, "/x"


async def suggestions(app) -> list[tuple[str, str]]:
    return [(r["item_id"], r["description"]) for r in await app.store.fetchall("SELECT item_id, description FROM proactive_suggestions ORDER BY created_at")]


async def test_what_is_expected_is_told_together_when_the_work_begins(app, local, monkeypatch):
    begins(app, monkeypatch, "garden")
    due = NOW.isoformat()
    for key in "abcd":
        await duty(app, key, NOW, next_check=due)
    await duty(app, "old", NOW, kind="open_task", source="odoo", next_check=due, value=0.5)
    await duty(app, "them", NOW, kind="waiting_on_them", owner="them", next_check="2026-12-01")
    await app.signals.look(NOW)
    [(key, text)] = await suggestions(app)
    assert key == "work:garden" and text.count("Send the plan") == 3 and "1 iş daha" in text and "old" not in text and "them" not in text
    # the three aren't told again one by one, and the project's matters not again the same day
    await app.signals.look(NOW + timedelta(minutes=20))
    assert [k for k, _ in await suggestions(app)].count("work:garden") == 1
    assert (await app.store.fetchone("SELECT COUNT(*) AS n FROM signals WHERE told_at IS NOT NULL"))["n"] <= 4 and app.llm.text_calls == []


@pytest.mark.parametrize("why", ["one", "quiet", "limit", "off", "elsewhere"])
async def test_work_that_begins_is_not_always_worth_a_word(app, local, monkeypatch, why):
    begins(app, monkeypatch, "house" if why == "elsewhere" else "garden")
    for key in "a" if why == "one" else "ab":
        await duty(app, key, NOW, next_check=NOW.isoformat())
    if why == "quiet":
        app.config.proactivity.quiet_hours = "00:00-23:59"
    if why == "limit":
        app.config.signals.notices_per_day = 0
    if why == "off":
        app.config.signals.work_notices_per_day = 0
    await app.signals.look(NOW)
    assert not [k for k, _ in await suggestions(app) if k.startswith("work:")]


async def test_before_an_address_is_added_nothing_is_missing(app, local, chain):
    app.config.signals.calendar = True
    assert (await app.signals.look(NOW))["unavailable"] == {}


async def test_a_clients_name_may_be_seen_and_a_project_kept_back_may_not(app, local, cal):
    app.config.signals.calendar_titles, app.config.signals.clients = True, ["Acme"]
    await duty(app, "a", NOW, project="acme")
    await duty(app, "b", NOW, project="Money", source="odoo", kind="open_task")
    cal += [event("1", "DTSTART:20260915T100000Z", "DTEND:20260915T110000Z", "Call with Acme"),
            event("2", "DTSTART:20260915T120000Z", "DTEND:20260915T130000Z", "Money talk")]
    await app.signals.look(NOW)
    shown = json.dumps(await app.signals.upcoming(NOW))
    assert "Call with Acme" in shown and "Money" not in shown


async def test_what_is_kept_under_an_older_name_moves_to_the_project(app, local):
    await duty(app, "a", NOW, project="gardn")
    app.config.worklog.same_project = {"garden": ["gardn"]}
    await app.signals.look(NOW)
    assert (await app.store.fetchone("SELECT project FROM signals WHERE key = 'a'"))["project"] == "garden"


async def test_a_text_that_names_two_clients_or_only_part_of_a_word_is_nobodys(app):
    app.config.signals.clients = ["Acme", "Orion"]
    client = app.signals._client(app.worklog.projects())
    assert client("Call with Acme-Team") == client("mia@acmegroup.example") == client("Acmes Liste") == "acme"
    assert client("Orionis fliegt") == client("from acme about Orion") == client("macmerson") == ""
