"""Files on the phone and in Google Drive. Everything is made up: a folder stands in for the phone and another for Google Drive, and the
real rclone lists and fetches from them. No account and no network is used."""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sentient.app import SentientApp
from sentient.ask_tools import count_up, find_everywhere, open_source
from sentient.config.schema import FileRule
from sentient.documents import elsewhere, survey
from sentient.documents.elsewhere import allowed, source_of
from sentient.documents.tools import documents_list, documents_show
from sentient.gateway.app import create_app
from sentient.photos import KINDS, about_picture, find_photos
from sentient.signals import attachments
from sentient.worklog.readers import Unavailable
from tests.conftest import FakeProvider
from tests.test_photos import BILL, RCLIP, ask, ids, picture

pytestmark = pytest.mark.skipif(shutil.which("rclone") is None, reason="rclone isn't installed")
LETTER = "Gartenverein Beispielheim\n\nEinladung zur Versammlung im Vereinsheim am Mühlbach, bitte Kuchen mitbringen und den Schlüssel für das Gewächshaus.\n"


@pytest.fixture
async def app(config, isolated_home, tmp_path, monkeypatch):
    papers, phone, drive, bin_ = (tmp_path / n for n in ("papers", "mount/storage/emulated/0", "drive", "bin"))
    for folder in (papers, phone, drive, bin_):
        folder.mkdir(parents=True)
    (bin_ / "kdeconnect-cli").write_text(f'#!/bin/sh\ncase "$*" in *--id-only*) echo "$PHONES";; *--get-mount-point*) echo {tmp_path}/mount;; esac\n')
    (bin_ / "rclip").write_text(RCLIP.format(python=sys.executable, here=str(tmp_path)))
    for program in bin_.iterdir():
        program.chmod(0o755)
    (tmp_path / "answer.json").write_text("{}")
    monkeypatch.setenv("PATH", f"{bin_}:{os.environ['PATH']}")
    monkeypatch.setenv("PHONES", "pixel")

    def words(name, data, *_):
        if name.endswith(".jpg"):
            from PIL import Image

            with Image.open(__import__("io").BytesIO(data)) as im:
                return im.info.get("comment", b"").decode(), ""
        return data.decode(), ""

    monkeypatch.setattr(attachments, "words", words)  # the real reader has its own tests
    config.signals.enabled = True
    d = config.documents
    d.enabled, d.folders, d.phone, d.drive = True, [str(papers)], True, True
    config.photos.enabled, config.photos.program, config.handset.device = True, str(bin_ / "rclip"), "pixel"
    a = await SentientApp(config, llm=FakeProvider(), enable_background=False).start()

    async def env():
        return {"RCLONE_CONFIG_SENTIENTDRIVE_TYPE": "alias", "RCLONE_CONFIG_SENTIENTDRIVE_REMOTE": str(drive)}

    monkeypatch.setattr(a.documents.elsewhere, "drive_env", env)
    a.papers, a.phone, a.drive = papers, phone, drive
    a.fetched, real = [], elsewhere.rclone

    async def counted(*args, **more):
        if args[0] == "copyto":
            a.fetched.append(Path(args[-1]).name)
        return await real(*args, **more)

    monkeypatch.setattr(elsewhere, "rclone", counted)
    yield a
    await a.stop()


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


async def places(app) -> dict[str, str]:
    return {r["path"]: r["doc"] for r in await app.store.fetchall("SELECT path, doc FROM document_places")}


# ------------------------------------------------------------------ staying where they are
async def test_a_bill_on_the_phone_is_known_and_its_picture_is_not_copied(app, tmp_path):
    bill = picture(app.phone / "DCIM/Camera/IMG_20260503_1.jpg", "white", words=BILL)
    picture(app.phone / "DCIM/.thumbnails/t.jpg", "green")
    before, hash_ = files(tmp_path / "mount"), survey.fingerprint(str(bill))
    look = app.photos.previews() / f"{hash_}.jpg"
    (tmp_path / "answer.json").write_text(json.dumps({str(look): {KINDS["paper"][1]: 0.3, "a white sheet": 0.4}}))
    told = await app.documents.elsewhere.look("phone")
    assert (told["files"], told["read"], told["waiting"]) == (1, 1, 0)
    [found] = (await ask(app, documents_list, type="invoice"))["documents"]
    assert found["path"] == "phone:DCIM/Camera/IMG_20260503_1.jpg" and found["warranty_until"] == "2028-05-03"
    assert "W7-998-221" in (await ask(app, documents_show, id=found["id"]))["text"]
    assert [p["id"] for p in (await ask(app, find_photos, english="a white sheet"))["photos"]] == [found["id"]]  # by its preview
    assert files(tmp_path / "mount") == before and files(app.papers) == {}
    assert [p.name for p in app.photos.previews().iterdir()] == [look.name] and look.read_bytes() != bill.read_bytes()
    assert list(app.documents.elsewhere.cache().iterdir()) == []
    app.fetched.clear()
    assert (await app.documents.elsewhere.look("phone"))["read"] == 0 and app.fetched == []  # unchanged: not brought again


