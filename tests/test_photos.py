"""Photos are papers among the user's papers. The pictures are made up, and small scripts stand in for rclip, KDE Connect and the word reader."""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from sentient.app import SentientApp
from sentient.ask_tools import find_everywhere, open_source
from sentient.documents import details
from sentient.documents.tools import documents_list, documents_show
from sentient.files import local
from sentient.gateway.app import create_app
from sentient.photos import KINDS, about_picture, facts, find_photos, km, plain, same_words
from sentient.signals import attachments
from sentient.tasks.executor import select_tools
from sentient.tools.rules import brings_untrusted
from sentient.worklog.readers import Unavailable
from tests.conftest import FakeProvider

RCLIP = """#!{python}
import json, os, pathlib, sys
here = pathlib.Path({here!r})
with (here / "log").open("a") as f:
    f.write(json.dumps({{"args": sys.argv[1:], "cwd": os.getcwd(), "data": os.environ["RCLIP_DATADIR"]}}) + "\\n")
if "--index-only" in sys.argv:
    sys.exit(0)
asked = sys.argv[-1]
if "broken" in asked:
    sys.exit(3)
scores = json.loads((here / "answer.json").read_text())
print(json.dumps([{{"score": s, "filepath": p}} for p, by in scores.items() for s in [by.get(asked, by.get("", 0.1))]]))
"""
BILL = "Technikhaus Beispiel\n\nRechnung Nr. 55213\nRechnungsdatum: 03.05.2026\n1 Waschmaschine Modell W7 499,00 EUR\nGarantie: 24 Monate ab Kaufdatum.\nSeriennummer: W7-998-221\n"
ERROR = "Uploader 3.1 could not connect to the shop server, error 5021 timeout while sending the order list to the warehouse\n"


