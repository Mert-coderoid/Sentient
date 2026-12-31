"""Find the days a text names, in English, German and Turkish: dates, weekdays and words like "tomorrow"."""

from __future__ import annotations

import re
from datetime import date, timedelta

_MONTHS = {
    name: number
    for number, names in enumerate((
        "january jan januar jänner ocak", "february feb februar şubat", "march mar märz mart", "april apr nisan", "may mai mayıs",
        "june jun juni haziran", "july jul juli temmuz", "august aug ağustos", "september sep sept eylül",
        "october oct oktober okt ekim", "november nov kasım", "december dec dezember dez aralık"), 1)
    for name in names.split()
}
_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_DATE = re.compile(
    r"(?<![\d.-])(?:(?P<y>20\d\d)-(?P<m>\d\d)-(?P<d>\d\d)"
    r"|(?P<d2>\d{1,2})\.\s?(?P<m2>\d{1,2})\.(?:\s?(?P<y2>20\d\d|\d\d)(?![\d.]))?"
    rf"|(?P<d3>\d{{1,2}})\.?\s(?P<name>{_NAMES})\b\.?(?:\s(?P<y3>20\d\d))?"
    # without its last dot a day looks like a version or a price: a case ending or a time of day has to follow
    r"|(?<!\w)(?<!saat )(?P<d4>\d\d)\.(?P<m4>0[1-9]|1[0-2])(?=['\u2019][^\W\d]|,?\s(?:saat\s|um\s)?\d{1,2}:\d\d))(?![\d-])",
    re.IGNORECASE,
)
# a day alone is mostly history; one of these words next to it makes it something to be ready for
_DUE = re.compile(
    r"\b(due|deadline|until|by|expires?|appointment|meeting|bis|spätestens|frist|fällig|termin|abgabe|läuft ab|besprechung"
    r"|son (?:tarih|gün)|kadar|teslim|randevu|toplantı|bitiyor|sona er\w*|biter|hazır olmalı)\b",
    re.IGNORECASE,
)
_DONE = re.compile(r"\b(done|finished|cancell?ed|erledigt|abgesagt|verschoben|bitti|tamamlandı|yapıldı|iptal|ertelendi)\b|✅|\[x\]", re.IGNORECASE)


def _day(m: re.Match, today: date) -> date | None:
    year = m["y"] or m["y2"] or m["y3"]
    month = _MONTHS[m["name"].lower()] if m["name"] else int(m["m"] or m["m2"] or m["m4"])
    day = int(m["d"] or m["d2"] or m["d3"] or m["d4"])
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        found = date(today.year, month, day)
    except ValueError:
        return None
    # without a year, "05.01." written in December means the coming January
    return found if found >= today - timedelta(days=180) else date(today.year + 1, month, day)


_WEEKDAYS = (
    r"monday|montag\w*|pazartesi\w*", r"tuesday|dienstag\w*|salı(?:ya|dan)?", r"wednesday|mittwoch\w*|çarşamba\w*",
    r"thursday|donnerstag\w*|perşembe\w*", r"friday|freitag\w*|cuma(?:ya|dan)?", r"saturday|samstag\w*|sonnabend\w*|cumartesi\w*",
    r"sunday|sonntag\w*|pazara|pazar gün\w*",  # "pazar" alone is also a market
)
_WEEKDAY = re.compile(rf"\b(?:(?P<next>next|nächste\w*|haftaya|gelecek|önümüzdeki)\s)?(?:{'|'.join(f'(?P<w{i}>{w})' for i, w in enumerate(_WEEKDAYS))})\b", re.IGNORECASE)
_NEXT_WEEK = r"next week|nächste\w* woche|kommende\w* woche|haftaya|(?:gelecek|önümüzdeki) hafta"
_COUNTED = re.compile(r"\b(?:in |within |innerhalb von )?(?P<n>\d{1,2}) (?P<unit>days?|tage?n?|gün|weeks?|wochen?|hafta)(?: (?:içinde|sonra))?\b", re.IGNORECASE)


def _relative(day: date) -> list[tuple[str, date]]:
    friday = day + timedelta(days=(4 - day.weekday()) % 7)
    month_end = (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    return [
        (r"today|heute|bugün", day), (r"tomorrow|(?<!guten )(?<!am )(?<!heute )morgen|yarın", day + timedelta(days=1)),
        (r"day after tomorrow|übermorgen|öbür gün", day + timedelta(days=2)),
        (r"(?:this|end of(?: the)?) week|diese[rn]? woche|ende der woche|bu hafta|hafta sonuna kadar", friday),
        (_NEXT_WEEK, day + timedelta(days=11 - day.weekday())),
        (r"end of(?: the)? month|monatsende|ende des monats|ay sonu\w*", month_end),
    ]


def named_days(text: str, said: date, ahead: int = 60) -> dict[str, str]:
    """``{ISO day: the words for it}`` for every day ``text`` names, seen from the day it was written: at most ``ahead``
    days later. A week without a day means its Friday."""
    out: dict[str, str] = {}

    def add(day: date | None, words: str) -> None:
        if day is not None and said <= day <= said + timedelta(days=ahead):
            out.setdefault(day.isoformat(), " ".join(words.split()))

    for m in _DATE.finditer(text):
        add(_day(m, said), m[0])
    for m in _WEEKDAY.finditer(text):
        wanted = next(i for i in range(7) if m[f"w{i}"])
        day = said + timedelta(days=(wanted - said.weekday() - 1) % 7 + 1)  # on a Friday, "Friday" is the next one
        if m["next"] and day.isocalendar()[1] == said.isocalendar()[1]:
            day += timedelta(days=7)
        add(day, m[0])
    without = _WEEKDAY.sub(" ", text)  # "haftaya cuma" is that Friday only
    for pattern, day in _relative(said):
        if m := re.search(rf"\b(?:{pattern})\b", without, re.IGNORECASE):
            add(day, m[0])
    for m in _COUNTED.finditer(text):
        if re.match(r"in |within |innerhalb", m[0], re.IGNORECASE) or re.search(r"içinde|sonra", m[0], re.IGNORECASE):
            add(said + timedelta(days=int(m["n"]) * (7 if m["unit"].lower()[0] in "wh" else 1)), m[0])
    return dict(sorted(out.items()))


def due_days(text: str, today: date, within: int) -> list[tuple[date, str]]:
    """``(day, line)`` for each line that says something is due from today on, at most ``within`` days ahead."""
    out = []
    for line in text.splitlines():
        if _DONE.search(line) or not _DUE.search(line):
            continue
        for m in _DATE.finditer(line):
            day = _day(m, today)
            if day is not None and today <= day <= today + timedelta(days=within):
                out.append((day, " ".join(line.split()).lstrip("-*#> ")))
                break
    return out