async def test_the_same_content_in_three_places_is_one_document_and_is_not_brought(app):
    here = write(app.papers / "letter.txt", LETTER)
    await app.documents.look()
    shutil.copy2(here, app.phone / "Download.txt")
    (app.phone / "Download").mkdir()
    shutil.move(app.phone / "Download.txt", app.phone / "Download/letter.txt")
    write(app.drive / "Verein/other name.txt", LETTER)
    for source in ("phone", "drive"):
        assert (await app.documents.elsewhere.look(source))["known_already"] == 1
    at = await places(app)
    assert set(at) == {str(here), "phone:Download/letter.txt", "drive:Verein/other name.txt"} and len(set(at.values())) == 1 and app.fetched == []
    here.unlink()  # away here says nothing about the others
    await app.documents.look()
    assert set(await places(app)) == {"phone:Download/letter.txt", "drive:Verein/other name.txt"}
    assert (await ask(app, documents_list, words="Gewächshaus"))["of"] == 1 and (app.drive / "Verein/other name.txt").exists()


async def test_changed_moved_and_gone_in_drive(app):
    write(app.drive / "a.txt", LETTER)
    write(app.drive / "b.txt", BILL)
    await app.documents.elsewhere.look("drive")
    at = await places(app)
    (app.drive / "a.txt").rename(app.drive / "moved.txt")
    write(app.drive / "b.txt", BILL + "Nachtrag: Lieferung erst im Juni, bitte beachten.\n")
    await app.documents.elsewhere.look("drive")
    now = await places(app)
    assert now == {"drive:moved.txt": at["drive:a.txt"], "drive:b.txt": at["drive:b.txt"]}
    assert (await app.documents.one(now["drive:b.txt"]))["versions"] == 2 and "Nachtrag" in await app.documents.text(now["drive:b.txt"])
    (app.drive / "moved.txt").unlink()
    await app.documents.elsewhere.look("drive")
    assert set(await places(app)) == {"drive:b.txt"}


async def test_the_files_of_a_program_are_no_papers(app):
    for name in ("shop/manage.py", "shop/static/theme/read.txt", "shop 2/letter.txt", "package.json", "letter.txt"):
        write(app.drive / name, LETTER + name)
    await app.documents.elsewhere.look("drive")
    assert set(await places(app)) == {"drive:shop 2/letter.txt", "drive:letter.txt"}


async def test_a_source_out_of_reach_loses_nothing_and_is_named(app, monkeypatch):
    write(app.phone / "Documents/letter.txt", LETTER)
    await app.documents.elsewhere.round()
    monkeypatch.setenv("PHONES", "")
    await app.documents.elsewhere.round()
    assert "phone:Documents/letter.txt" in await places(app)
    told = await ask(app, find_everywhere, words="Gewächshaus")
    assert [r["document_id"] for r in told["results"] if r["source"] == "document"] == [(await places(app))["phone:Documents/letter.txt"]]
    assert "isn't in reach" in told["may_be_missing"]["the files on the phone"] and "Google Drive" not in told["may_be_missing"]
    monkeypatch.setenv("PHONES", "pixel")
    await app.documents.elsewhere.round()
    assert "may_be_missing" not in await ask(app, find_everywhere, words="Gewächshaus")
    await app.store.set_meta("documents.seen.drive", (datetime.now(UTC) - timedelta(days=3)).isoformat())
    assert "Last seen" in (await ask(app, documents_list))["may_be_missing"]["Google Drive"]


async def test_a_source_that_suddenly_shows_nothing_is_not_taken_for_empty(app, monkeypatch):
    monkeypatch.setattr(elsewhere, "EMPTY", 1)
    for n in "ab":
        write(app.drive / f"{n}.txt", LETTER + n * 20)
    await app.documents.elsewhere.look("drive")
    for p in app.drive.iterdir():
        p.unlink()
    with pytest.raises(Unavailable):
        await app.documents.elsewhere.look("drive")
    assert len(await places(app)) == 2