def picture(path: Path, colour: str, taken: str = "", words: str = "", box: tuple = (), gps: tuple = ()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    if taken:
        exif.get_ifd(0x8769)[36867] = taken
        exif[0x010F] = "SecretCamera"
    if gps:
        exif.get_ifd(0x8825).update({1: "N", 2: (gps[0], 0.0, 0.0), 3: "E", 4: (gps[1], 0.0, 0.0)})
    im = Image.new("RGB", (900, 600), colour)
    if box:
        ImageDraw.Draw(im).rectangle(box, fill="black")
    im.save(path, exif=exif, comment=words.encode())
    return path


@pytest.fixture
async def app(config, isolated_home, tmp_path, monkeypatch):
    folder, papers = tmp_path / "phone", tmp_path / "papers"
    papers.mkdir()
    shots = {
        "cat": picture(folder / "cat.jpg", "red", "2026:05:01 10:00:00", gps=(36.9, 30.7)), "sea": picture(folder / "IMG-20260704-WA0001.jpg", "blue"),
        "bill": picture(folder / "IMG_20260503_1.jpg", "white", words=BILL), "error": picture(folder / "Screenshot_20260601.jpg", "gray", words=ERROR),
        "card": picture(folder / "IMG_20260502.jpg", "yellow", words="BUNDESREPUBLIK DEUTSCHLAND PERSONALAUSWEIS identity card Örnek Can 01.02.1990 deutsch Beispielheim 2031"),
        "pass": picture(folder / "IMG_20260505.jpg", "orange"),
    }
    picture(folder / "My Stickers" / "a.jpg", "pink")
    (folder / "notes.txt").write_text("not a picture")
    (folder / "copy of cat.jpg").write_bytes(shots["cat"].read_bytes())
    with Image.open(shots["cat"]) as im:
        im.resize((450, 300)).save(folder / "sent.jpg", quality=50)
    paper, identity = KINDS["paper"][1], KINDS["identity"][0]
    (tmp_path / "answer.json").write_text(json.dumps({
        str(shots["cat"]): {"a cat": 0.32, KINDS["animal"][0]: 0.3}, str(folder / "copy of cat.jpg"): {"a cat": 0.32, KINDS["animal"][0]: 0.3}, str(folder / "sent.jpg"): {"a cat": 0.31, KINDS["animal"][0]: 0.3},
        str(shots["sea"]): {"a cat": 0.2, KINDS["place"][0]: 0.3}, str(shots["bill"]): {paper: 0.3}, str(shots["error"]): {KINDS["screen"][1]: 0.3},
        str(shots["card"]): {paper: 0.3}, str(shots["pass"]): {identity: 0.3, "a cat": 0.4}, str(folder / "gone.jpg"): {"a cat": 0.5}}))
    program = tmp_path / "rclip"
    program.write_text(RCLIP.format(python=sys.executable, here=str(tmp_path)))
    program.chmod(0o755)

    def words(name, data, *_):
        if not name.endswith(".jpg"):
            return data.decode(), ""
        with Image.open(io.BytesIO(data)) as im:
            return im.info.get("comment", b"").decode(), ""

    monkeypatch.setattr(attachments, "words", words)  # the real reader has its own tests
    config.signals.enabled = True
    config.documents.enabled, config.documents.folders = True, [str(papers)]
    config.photos.enabled, config.photos.folders, config.photos.program, config.photos.leave_out = True, [str(folder)], str(program), ["*Sticker*"]
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()
    a.log = lambda: [json.loads(line) for line in (tmp_path / "log").read_text().splitlines()]
    a.folder = folder
    yield a
    await a.stop()


async def ids(app) -> dict[str, str]:
    return {Path(r["path"]).name: r["doc"] for r in await app.store.fetchall("SELECT path, doc FROM document_places")}


async def ask(app, tool, **wanted) -> dict:
    return await tool.fn(app.agent.tool_context(None, "desktop"), **wanted)


async def test_a_photographed_bill_answers_a_question_about_the_warranty(app):
    await app.documents.look()
    bill = (await ids(app))["IMG_20260503_1.jpg"]
    [found] = (await ask(app, documents_list, type="invoice"))["documents"]
    assert (found["id"], found["warranty_until"], found["day"]) == (bill, "2028-05-03", "2026-05-03")
    told = await ask(app, documents_show, id=bill)
    assert "W7-998-221" in told["text"] and told["picture"]["shows"] == "paper" and told["picture"]["taken"] == "2026-05-03"
    [hit] = [r for r in (await ask(app, find_everywhere, words="Waschmaschine Garantie"))["results"] if r["source"] == "document"]
    assert hit["document_id"] == bill and "W7-998-221" in (await ask(app, open_source, ref=hit["ref"]))["text"]


async def test_an_error_on_a_screenshot_is_found_by_its_words(app):
    await app.documents.look()
    results = (await ask(app, find_everywhere, words="error 5021"))["results"]
    assert [r["document_id"] for r in results if r["source"] == "document"] == [(await ids(app))["Screenshot_20260601.jpg"]]


async def test_identity_papers_leave_nothing_behind_whether_their_look_or_their_words_tell(app, tmp_path):
    await app.documents.look()
    at = await ids(app)
    for name in ("IMG_20260502.jpg", "IMG_20260505.jpg"):
        r = await app.store.fetchone("SELECT state, why FROM documents WHERE id = ?", (at[name],))
        assert (r["state"], r["why"]) == ("kept_out", "identity") and await app.documents.text(at[name]) == ""
        assert at[name] not in {f["doc"] for f in await app.photos.search(["a cat"])}
        assert "error" in await ask(app, about_picture, id=at[name], question="Who is it?")
    assert details.keep_out("IMG_1.jpg", "Google backup codes 1234 5678", True) == "secret"
    assert details.keep_out("IMG_1.jpg", "Bitte bringen Sie Ihren Personalausweis mit. " * 30, True) == ""  # a letter that mentions one
    assert details.keep_out("letter.pdf", "Bitte bringen Sie Ihren Personalausweis mit.") == ""


async def test_a_new_photo_waits_until_what_it_shows_is_known(app, tmp_path):
    (tmp_path / "answer.json").write_text("{}")  # rclip hasn't seen them yet
    await app.documents.look()
    states = {r["state"] for r in await app.store.fetchall("SELECT state FROM documents")}
    assert states == {"new"} and await app.photos.search(["a cat"]) == []
    await app.store.execute("UPDATE documents SET first_seen = '2026-01-01T00:00:00+00:00'")  # but not for ever
    await app.documents.look()
    assert "new" not in {r["state"] for r in await app.store.fetchall("SELECT state FROM documents")}


async def test_without_rclip_the_words_are_read_all_the_same(app):
    app.config.photos.program = "/nowhere/rclip"
    await app.documents.look()
    assert (await ask(app, documents_list, type="invoice"))["of"] == 1
    assert "isn't installed" in (await ask(app, find_photos, shows="kedi", english="a cat"))["error"]


async def test_only_pictures_come_from_the_photo_folders_and_what_is_left_out_stays_out(app):
    await app.documents.look()
    assert not {"notes.txt", "a.jpg"} & (await ids(app)).keys()
    assert app.photos.roots()[0] not in app.documents.folders()  # so no list of moves reaches the backup of the phone


async def test_a_smaller_copy_is_tied_and_an_alike_screen_is_not(app):
    one = picture(app.folder / "Screenshot_a.jpg", "white", box=(0, 0, 60, 60))
    picture(app.folder / "Screenshot_b.jpg", "white", box=(300, 300, 360, 360))
    with Image.open(one) as im:
        im.resize((600, 400)).save(app.folder / "Screenshot_c.jpg", quality=80)
    app.config.photos.program = "/nowhere/rclip"
    await app.documents.look()
    at = await ids(app)
    assert at["cat.jpg"] == at["copy of cat.jpg"]
    assert await app.photos.same(at["cat.jpg"]) == [at["sent.jpg"]]
    assert await app.photos.same(at["Screenshot_a.jpg"]) == [at["Screenshot_c.jpg"]] and await app.photos.same(at["Screenshot_b.jpg"]) == []


def test_two_bills_photographed_alike_are_two():
    assert same_words(BILL, BILL.replace("55213", "5521S")) and not same_words(BILL, "Technikhaus Beispiel Rechnung Nr 9 Kühlschrank Modell K2 799,00 EUR bar bezahlt")


async def test_photos_are_found_by_look_place_and_day_together(app):
    await app.documents.look()
    at = await ids(app)
    told = await ask(app, find_photos, shows="kedi", english="a cat")
    assert told["photos"][0] == {"id": at["cat.jpg"], "day": "2026-05-01", "kind": "animal", "likeness": 0.32, "also_as": [at["sent.jpg"]]}
    assert at["sent.jpg"] not in [p["id"] for p in told["photos"]]
    near = await ask(app, find_photos, near="36.89,30.71")
    assert [p["id"] for p in near["photos"]] == [at["cat.jpg"]] and near["place_known_of"] == 1
    assert (await ask(app, find_photos, near="48.14,11.58"))["photos"] == []
    assert [p["id"] for p in (await ask(app, find_photos, english="a cat", since="2026-07-01", until="2026-07-31"))["photos"]] == [at["IMG-20260704-WA0001.jpg"]]
    assert "error" in await ask(app, find_photos, near="Antalya") and "error" in await ask(app, find_photos, since="last week") and "error" in await ask(app, find_photos)
    assert "36.9" not in json.dumps([told, near, await ask(app, documents_show, id=at["cat.jpg"])])  # its place is used here and told to nobody
    assert brings_untrusted(app.registry.get("find_photos"))  # the words on a screenshot are somebody else's


async def test_the_shared_search_shows_a_photo_only_when_it_is_close_enough(app):
    await app.documents.look()
    at = await ids(app)
    shown = [r for r in (await ask(app, find_everywhere, words="a cat"))["results"] if r["source"] == "photo"]
    assert [(r["document_id"], r["only_similar"]) for r in shown] == [(at["cat.jpg"], True)]
    assert list((await app.find.search("broken", sources=["photo"]))["unavailable"]) == ["photo"]  # named, not taken for empty
    assert [r for r in (await app.find.search("a cat", person="Can"))["results"] if r["source"] == "photo"] == []


async def test_a_picture_is_looked_at_on_this_computer_and_only_so_often(app, monkeypatch):
    await app.documents.look()
    cat, sent = (await ids(app))["cat.jpg"], []

    def answer(request):
        sent.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"message": {"content": "A red wall."}})

    real = httpx.AsyncClient
    monkeypatch.setattr("sentient.photos.httpx.AsyncClient", lambda **more: real(transport=httpx.MockTransport(answer)))
    assert (await ask(app, about_picture, id=cat, question="What is it?"))["seems_to_show"] == "A red wall."
    [(url, body)] = sent
    assert "://localhost:" in url and body["model"] == "gemma3:4b" and len(body["messages"][1]["images"]) == 1
    monkeypatch.setattr("sentient.photos.LOOKS_PER_DAY", 1)
    assert "today" in (await ask(app, about_picture, id=cat, question="And now?"))["error"] and len(sent) == 1


