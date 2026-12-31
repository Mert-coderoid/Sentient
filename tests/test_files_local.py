"""Reading pictures, scans, sheets, slides and recordings with programs on this computer."""

from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

import pytest

from sentient.files.local import Unreadable, read_text


def packed(path: Path, **parts: str) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name, text in parts.items():
            z.writestr(name.replace("__", "/") + ".xml", text)
    return path


def test_a_sheet_is_read_row_by_row(tmp_path):
    book = packed(tmp_path / "a.xlsx", **{
        "xl__sharedStrings": '<sst><si><t>Lime</t></si><si><r><t>Gra</t></r><r><t xml:space="preserve">vel &amp; sand</t></r></si></sst>',
        "xl__worksheets__sheet1": '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" s="2"/><c r="C1"><v>12.5</v></c></row>'
                                  '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="B2" t="inlineStr"><is><t>new</t></is></c></row>'})
    assert read_text(book) == "Lime | 12.5\nGravel & sand | new"


def test_slides_come_in_their_order(tmp_path):
    slides = {f"ppt__slides__slide{n}": f"<a:p><a:r><a:t>Slide {n}</a:t></a:r></a:p>" for n in (10, 2, 1)}
    assert read_text(packed(tmp_path / "a.pptx", **slides)).split("\n\n") == ["Slide 1", "Slide 2", "Slide 10"]


def test_what_cannot_be_read_says_so(tmp_path):
    (tmp_path / "a.xlsx").write_bytes(b"no archive")
    (tmp_path / "a.pdf").write_bytes(b"no pdf")
    (tmp_path / "a.bin").write_bytes(b"x")
    (tmp_path / "a.mp3").write_bytes(b"x")
    for name in ("a.xlsx", "a.pdf", "a.bin", "a.mp3", "gone.txt"):
        with pytest.raises(Unreadable):
            read_text(tmp_path / name)


@pytest.mark.skipif(not (shutil.which("tesseract") and shutil.which("pdftoppm")), reason="needs tesseract and poppler")
def test_a_picture_and_a_scan_give_their_words(tmp_path):
    from PIL import Image, ImageDraw, ImageFont

    page = Image.new("RGB", (1240, 400), "white")
    ImageDraw.Draw(page).text((60, 120), "Garden plan 2026", fill="black", font=ImageFont.load_default(size=72))
    page.save(tmp_path / "a.png")
    page.save(tmp_path / "a.pdf", resolution=150)
    try:
        assert "2026" in read_text(tmp_path / "a.png") and "2026" in read_text(tmp_path / "a.pdf")
    except Unreadable as exc:
        if "language" in str(exc):
            pytest.skip("tesseract has none of the languages")
        raise


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_recording_goes_to_the_program_that_was_set(tmp_path):
    import wave

    with wave.open(str(tmp_path / "a.wav"), "wb") as w:
        w.setparams((1, 2, 8000, 0, "NONE", ""))
        w.writeframes(b"\0\0" * 800)
    say = [sys.executable, "-c", "import sys, wave; print('rate', wave.open(sys.argv[1]).getframerate())", "{file}"]
    assert read_text(tmp_path / "a.wav", transcribe=say) == "rate 16000"
