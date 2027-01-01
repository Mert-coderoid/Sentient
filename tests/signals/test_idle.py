"""Work of the local model while nobody uses the computer."""

import asyncio
import os
import struct
from datetime import timedelta

import pytest

from sentient.signals import idle
from sentient.signals import service as signals
from sentient.signals.idle import Idle, plugged_in
from sentient.signals.service import _days_left
from tests.signals.test_meeting_points import notes, ready  # noqa: F401
from tests.signals.test_signals import NOW, look


def event(target: int, what: int, body: bytes = b"") -> bytes:
    return struct.pack("=IHH", target, what, 8 + len(body)) + body


def named(number: int, kind: str) -> bytes:
    text = kind.encode() + b"\0"
    return event(idle.REGISTRY, 0, struct.pack("=II", number, len(text)) + text + b"\0" * (-len(text) % 4) + struct.pack("=I", 1))


async def until(check) -> None:
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.01)


@pytest.fixture
async def desktop(tmp_path, monkeypatch):
    """A desktop that says what a test wants; ``offers`` is what it knows."""
    class Desktop:
        offers, writer, heard = ("wl_seat", "ext_idle_notifier_v1"), None, b""

        async def serve(self, reader, writer):
            self.writer = writer
            await reader.read(64)
            writer.write(b"".join(named(n, kind) for n, kind in enumerate(self.offers, 5)) + event(idle.READY, 0, b"\0" * 4))
            while more := await reader.read(4096):
                self.heard += more

        def says(self, what: int) -> None:
            self.writer.write(event(idle.NOTE, what))

    d = Desktop()
    server = await asyncio.start_unix_server(d.serve, tmp_path / "wayland-7")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    yield d
    server.close()


async def test_the_desktop_says_when_nobody_is_there_and_silence_is_no_answer(desktop):
    i = Idle(10)
    task = asyncio.create_task(i.listen())
    await until(lambda: i.known)
    assert not i.away
    await until(lambda: struct.pack("=II", idle.NOTE, 600_000)[4:] in desktop.heard)  # ten minutes, in ms
    desktop.says(0)
    await until(lambda: i.away)
    desktop.says(1)
    await until(lambda: not i.away)
    desktop.says(0)
    await until(lambda: i.away)
    desktop.writer.close()  # the desktop ended: nobody knows any more
    await until(lambda: not i.known)
    assert not i.away
    task.cancel()


async def test_a_desktop_that_cant_tell_counts_as_in_use(desktop):
    desktop.offers = ("wl_seat",)
    i = Idle(10)
    task = asyncio.create_task(i.listen())
    await until(lambda: desktop.writer is not None)
    await asyncio.sleep(0.05)
    assert (i.known, i.away) == (False, False)
    task.cancel()


def test_a_computer_on_its_battery_is_known(tmp_path):
    assert plugged_in(tmp_path)  # a desktop computer names no supply
    (tmp_path / "AC").mkdir()
    (tmp_path / "AC/type").write_text("Mains\n")
    for online, expected in (("1", True), ("0", False)):
        (tmp_path / "AC/online").write_text(online)
        assert plugged_in(tmp_path) is expected


@pytest.fixture
async def away(app, local, notes, monkeypatch):  # noqa: F811
    """Nobody is there, the day's questions are used up, and six stretches of meeting notes wait."""
    monkeypatch.setattr(signals, "plugged_in", lambda: True)
    app.config.signals.away_minutes_per_day, app.config.signals.judgements_per_day = 120, 0
    for n in range(6):
        notes(2, f"# Plan {n}\n- Number {n} of the boxes stays blue for the whole year\n", f"plan{n}.md")
    await ready(app)
    s = app.signals
    s._idle = Idle(app.config.signals.away_after_minutes)
    s._idle.away = True
    await look(app)
    assert local.asked == []
    return s


async def test_what_piled_up_is_read_while_nobody_is_there(app, local, away):
    assert await away.work_while_away(NOW) == 4 and await away.work_while_away(NOW) == 2
    assert await away.work_while_away(NOW) == 0 and local.asked.count("lines") == 6
    assert (await away._used("judged", NOW), await away._used("judged_away", NOW)) == (0, 6)  # not one of the day's questions
    assert 0 <= await away._used("ms:away", NOW) < 60_000  # the time it took, not what was booked


