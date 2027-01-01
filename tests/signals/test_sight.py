"""The assistant knows which sources it read, which only in part and which not at all."""

import json
from datetime import UTC, datetime


async def test_what_is_read_in_part_unreadable_or_off_is_named(app):
    now = datetime.now(UTC)
    full = {"unit": "file", "days": 2, "seen": 3, "read": 3, "filtered": {}, "waiting": 0, "failed": 0}
    for source, n in {"journal": full, "mail": full | {"seen": 9, "filtered": {"newsletter": 4}, "waiting": 2}}.items():
        await app.store.execute("INSERT INTO signal_coverage(day, source, at, numbers) VALUES(?,?,?,?)", (now.date().isoformat(), source, now.isoformat(), json.dumps(n)))
    await app.signals.count("unread:github", 1, now)
    got = await app.signals.sight(now)
    assert got["whole"] == ["journal"] and got["unreadable_at_times_today"] == ["github"] and "phone" in got["turned_off"]
    assert got["in_part"] == {"mail": {"unit": "file", "seen": 9, "read": 3, "waiting": 2, "left_out_by_rule": 4}}