async def test_a_task_can_read_every_source_without_being_told_to(app):
    _, by_plugin, _ = select_tools(app.registry, [])
    assert {"find_everywhere", "open_source"} <= set(by_plugin["everything"]) and set(by_plugin["photos"]) == {"find_photos", "about_picture"}
    app.registry.set_hidden("photos", True)
    assert "photos" not in select_tools(app.registry, [])[1]
    await app.documents.look()
    assert (await find_photos.fn(app.agent.tool_context(None, "task"), english="a cat"))["photos"]


async def test_nobody_but_the_user_gets_in(app):
    await app.documents.look()
    unasked = app.agent.tool_context(None, "desktop")
    unasked.origin = "checkin"
    for ctx in (unasked, app.agent.tool_context(None, "mcp")):
        assert "error" in await find_photos.fn(ctx, english="a cat") and "error" in await about_picture.fn(ctx, id="x", question="?")


async def test_a_question_is_put_in_english_on_this_computer_and_never_read_as_an_address(app, monkeypatch):
    await app.documents.look()

    async def translate(client, url, text, language):
        assert url.startswith("http://127.0.0.1") and language == "English"
        return f"english {text}"

    app.config.signals.translator_url = "http://127.0.0.1:8791"
    monkeypatch.setattr("sentient.photos.translate", translate)
    await app.photos.search(["kedi --help https://example.org/a.jpg 2:./cat.jpg"])
    call = app.log()[-1]
    assert call["args"][-2:] == ["--", "english kedi help https example org a jpg 2 cat jpg"] and call["args"][:2] == ["--exclude", "*Sticker*"]
    assert Path(call["data"]).is_relative_to(os.environ["SENTIENT_HOME"]) and plain("-- :/.") == ""