@pytest.mark.parametrize("why", ["back", "battery", "chat", "time", "off", "no look"])
async def test_it_doesnt_begin(app, local, away, monkeypatch, why):
    if why == "back":
        away._idle.away = False
    elif why == "battery":
        monkeypatch.setattr(signals, "plugged_in", lambda: False)
    elif why == "chat":
        app.agent._busy["s"] = 1
    elif why == "time":
        await away.count("ms:away", 119 * 60_000, NOW)
    elif why == "off":
        app.config.signals.away_minutes_per_day = 0
    else:
        away._last = None
    assert await away.work_while_away(NOW) == 0 and local.asked == []


async def test_no_question_begins_once_the_user_is_back(app, local, away, monkeypatch):
    ask = signals.LocalModel.ask

    async def back(self, *args, **kwargs):
        away._idle.away = False  # the user touches the keyboard while the model still thinks
        return await ask(self, *args, **kwargs)

    monkeypatch.setattr(signals.LocalModel, "ask", back)
    assert await away.work_while_away(NOW) == 1
    assert await away.work_while_away(NOW) == 0 and len(local.asked) == 1


async def test_a_restart_in_the_middle_of_a_question_forgets_no_time(app, local, away, monkeypatch):
    async def killed(*_a, **_k):
        raise asyncio.CancelledError

    monkeypatch.setattr(signals.LocalModel, "ask", killed)
    with pytest.raises(asyncio.CancelledError):
        await away.work_while_away(NOW)
    assert await away._used("ms:away", NOW) == signals.AWAY_QUESTION_MS
    assert await away._used("ms:away", NOW + timedelta(days=1)) == 0


async def test_papers_waiting_for_the_local_model_are_in_the_report(app, away, monkeypatch):
    async def rows(limit):
        return [{"first_seen": "2026-12-03T00:00:00"}, {"first_seen": "2026-12-01T00:00:00"}]

    monkeypatch.setattr(app.documents, "_deep_rows", rows)
    assert "documents" not in await away.queues(NOW)
    app.config.documents.enabled = True
    got = (await away.queues(NOW))["documents"]
    assert (got["waiting"], got["oldest"]) == (2, "2026-12-01")


async def test_the_report_says_what_waits_and_how_long_it_will_take(app, local, away):
    q = (await away.queues(NOW))["meetings"]
    assert (q["waiting"], q["oldest"], q["seconds_each"], q["days_left"]) == (6, str((NOW - timedelta(days=2)).date()), None, None)
    app.config.signals.judgements_per_day = 6
    await away.count("asked:meetings", 10, NOW)
    await away.count("read:meetings", 10, NOW)
    await away.count("ms:local_model", 400_000, NOW)
    q = (await away.queues(NOW))["meetings"]
    assert q["seconds_each"] == 40 and q["days_left_without_extra"] == 1.2 and q["days_left"] == 0.0


def test_kinds_of_work_share_the_days_questions():
    assert _days_left({"mail": 20, "meetings": 30}, 30) == {"mail": 1.0, "meetings": 1.7}
    assert _days_left({"mail": 5}, 0) == {} and _days_left({}, 30) == {}




def test_the_load_of_the_local_models_counts_runners_by_any_name_and_those_that_ended(tmp_path):
    def process(pid: str, name: str, parent: int, *times: int, pages: int = 0):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "stat").write_text(f"{pid} ({name}) S {parent} " + " ".join(["0"] * 9 + [str(t) for t in times] + ["0"] * 6 + [str(pages)]))

    tick, mb = os.sysconf("SC_CLK_TCK"), 2**20 // os.sysconf("SC_PAGE_SIZE")
    process("self", "python", 1, tick, 0, 0, 0, pages=mb)
    process("10", "ollama", 1, tick, tick, 7 * tick, tick, pages=mb)
    process("11", "llama-server (x)", 10, 20 * tick, 0, 0, 0, pages=3 * mb)
    process("12", "llama-server", 99, 500 * tick, 0, 0, 0, pages=mb)  # somebody else's
    assert signals._processes(tmp_path) == ((1.0, 1.0), (30.0, 4.0))


def test_a_count_that_jumps_by_more_than_the_computer_has_is_left_out():
    at = [f"2027-01-01T0{h}:00:00+00:00" for h in range(3)]
    samples = [{"at": t, "cpu_seconds": 0, "memory_mb": 1, "model_cpu_seconds": c, "model_memory_mb": 1, "gpu_memory_mb": None}
               for t, c in zip(at, (5, 9_000_000, 9_001_800), strict=True)]
    assert signals._use(samples)["local_models_cpu_percent"] == 50.0
