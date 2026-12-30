"""Find days that text says something is due, in English, German and Turkish."""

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
    rf"|(?P<d3>\d{{1,2}})\.?\s(?P<name>{_NAMES})\b\.?(?:\s(?P<y3>20\d\d))?)(?![\d-])",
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
    month = _MONTHS[m["name"].lower()] if m["name"] else int(m["m"] or m["m2"])
    day = int(m["d"] or m["d2"] or m["d3"])
    try:
        if year:
            return date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        found = date(today.year, month, day)
    except ValueError:
        return None
    # without a year, "05.01." written in December means the coming January
    return found if found >= today - timedelta(days=180) else date(today.year + 1, month, day)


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