async def test_what_was_cut_off_is_read_later_and_nothing_stays_behind(app, monkeypatch):
    write(app.drive / "a.txt", LETTER)
    left = app.documents.elsewhere.cache() / "tmpabc"
    write(left / "0/secret.txt", "left by a crash")
    app.documents.elsewhere.clear()
    assert not left.exists()
    real = app.documents.read_copies

    async def crash(here):
        raise RuntimeError("stopped")

    monkeypatch.setattr(app.documents, "read_copies", crash)
    with pytest.raises(RuntimeError):
        await app.documents.elsewhere.look("drive")
    assert list(app.documents.elsewhere.cache().iterdir()) == []
    monkeypatch.setattr(app.documents, "read_copies", real)
    await app.documents.elsewhere.look("drive")
    assert (await ask(app, documents_list, words="Gewächshaus"))["of"] == 1


async def test_while_the_user_works_only_a_few_are_brought(app, monkeypatch):
    for n in range(5):
        write(app.drive / f"{n}.txt", f"{LETTER} Nummer {n}")
    monkeypatch.setattr(elsewhere, "BUSY", 2)
    monkeypatch.setattr(type(app.signals), "user_away", property(lambda _: False))
    told = await app.documents.elsewhere.look("drive")
    assert (told["read"], told["waiting"]) == (2, 3) and "3 files" in (await app.documents.elsewhere.stale())["Google Drive"]


async def test_the_original_opens_from_where_it_lies(app, monkeypatch):
    write(app.drive / "Verein/letter.txt", LETTER)
    await app.documents.elsewhere.look("drive")
    doc = (await places(app))["drive:Verein/letter.txt"]
    name, data = await app.documents.elsewhere.original(doc)
    assert (name, data.decode()) == ("letter.txt", LETTER) and list(app.documents.elsewhere.cache().iterdir()) == []
    door = create_app(app)
    door.state.sentient, door.state.token = app, "test-token"
    web = TestClient(door)
    assert web.get(f"/api/documents/{doc}/file").status_code == 401

    async def away(_):
        raise Unavailable("Google Drive isn't connected.")

    monkeypatch.setattr(app.documents.elsewhere, "original", away)
    assert web.get(f"/api/documents/{doc}/file", headers={"Authorization": "Bearer test-token"}).status_code == 503


# ------------------------------------------------------------------ four permissions
def test_the_four_permissions_stand_for_themselves():
    assert allowed([], "/home/x/a.pdf") == {"read": True, "index": True, "to_google": False, "to_claude": True}
    rules = [FileRule(where="drive:*", to_claude=False), FileRule(where="drive:Firma", read=False), FileRule(where="*passport*", index=False), FileRule(where="~/Papers", to_google=True)]
    assert allowed(rules, "drive:a.pdf") == {"read": True, "index": True, "to_google": False, "to_claude": False}
    assert not allowed(rules, "drive:Firma/b.pdf")["read"] and allowed(rules, "drive:Firmament/b.pdf")["read"]
    assert allowed(rules, str(Path.home() / "Papers/2026/a.pdf"))["to_google"] and not allowed(rules, str(Path.home() / "Papers/passport.jpg"))["index"]
    assert source_of("phone:a") == "phone" and source_of("/home/phone:a") == "" and source_of("C:/a") == ""


async def test_what_may_not_go_to_a_model_elsewhere_is_found_here_and_said_nowhere(app):
    bill = write(app.papers / "Health/bill.txt", BILL)
    await app.documents.look()
    doc = (await places(app))[str(bill)]
    ref = next(r["ref"] for r in (await ask(app, find_everywhere, words="Waschmaschine"))["results"] if r["source"] == "document")
    app.config.documents.rules = [FileRule(where=f"{app.papers}/Health", to_claude=False)]
    told = [await ask(app, find_everywhere, words="Waschmaschine"), await ask(app, documents_list, type="invoice"), await ask(app, documents_show, id=doc), await ask(app, open_source, ref=ref),
            await ask(app, count_up, what="spending"), await ask(app, about_picture, id=doc, question="?")]
    assert told[0]["kept_back"] >= 1 and told[1]["kept_back_by_the_users_rules"] == 1 and told[2]["document"]["id"] == doc
    for secret in ("Waschmaschine", "W7", "499", "bill.txt", "Technikhaus"):
        assert secret not in json.dumps(told, ensure_ascii=False)
    assert (await app.documents.listed(words="Waschmaschine"))["of"] == 1  # the user's own window still finds it


