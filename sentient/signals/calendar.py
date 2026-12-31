"""The user's calendars, read only, by the secret iCal address Google gives each of them.

The address is as good as a password: it is kept in the system's keychain, never logged, and no error names it. Nothing
here can change a calendar. ``recurring-ical-events`` (the extra ``calendar``) works out repeated events."""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any

from sentient import secrets
from sentient.worklog.readers import Unavailable

SECRET = "calendar_addresses"
TIMEOUT_S, MAX_BYTES = 30, 30_000_000
DAYS_AHEAD = 14


@dataclass(frozen=True)
class Meeting:
    id: str
    start: datetime
    end: datetime
    all_day: bool
    title: str
    private: bool               # marked so in the calendar
    people: tuple[str, ...]     # addresses of the others
    mark: str                   # changes with the title, time or people
    changed: datetime | None    # when it was last changed there


def addresses() -> dict[str, str]:
    """Name and secret address of each calendar."""
    return {str(k): str(v) for k, v in (secrets.load_json(SECRET) or {}).items()}


def remember(name: str, address: str) -> None:
    """Keep an address in the keychain; "" forgets it. Raises :class:`Unavailable` when it can't be one."""
    kept = addresses()
    kept.pop(name, None)
    if address:
        kept[name] = _checked(address)
    if not secrets.save_json(SECRET, kept):
        raise Unavailable("The system's keychain doesn't take the address.")


def owner(address: str) -> str:
    """Whose calendar it is: Google writes the owner's address into it."""
    parts = [urllib.parse.unquote(p) for p in urllib.parse.urlsplit(address).path.split("/")]
    return next((p.lower() for p in parts if "@" in p), "")


def _checked(address: str) -> str:
    address = address.strip()
    if address.lower().startswith("webcal://"):
        address = "https" + address[6:]
    parts = urllib.parse.urlsplit(address)
    if parts.scheme != "https" or not parts.hostname or parts.username or any(c.isspace() for c in address):
        raise Unavailable("This is no address of a calendar: it has to start with https://.")
    return address


class _OnlyHttps(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise Unavailable("The calendar's address leads to one without encryption.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(address: str) -> bytes:
    """The calendar as it is now. urllib, because it logs no addresses."""
    try:
        with urllib.request.build_opener(_OnlyHttps).open(_checked(address), timeout=TIMEOUT_S) as reply:
            raw = reply.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise Unavailable("The calendar's address isn't valid any more: it was probably reset." if exc.code in (401, 403, 404, 410)
                          else f"The calendar answered with an error ({exc.code}).") from None
    except (OSError, ValueError) as exc:
        raise Unavailable(f"The calendar can't be reached ({type(exc).__name__}).") from None
    if len(raw) > MAX_BYTES:
        raise Unavailable("The calendar is too big.")
    return raw


def read(calendars: dict[str, str], now: datetime, zone: tzinfo) -> list[Meeting]:
    """What is in the calendars from today on, two weeks far. All or nothing: a calendar that can't be read would look
    like one whose events were cancelled."""
    found: dict[str, Meeting] = {}
    for name, address in calendars.items():
        for m in meetings(fetch(address), name, now, zone, {owner(a) for a in calendars.values()}):
            found.setdefault(m.id, m)
    return sorted(found.values(), key=lambda m: m.start)


def meetings(raw: bytes, name: str, now: datetime, zone: tzinfo, mine: set[str]) -> list[Meeting]:
    """The events of one calendar that take place and the user hasn't declined."""
    try:
        import recurring_ical_events
        from icalendar import Calendar
    except ImportError:
        raise Unavailable("Calendars need the extra 'calendar': uv sync --extra calendar.") from None
    today = datetime.combine(now.astimezone(zone).date(), time(), zone)
    try:
        query = recurring_ical_events.of(Calendar.from_ical(raw), skip_bad_series=True)
        entries = list(query.between(today, today + timedelta(days=DAYS_AHEAD)))
    except ValueError:
        raise Unavailable("What the calendar's address gave is no calendar.") from None
    out = []
    for e in entries:
        others, declined = [], False
        for a in _all(e.get("ATTENDEE")) + _all(e.get("ORGANIZER")):
            who = str(a).lower().removeprefix("mailto:")
            if who in mine:
                declined |= str(a.params.get("PARTSTAT", "")).upper() == "DECLINED"
            elif "@" in who and not who.endswith("calendar.google.com"):  # rooms and calendars have addresses too
                others.append(who)
        if declined or str(e.get("STATUS", "")).upper() == "CANCELLED":
            continue
        first, last = e.start, e.end
        all_day = not isinstance(first, datetime)
        start, end = _moment(first, zone), _moment(last, zone)
        title, people = " ".join(str(e.get("SUMMARY", "")).split()), tuple(sorted(set(others)))
        changed = e.get("LAST-MODIFIED") or e.get("CREATED")
        out.append(Meeting(
            hashlib.sha1(json.dumps([name, str(e.get("UID", "")), start.isoformat()]).encode()).hexdigest()[:16], start, end, all_day, title,
            str(e.get("CLASS", "")).upper() in ("PRIVATE", "CONFIDENTIAL"), people,
            hashlib.sha1(json.dumps([title, start.isoformat(), people]).encode()).hexdigest()[:12], _moment(changed.dt, zone) if changed else None))
    return out


def _all(value: Any) -> list:
    return [] if value is None else value if isinstance(value, list) else [value]


def _moment(at: date, zone: tzinfo) -> datetime:
    """A day begins at midnight, and a time without a zone is the user's."""
    if not isinstance(at, datetime):
        return datetime.combine(at, time(), zone).astimezone(UTC)
    return (at if at.tzinfo else at.replace(tzinfo=zone)).astimezone(UTC)