async def test_only_the_users_screen_sees_a_picture_without_what_its_file_holds(app, tmp_path):
    await app.documents.look()
    cat = (await ids(app))["cat.jpg"]
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"
    web, mine = TestClient(door), {"Authorization": "Bearer test-token"}
    assert web.get(f"/api/photos/{cat}").status_code == 401
    answer = web.get(f"/api/photos/{cat}", headers=mine)
    with Image.open(io.BytesIO(answer.content)) as im:
        assert max(im.size) == 360 and not im.getexif()
    assert web.get("/api/photos/" + "0" * 32, headers=mine).status_code == 404
    outside = str(picture(tmp_path / "outside.jpg", "red"))
    await app.store.execute("UPDATE document_places SET path = ? WHERE doc = ?", (outside, (await ids(app))["IMG-20260704-WA0001.jpg"]))
    assert web.get(f"/api/photos/{(await ids(app))['outside.jpg']}", headers=mine).status_code == 404


async def test_new_pictures_come_from_the_phone_and_nothing_here_is_replaced(app, tmp_path, monkeypatch):
    phone, here = tmp_path / "mount/storage/emulated/0", app.folder / "x8"
    picture(phone / "DCIM/Camera/new.jpg", "green")
    picture(phone / "DCIM/Camera/old.jpg", "green")
    picture(phone / "DCIM/.thumbnails/t.jpg", "green")
    (phone / "DCIM/clip.mp4").write_bytes(b"film")
    kept = picture(here / "DCIM/Camera/old.jpg", "red").read_bytes()
    picture(here / "DCIM/Camera/deleted on the phone.jpg", "red")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "kdeconnect-cli").write_text(f'#!/bin/sh\ncase "$*" in *--id-only*) echo "$PHONES";; *--get-mount-point*) echo {tmp_path}/mount;; esac\n')
    (bin_ / "kdeconnect-cli").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    app.config.handset.device, app.config.photos.phone_into = "pixel", str(here)
    monkeypatch.setenv("PHONES", "")
    with pytest.raises(Unavailable):
        await app.photos.fetch()
    monkeypatch.setenv("PHONES", "pixel")
    if not __import__("shutil").which("rsync"):
        pytest.skip("rsync isn't installed")
    assert await app.photos.fetch() == 1 and await app.photos.fetch() == 0
    assert sorted(p.name for p in here.rglob("*") if p.is_file()) == ["deleted on the phone.jpg", "new.jpg", "old.jpg"]
    assert (here / "DCIM/Camera/old.jpg").read_bytes() == kept


def test_the_day_comes_from_the_camera_then_the_name_then_the_file(tmp_path):
    def day(name, taken=""):
        return facts(picture(tmp_path / name, "red", taken).read_bytes(), name, 1_700_000_000 * 10**9)["taken"]

    assert day("IMG_20200101.jpg", "2026:05:01 10:00:00") == "2026-05-01"
    assert day("IMG_20200101_1.jpg") == "2020-01-01" and day("a99999999.jpg") == "2023-11-14"
    assert round(km((36.9, 30.7), (41.01, 28.98))) in range(470, 490)


def test_a_photo_is_read_the_way_it_was_held(tmp_path):
    turned = Image.new("RGB", (4000, 3000), "white")
    ImageDraw.Draw(turned).rectangle((0, 0, 400, 400), fill="black")
    exif = Image.Exif()
    exif[local.TURNED] = 6  # held upright: what is shown has its left side at the top
    turned.save(tmp_path / "a.jpg", exif=exif)
    with Image.open(local.upright(tmp_path / "a.jpg", str(tmp_path))) as im:
        assert im.size == (1950, 2600) and im.getpixel((1940, 10)) < 50 and im.getpixel((10, 10)) > 200
    small = picture(tmp_path / "b.jpg", "white")
    assert local.upright(small, str(tmp_path)) == small
    (tmp_path / "c.jpg").write_bytes(b"broken")
    assert local.upright(tmp_path / "c.jpg", str(tmp_path)) == tmp_path / "c.jpg"