async def test_a_rule_made_later_empties_the_index_and_taking_it_back_fills_it(app):
    write(app.drive / "Firma/a.txt", LETTER)
    await app.documents.elsewhere.look("drive")
    doc = (await places(app))["drive:Firma/a.txt"]
    app.config.documents.rules = [FileRule(where="drive:Firma", index=False)]
    await app.documents.look()
    r = await app.store.fetchone("SELECT state, why FROM documents WHERE id = ?", (doc,))
    assert (r["state"], r["why"]) == ("kept_out", "rule") and await app.documents.text(doc) == ""
    assert await app.documents.words.fetchall("SELECT * FROM pieces") == []
    app.config.documents.rules = []
    await app.documents.look()
    await app.documents.elsewhere.look("drive")
    assert "Gewächshaus" in await app.documents.text(doc)
    app.config.documents.rules = [FileRule(where="drive:Firma", read=False)]
    await app.documents.elsewhere.look("drive")
    assert await places(app) == {} and (app.drive / "Firma/a.txt").exists()


async def test_an_identity_paper_on_the_phone_leaves_no_look_and_no_words(app, tmp_path):
    card = picture(app.phone / "DCIM/IMG_1.jpg", "orange", words="Some words that stand on the card and say who it is and where they live now")
    look = app.photos.previews() / f"{survey.fingerprint(str(card))}.jpg"
    (tmp_path / "answer.json").write_text(json.dumps({str(look): {KINDS["identity"][0]: 0.3}}))
    await app.documents.elsewhere.look("phone")
    doc = (await ids(app))["IMG_1.jpg"]
    assert (await app.store.fetchone("SELECT state, why FROM documents WHERE id = ?", (doc,)))["why"] == "identity"
    assert not look.exists() and await app.documents.text(doc) == "" and await app.photos.file(doc) is None


# ------------------------------------------------------------------ the archive
async def test_only_what_a_rule_allows_and_nothing_speaks_against_goes_to_google(app):
    write(app.papers / "ok/letter.txt", LETTER)
    write(app.papers / "ok/second copy.txt", LETTER)
    write(app.papers / "ok/login.txt", "Hallo Can, hier die Zugangsdaten für das Portal der Hausverwaltung: Passwort: Gx7!kk2PqA bitte nicht weitergeben")
    write(app.papers / "ok/short.txt", "x")
    picture(app.papers / "ok/people.jpg", "red")
    write(app.papers / "private.txt", LETTER + "privat")
    await app.documents.look()
    assert (await app.documents.archive.overview())["ready"] == 0  # nothing goes without a rule
    app.config.documents.rules = [FileRule(where=f"{app.papers}/ok", to_google=True)]
    told = await app.documents.archive.overview()
    assert told["ready"] == 1 and told["held"]["already_there"] == 1 and told["held"]["no_rule"] == 1 and sum(told["held"].values()) == 5
    before = files(app.papers)
    assert await app.documents.archive.send() == {"sent": 1}
    [there] = files(app.drive)
    assert there.startswith("Sentient Archive/files/") and there.endswith("ok/letter.txt") and files(app.papers) == before
    assert await app.documents.archive.send() == {}
    await app.documents.elsewhere.look("drive")
    assert not any(p.startswith("drive:") for p in await places(app))  # its own copies aren't listed as new papers


async def test_the_archive_keeps_every_version_spreads_no_deletion_and_settles_no_conflict(app):
    app.config.documents.rules = [FileRule(where=str(app.papers), to_google=True)]
    paper = write(app.papers / "letter.txt", LETTER)
    await app.documents.look()
    await app.documents.archive.send()
    write(paper, LETTER + "Die Versammlung wurde auf Mai verschoben.\n")
    await app.documents.look()
    assert await app.documents.archive.send() == {"sent": 1}
    kept = files(app.drive)
    assert sorted(v.decode() for v in kept.values()) == [LETTER, LETTER + "Die Versammlung wurde auf Mai verschoben.\n"] and any("older versions" in k for k in kept)
    paper.unlink()
    await app.documents.look()
    await app.documents.archive.send()
    assert files(app.drive) == kept
    write(paper, LETTER + "Ganz neu geschrieben, und zwar auf diesem Rechner hier.\n")
    current = next(app.drive / k for k in kept if "/files/" in k)
    current.write_text("edited in Google Drive")
    await app.documents.look()
    assert await app.documents.archive.send() == {"changed_there": 1} and current.read_text() == "edited in Google Drive"


async def test_nothing_is_sent_when_the_archive_is_off_or_google_is_away(app, monkeypatch):
    app.config.documents.rules = [FileRule(where=str(app.papers), to_google=True)]
    write(app.papers / "letter.txt", LETTER)
    await app.documents.look()
    await app.documents.elsewhere.round()
    assert files(app.drive) == {}

    async def away():
        raise Unavailable("Google Drive isn't connected.")

    app.config.documents.archive = True
    monkeypatch.setattr(app.documents.elsewhere, "drive_env", away)
    await app.documents.elsewhere.round()
    assert "isn't connected" in app.documents.elsewhere.last["archive"]["why"] and (await app.documents.archive.overview())["sent"] == 0
    assert date.today()
