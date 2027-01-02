"""Text out of what :func:`extract_text` can't read: pictures of text, scanned pages, spreadsheets, slides and
recordings. Programs on this computer do it (tesseract, poppler, ffmpeg); no model provider sees the file."""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from PIL import Image, ImageOps

from sentient.files.extract import MAX_UNPACKED, extract_text, is_image

# the parts of a file that hold its words
OFFICE = {
    ".xlsx": r"xl/(sharedStrings|worksheets/sheet\d+)\.xml", ".pptx": r"ppt/(slides|notesSlides)/\w+\d+\.xml",
    ".odt": r"content\.xml", ".ods": r"content\.xml", ".odp": r"content\.xml",
}
SOUND = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".mp4", ".mkv", ".webm", ".mov"}
LANGUAGES = ("tur", "deu", "eng")
FEW_WORDS, MAX_PAGES = 10, 10
OCR_S, SOUND_S = 90, 1800
EDGE, TURNED = 2600, 274  # a page at 200 dots an inch is smaller; the note in a file that says how a camera was held


class Unreadable(ValueError):
    """The file gave no text. The message is a plain sentence."""


def read_text(path: Path, *, transcribe: list[str] | None = None, max_chars: int = 200_000) -> str:
    """The words in a file. ``transcribe`` is the command that writes down a recording, "{file}" standing for it."""
    path = path.expanduser().resolve()  # an absolute path is never taken for an option
    if not path.is_file():
        raise Unreadable("There is no such file.")
    kind = path.suffix.lower()
    if is_image(path) or kind in (".tif", ".tiff"):
        text = picture(path)
    elif kind in OFFICE:
        text = office(path)
    elif kind in SOUND:
        text = recording(path, transcribe or [])
    else:
        try:
            text = extract_text(path, max_chars)
        except Exception as exc:  # each format's parser raises its own
            raise Unreadable(str(exc) if isinstance(exc, ValueError) else f"The file is damaged or protected ({type(exc).__name__}).") from exc
        if kind == ".pdf" and len(re.findall(r"\w{3,}", re.sub(r"\[page \d+\]", "", text))) < FEW_WORDS:
            text = scanned(path)
    return text[:max_chars].strip()


def picture(path: Path) -> str:
    have = _run(["tesseract", "--list-langs"], 10).split()
    languages = "+".join(n for n in LANGUAGES if n in have)
    if not languages:
        raise Unreadable("tesseract has no language to read with.")
    with tempfile.TemporaryDirectory() as folder:
        return _run(["tesseract", str(upright(path, folder)), "-", "-l", languages, "--psm", "3"], OCR_S)


def upright(path: Path, folder: str) -> Path:
    """The picture as a person sees it. tesseract passes over the note that says it lies on its side, as most photos of a phone do,
    and fails on very large ones."""
    try:
        with Image.open(path) as im:
            if im.getexif().get(TURNED, 1) in (0, 1) and max(im.size) <= EDGE:
                return path
            im.draft("L", (EDGE, EDGE))
            turned = ImageOps.exif_transpose(im).convert("L")
        turned.thumbnail((EDGE, EDGE))
        turned.save(out := Path(folder) / "upright.png")
        return out
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return path  # tesseract knows kinds that Pillow doesn't


def scanned(path: Path) -> str:
    """A PDF without words is a picture of paper."""
    with tempfile.TemporaryDirectory() as folder:
        _run(["pdftoppm", "-r", "200", "-gray", "-l", str(MAX_PAGES), "-png", str(path), f"{folder}/page"], 120)
        return "\n\n".join(picture(p) for p in sorted(Path(folder).glob("*.png")))


