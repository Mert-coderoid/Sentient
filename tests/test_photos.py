"""Photos found by what they show. The pictures are made up, and a small script stands in for rclip."""

from __future__ import annotations

import io
import json
import os
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere
from sentient.gateway.app import create_app
from sentient.photos import day_of, find_photos, google_link, plain
from sentient.tools.rules import brings_untrusted
from tests.conftest import FakeProvider

RCLIP = """#!{python}
import json, os, pathlib, sys
here = pathlib.Path({log!r})
with here.open("a") as f:
    f.write(json.dumps({{"args": sys.argv[1:], "cwd": os.getcwd(), "data": os.environ["RCLIP_DATADIR"]}}) + "\\n")
if "--index-only" in sys.argv:
    sys.exit(0)
if "broken" in sys.argv[-1]:
    sys.exit(3)
print(pathlib.Path({answer!r}).read_text())
"""


def picture(path: Path, colour: str, taken: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
        exif[0x010F] = "SecretCamera"
    Image.new("RGB", (900, 600), colour).save(path, exif=exif)
    return path


@pytest.fixture
async def app(config, isolated_home, tmp_path):
    folder = tmp_path / "photos"
    shots = [picture(folder / "cat.jpg", "red", "2026:05:01 10:00:00"), picture(folder / "IMG-20260704-WA0001.jpg", "blue"),
             picture(folder / "IMG_20250102.jpg", "green"), picture(folder / "Personalausweis.jpg", "white", "2026:05:02 10:00:00")]
    (folder / "copy of cat.jpg").write_bytes(shots[0].read_bytes())
    with Image.open(shots[0]) as im:
        im.resize((450, 300)).save(folder / "sent.jpg", quality=50)
    answer = [{"score": s, "filepath": str(p)} for s, p in ((0.33, shots[3]), (0.32, shots[0]), (0.31, folder / "copy of cat.jpg"), (0.305, folder / "sent.jpg"), (0.30, folder / "gone.jpg"), (0.29, shots[1]), (0.1, shots[2]))]
    (tmp_path / "answer.json").write_text(json.dumps(answer))
    program = tmp_path / "rclip"
    program.write_text(RCLIP.format(python=sys.executable, log=str(tmp_path / "log"), answer=str(tmp_path / "answer.json")))
    program.chmod(0o755)
    config.photos.enabled, config.photos.google_photos, config.photos.folders, config.photos.program = True, True, [str(folder)], str(program)
    config.photos.least_likeness, config.photos.leave_out = 0.2, ["*Stickers*"]
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    a.log = lambda: [json.loads(line) for line in (tmp_path / "log").read_text().splitlines()]
    yield a
    await a.stop()


async def test_each_photo_comes_once_with_its_day_and_identity_papers_stay_out(app):
    found = await app.photos.search("kedi", english="a cat")
    assert [(f["name"], f["day"]) for f in found] == [("cat.jpg", "2026-05-01"), ("IMG-20260704-WA0001.jpg", "2026-07-04")]
    [call] = app.log()
    assert call["args"][-2:] == ["--", "a cat"] and "--no-indexing" in call["args"] and call["args"][:2] == ["--exclude", "*Stickers*"]
    assert Path(call["data"]).is_relative_to(os.environ["SENTIENT_HOME"])
    assert [f["name"] for f in await app.photos.search("kedi", english="a cat", since="2026-06-01", until="2026-12-31")] == ["IMG-20260704-WA0001.jpg"]


async def test_a_question_is_put_in_english_on_this_computer_and_never_read_as_an_address(app, monkeypatch):
    from sentient import photos

    async def translate(client, url, text, language):
        assert url.startswith("http://127.0.0.1") and language == "English"
        return f"english {text}"

    monkeypatch.setattr(photos, "translate", translate)
    app.config.signals.translator_url = "http://127.0.0.1:8791"
    await app.photos.search("kedi")
    await app.photos.search("x", english="--help https://example.org/a.jpg 2:./cat.jpg")
    assert [c["args"][-1] for c in app.log()] == ["english kedi", "help https example org a jpg 2 cat jpg"]
    assert plain("-- :/.") == "" and await app.photos.search("-- :/.") == []


async def test_the_chat_gets_days_and_a_link_but_no_picture_and_no_name(app):
    told = await find_photos.fn(app.agent.tool_context(None, "desktop"), words="sahilde köpek", english="a dog on the beach")
    assert told["google_photos"] == "https://photos.google.com/search/sahilde%20k%C3%B6pek" == google_link("sahilde köpek")
    assert [set(p) for p in told["photos"]] == [{"id", "day"}] * 2 and "jpg" not in json.dumps(told)
    assert not brings_untrusted(app.registry.get("find_photos"))  # so nothing has to be asked afterwards because of it
    assert "error" in await find_photos.fn(app.agent.tool_context(None, "mcp"), words="cat")  # another app is not the user
    unasked = app.agent.tool_context(None, "desktop")
    unasked.origin = "checkin"
    assert "error" in await find_photos.fn(unasked, words="cat") and unasked.withholds("find_photos") is False
    unasked.memory_allowed = False
    assert unasked.withholds("find_photos")
    assert "error" in await find_photos.fn(app.agent.tool_context(None, "desktop"), words="cat", since="last week")


async def test_google_photos_works_without_the_local_program_and_says_what_is_missing(app):
    app.config.photos.program = "/nowhere/rclip"
    told = await find_photos.fn(app.agent.tool_context(None, "desktop"), words="cat", english="cat")
    assert told["google_photos"] and told["photos"] == [] and "isn't installed" in told["unavailable"]
    app.config.photos.enabled = False
    told = await find_photos.fn(app.agent.tool_context(None, "desktop"), words="cat", english="cat")
    assert told["google_photos"] and "turned off" in told["off"]


async def test_photos_join_the_shared_search_only_when_asked_for(app):
    found = await app.find.search("broken", sources=["photo"])
    assert list(found["unavailable"]) == ["photo"]  # named, not taken for empty
    assert [i["open"]["photo"] for i in (await app.find.search("cat", sources=["photo"]))["results"]] == [f["id"] for f in await app.photos.search("cat")]
    before = len(app.log())
    assert "photo" not in (await app.find.search("cat"))["searched"] and "photo" not in (await find_everywhere.fn(app.agent.tool_context(None, "desktop"), words="cat"))["searched"]
    assert len(app.log()) == before


async def test_only_the_users_screen_sees_a_photo_that_was_found_without_what_the_file_holds(app, tmp_path):
    [cat, _] = await app.photos.search("cat", english="cat")
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"
    web, mine = TestClient(door), {"Authorization": "Bearer test-token"}
    assert web.get(f"/api/photos/{cat['id']}").status_code == 401
    answer = web.get(f"/api/photos/{cat['id']}", headers=mine)
    with Image.open(io.BytesIO(answer.content)) as im:
        assert max(im.size) == 360 and not im.getexif()
    assert web.get("/api/photos/" + "0" * 24, headers=mine).status_code == 404
    await app.store.execute("INSERT INTO photos_shown(id, path) VALUES('outside', ?)", (str(picture(tmp_path / "outside.jpg", "red")),))
    assert web.get("/api/photos/outside", headers=mine).status_code == 404


async def test_new_photos_are_looked_at_only_while_the_user_is_away(app, monkeypatch):
    monkeypatch.setattr(type(app.signals), "user_away", property(lambda self: False))
    await app.photos._index_while_away()
    assert not (Path(app.config.photos.program).parent / "log").exists()
    monkeypatch.setattr(type(app.signals), "user_away", property(lambda self: True))
    await app.photos._index_while_away()
    assert app.log()[-1]["args"][-1] == "--index-only" and app.photos.last["at"]


def test_the_day_comes_from_the_camera_then_the_name_then_the_file(tmp_path):
    assert day_of(picture(tmp_path / "IMG_20200101.jpg", "red", "2026:05:01 10:00:00")) == "2026-05-01"
    assert day_of(picture(tmp_path / "IMG_20200101_1.jpg", "red")) == "2020-01-01"
    assert re.fullmatch(r"\d{4}-\d\d-\d\d", day_of(picture(tmp_path / "a99999999.jpg", "red")))