def office(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            names = sorted((n for n in archive.namelist() if re.fullmatch(OFFICE[path.suffix.lower()], n)),
                           key=lambda n: [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", n)])
            if sum(archive.getinfo(n).file_size for n in names) > MAX_UNPACKED:
                raise Unreadable("The file unpacks to far more than a document holds.")
            parts = {n: archive.read(n).decode("utf-8", errors="replace") for n in names}
    except zipfile.BadZipFile:
        raise Unreadable("The file is damaged or protected.") from None
    if path.suffix.lower() == ".xlsx":
        return _sheets(parts)
    return "\n\n".join(_words(text) for text in parts.values())


def _words(markup: str) -> str:
    markup = re.sub(r"</(?:a:p|text:p|text:h|table:table-row)>|<text:line-break/>", "\n", markup)
    markup = re.sub(r"</table:table-cell>", " | ", markup)
    text = html.unescape(re.sub(r"<[^>]+>", "", markup))
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"[ \t\xa0]+", " ", text)).strip()


def _sheets(parts: dict[str, str]) -> str:
    """Row by row: a cell holds its value, or the number of a text that is kept apart."""
    shared = parts.pop("xl/sharedStrings.xml", "")
    texts = ["".join(html.unescape(t) for t in re.findall(r"<t(?: [^>]*)?>([^<]*)</t>", re.sub(r"(?s)<rPh.*?</rPh>", "", item)))
             for item in re.findall(r"(?s)<si>(.*?)</si>", shared)]
    out = []
    for sheet in parts.values():
        for row in re.findall(r"(?s)<row[ >].*?</row>", sheet):
            cells = []
            for kind, inner in re.findall(r"(?s)<c(?= |>)([^>]*[^/>])?>(.*?)</c>", row):
                if m := re.search(r"<v>([^<]*)</v>", inner):
                    index = int(m[1]) if 't="s"' in kind and m[1].isdigit() else None
                    cells.append(html.unescape(m[1]) if index is None else texts[index] if index < len(texts) else "")
                else:
                    cells.append("".join(html.unescape(t) for t in re.findall(r"<t(?: [^>]*)?>([^<]*)</t>", inner)))
            if any(c.strip() for c in cells):
                out.append(" | ".join(cells))
        out.append("")
    return "\n".join(out)


def recording(path: Path, transcribe: list[str]) -> str:
    if not any("{file}" in part for part in transcribe):
        raise Unreadable("No program to write down recordings is set (voice.transcribe_command).")
    with tempfile.TemporaryDirectory() as folder:
        sound = f"{folder}/sound.wav"
        _run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ar", "16000", "-ac", "1", sound], 300)
        return _run([part.replace("{file}", sound) for part in transcribe], SOUND_S)


def _run(command: list[str], timeout: int) -> str:
    """With low priority: reading a file may take its time, the user's own work may not."""
    name = Path(command[0]).name
    if shutil.which(command[0]) is None:
        raise Unreadable(f"{name} isn't installed.")
    nice = ["nice", "-n", "15"] if shutil.which("nice") else []
    try:
        done = subprocess.run([*nice, *command], capture_output=True, text=True, errors="replace", timeout=timeout, env={**os.environ, "OMP_THREAD_LIMIT": "2"})
    except subprocess.TimeoutExpired:
        raise Unreadable(f"{name} took longer than {timeout} seconds.") from None
    if done.returncode:
        raise Unreadable(f"{name} couldn't read it (code {done.returncode}).")
    return done.stdout


def _main(path: str, seconds: str, memory: str, max_chars: str = "20000") -> None:
    """For a file from outside: in a process of its own with little priority, time, memory and disk."""
    try:
        import resource

        os.nice(15)
        for what, most in ((resource.RLIMIT_CPU, int(seconds)), (resource.RLIMIT_AS, int(memory)), (resource.RLIMIT_FSIZE, 200_000_000)):
            resource.setrlimit(what, (most, most))
    except ImportError:  # Windows: only the parent's clock limits it
        pass
    try:
        text = read_text(Path(path), max_chars=int(max_chars))
    except (Unreadable, MemoryError):
        raise SystemExit(1) from None
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))


if __name__ == "__main__":
    _main(*sys.argv[1:5])
