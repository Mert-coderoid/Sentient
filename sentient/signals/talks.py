"""What the user typed to coding assistants, each message once.

A transcript only grows at its end, so its place is kept and only what follows is read. A place that no longer fits (the
file was rewritten, compacted or packed) is looked for again from the day reading began, and the messages' own ids keep
what is known from counting twice. Who said something is taken from the file, never guessed: the assistant's words are
kept only as what a message answers."""

from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from sentient.migrate import exports
from sentient.outgoing.secret_text import mask
from sentient.worklog.readers import Projects, Unavailable, hide

SOURCES = ("claude_code", "codex")
PIECE_CHARS = 400        # a longer message is read in pieces of whole lines
BEFORE_CHARS = 300       # of what a message answers: a question or proposal stands at the end
QUESTION_WORDS = 25
EXCERPT_CHARS = 400
SHORT_WORDS = 12         # a message this short says little without what it answers
ANCHOR_BYTES = 200
UNPACK_TIMEOUT_S = 60
WORK_STEPS, WORK_SHARE = 3, 0.8
_STEP = 4_000_000
_PASTED = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.DOTALL)
_CD = re.compile(r"(?:^|[;&|]\s*)cd\s+[\"']?([~/][^\s\"';&|]*)")
_MARKS = re.compile(r"\[(?:pasted|mail|hidden|image[^\]]*)\]", re.IGNORECASE)


@dataclass
class Place:
    """How far a transcript was read."""

    session: str
    path: str = ""
    size: int = 0
    stamp: int = 0
    offset: int = 0
    anchor: str = ""   # what stands right before ``offset``
    cwd: str = ""
    before: str = ""   # the assistant's last words so far
    work: str = ""     # the project the assistant's work went into, when it isn't the session's own folder
    steps: str = "{}"  # its work since the last message, by project: a look may come in the middle of it


@dataclass
class Said:
    id: str
    session: str
    source: str
    project: str
    at: str
    text: str          # without secrets, copied mails and pasted passages; "" when it was sifted out
    before: str
    path: str
    sifted: str = ""   # why no model needs to see it
    way: str = "typed"  # typed | queued (while the assistant worked) | choice (an option the user picked)

    @property
    def mark(self) -> str:
        return hashlib.sha1(self.text.encode()).hexdigest()[:16]


@dataclass
class Talk:
    said: list[Said] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    failed: int = 0


def pieces(text: str) -> list[str]:
    """``text`` in passages of whole lines; a longer line is split between sentences."""
    parts = [s for line in text.splitlines() if line.strip()
             for s in ([line.strip()] if len(line) <= PIECE_CHARS else re.split(r"(?<=[.!?;])\s+", line.strip()))]
    out: list[str] = []
    for part in parts:
        for bit in [part[i:i + PIECE_CHARS] for i in range(0, len(part), PIECE_CHARS)]:
            if out and len(out[-1]) + len(bit) < PIECE_CHARS:
                out[-1] += f"\n{bit}"
            else:
                out.append(bit)
    return out


def last_words(text: str) -> str:
    """The end of an assistant's message, from the start of a sentence."""
    text = " ".join(hide(text[-8 * BEFORE_CHARS:]).split())
    if len(text) <= BEFORE_CHARS:
        return text
    cut = text[-BEFORE_CHARS:]
    start = re.search(r"[.!?:]\s", cut[:BEFORE_CHARS // 2])
    return cut[start.end():] if start else cut


def read(projects: Projects, source: str, folder: str, places: dict[str, Place], start: datetime) -> Talk:
    """The messages since ``start`` that weren't read yet, and how far each transcript is read now."""
    base = Path(folder).expanduser()
    if not base.is_dir():
        raise Unavailable(f"{source} has no sessions on this computer.")
    out = Talk()
    for session, path in sorted(_transcripts(source, base).items()):
        try:
            info = path.stat()
            place = places.get(session)
            if (place.path, place.size, place.stamp) == (str(path), info.st_size, info.st_mtime_ns) if place else info.st_mtime < start.timestamp():
                continue
            said, place = _follow(projects, source, path, place or Place(session), start)
        except (OSError, Unavailable):  # removed while we looked, or it can't be unpacked: tried again at the next look
            out.failed += 1
            continue
        out.said += said
        out.places.append(replace(place, path=str(path), size=info.st_size, stamp=info.st_mtime_ns))
    return out


def _transcripts(source: str, base: Path) -> dict[str, Path]:
    if source == "claude_code":  # sub-agents write to folders further down
        return {f"{source}:{p.parent.name}/{p.stem}": p for p in base.glob("*/*.jsonl")}
    # Codex packs older ones; while both exist the plain one is current
    return {f"{source}:{p.name.split('.jsonl')[0]}": p for ending in ("jsonl.zst", "jsonl") for p in base.rglob(f"rollout-*.{ending}")}


def _open(path: Path) -> BinaryIO:
    if path.suffix != ".zst":
        return path.open("rb")
    try:
        return io.BytesIO(subprocess.run(["zstd", "-dcq", str(path)], capture_output=True, timeout=UNPACK_TIMEOUT_S, check=True).stdout)
    except FileNotFoundError:
        raise Unavailable("zstd isn't installed.") from None
    except subprocess.SubprocessError as exc:
        raise Unavailable(f"zstd failed ({type(exc).__name__}).") from None


def _anchor(handle: BinaryIO, offset: int) -> str:
    handle.seek(max(0, offset - ANCHOR_BYTES))
    return hashlib.sha1(handle.read(min(offset, ANCHOR_BYTES))).hexdigest()


def _follow(projects: Projects, source: str, path: Path, place: Place, start: datetime) -> tuple[list[Said], Place]:
    entries: Callable[[bytes], Iterator[dict]] = _claude if source == "claude_code" else _codex
    said: list[Said] = []
    with _open(path) as handle:
        size = handle.seek(0, io.SEEK_END)
        offset, cwd, before, spoken, work, touched = place.offset, place.cwd, place.before, "", place.work, Counter(json.loads(place.steps))
        if not offset or offset > size or _anchor(handle, offset) != place.anchor:
            offset, before, work, touched = _since(handle, size, start), "", "", Counter()
        handle.seek(offset)
        for raw in handle:
            if not raw.endswith(b"\n"):
                break  # still being written
            offset += len(raw)
            for e in entries(raw):
                cwd = e.get("cwd") or cwd
                if "spoken" in e:
                    spoken = e["spoken"]
                touched.update(p for t in e.get("touched", ()) if (p := projects.of(Path(t).expanduser())))
                if "id" not in e or datetime.fromisoformat(e["at"]) < start:
                    continue
                if spoken:
                    before, spoken = last_words(spoken), ""
                work, touched = worked_on(touched, projects.of(cwd) if cwd else "", work), Counter()
                said.append(_said(projects, source, place.session, str(path), cwd, e, before, work))
        if spoken:
            before = last_words(spoken)
        project = projects.of(cwd) if cwd else ""
        # what a private project is about isn't written down
        return said, replace(place, offset=offset, anchor=_anchor(handle, offset), cwd=cwd, before=before if projects.is_shared(project) else "",
                             work=work, steps=json.dumps(touched))


def worked_on(touched: Counter, own: str, known: str) -> str:
    """The project nearly all of the assistant's work since the last message went into: a session opened in one folder
    can be about another. Too little to tell keeps what was ``known``; "" is the session's ``own`` folder."""
    if touched.total() < WORK_STEPS:
        return known
    most, n = touched.most_common(1)[0]
    return most if most != own and n >= WORK_SHARE * touched.total() else ""


def _since(handle: BinaryIO, size: int, start: datetime) -> int:
    """A place before the first entry of ``start``, found from the end: transcripts reach hundreds of megabytes."""
    step = _STEP
    while step < size:
        handle.seek(size - step)
        handle.readline()
        while (at := handle.tell()) < size:
            m = re.search(rb'"timestamp":\s*"([^"]+)"', handle.readline())
            if m:
                try:
                    if datetime.fromisoformat(m[1].decode()) < start:
                        return at
                    break
                except ValueError:
                    continue
        step *= 2
    return 0


def _said(projects: Projects, source: str, session: str, path: str, cwd: str, e: dict, before: str, work: str = "") -> Said:
    text, before = _PASTED.sub("[pasted]", e["text"]).strip(), last_words(e["before"]) if e.get("before") else before
    own = projects.of(cwd) if cwd else ""
    project = work or own
    out = Said(e["id"], session, source, project, datetime.fromisoformat(e["at"]).astimezone(UTC).isoformat(), "", "", path, way=e.get("way", "typed"))
    if not projects.is_shared(own) or not projects.is_shared(project) or projects.mentions_private(e["text"], before):
        return replace(out, project="", sifted="private")
    if re.match(r"/[\w:-]+(\s|$)|!\s*\S", text) or re.match(r"<[a-z-]+>", text):
        return replace(out, sifted="command")
    text = hide(text).strip()
    if not re.search(r"\w", _MARKS.sub("", text)):
        return replace(out, sifted="only_pasted" if text else "empty")
    if not re.search(r"[^\W\d_]{2}", text) and len(re.findall(r"\d", text)) >= 4:
        return replace(out, sifted="only_a_number")  # a code to sign in or pair with, more often than not
    if len(text.split()) <= QUESTION_WORDS and re.fullmatch(r"(?:(?:[^.!?,;\n]|[.,](?=\S))+\?+)+\s*", text):
        return replace(out, sifted="question")  # it asks and says nothing: no decision, promise or wish stands in it
    if len(text.split()) <= 2 and not before:
        return replace(out, sifted="answers_nothing_known")
    return replace(out, text=text, before=before)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(str(b["text"]) for b in content or [] if isinstance(b, dict) and b.get("text"))


def _load(raw: bytes) -> dict:
    try:
        entry = json.loads(raw)
    except ValueError:
        return {}
    return entry if isinstance(entry, dict) else {}


def _claude(raw: bytes) -> Iterator[dict]:
    speaks, types = b'"type":"text"' in raw, b'"human"' in raw or b'"answers"' in raw
    works = b'"tool_use"' in raw and (b'"file_path"' in raw or b'"command"' in raw)
    if not (speaks or types or works):
        return
    d = _load(raw)
    if any(d.get(k) for k in ("isSidechain", "isMeta", "isCompactSummary")) or not d.get("timestamp"):
        return
    message, about = d.get("message") or {}, {"at": d["timestamp"], "cwd": d.get("cwd") or ""}
    if d.get("type") == "assistant":
        if text := _text([b for b in message.get("content") or [] if isinstance(b, dict) and b.get("type") == "text"]).strip():
            yield about | {"spoken": text}
        if works:
            yield about | {"touched": _touched(message.get("content") or [])}
    elif d.get("type") == "attachment":  # typed while the assistant was at work
        a = d.get("attachment") or {}
        if a.get("type") == "queued_command" and (a.get("origin") or {}).get("kind") == "human" and not a.get("isMeta"):
            yield about | {"id": a.get("source_uuid") or d["uuid"], "text": _text(a.get("prompt")), "way": "queued"}
    elif d.get("type") == "user":
        result = d.get("toolUseResult")
        if (d.get("origin") or {}).get("kind") == "human":
            yield about | {"id": d["uuid"], "text": _text(message.get("content"))}
        elif isinstance(result, dict) and isinstance(result.get("answers"), dict):
            for i, (question, answer) in enumerate(result["answers"].items()):
                chosen = ", ".join(map(str, answer)) if isinstance(answer, list) else str(answer)
                yield about | {"id": f"{d['uuid']}:{i}", "text": chosen, "before": str(question), "way": "choice"}


def _touched(content: list) -> list[str]:
    """The files the assistant wrote and the folders it ran commands in."""
    used = [(b.get("name"), b.get("input") or {}) for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
    return [str(i["file_path"]) for name, i in used if name in ("Edit", "Write") and i.get("file_path")] + [
        m[1] for name, i in used if name == "Bash" and (m := _CD.search(str(i.get("command") or "")))]


def _codex(raw: bytes) -> Iterator[dict]:
    if not any(k in raw for k in (b'"session_meta"', b'"turn_context"', b'"UserMessage"', b'"AgentMessage"')):
        return
    d = _load(raw)
    payload = d.get("payload") or {}
    if d.get("type") in ("session_meta", "turn_context"):
        yield {"cwd": payload.get("cwd") or ""}
    elif payload.get("type") == "item_completed":
        item = payload.get("item") or {}
        if item.get("type") == "AgentMessage" and _text(item.get("content")).strip():
            yield {"spoken": _text(item["content"]), "at": d.get("timestamp") or ""}
        elif item.get("type") == "UserMessage" and d.get("timestamp"):
            yield {"id": str(item.get("id")), "at": d["timestamp"], "text": _text(item.get("content"))}


# ---------------------------------------------------------------- looking something up in old sessions
def _fold(text: str) -> str:
    """For comparing: no case, accents or dots, so that "Sirket" finds "Şirket"."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.replace("ı", "i").replace("İ", "i").replace("ß", "ss").casefold()) if not unicodedata.combining(c))


def search(projects: Projects, folders: dict[str, str], words: str, *, since: datetime | None = None, project: str = "",
           private: bool = False, limit: int = 10, exported: dict[str, str] | None = None, exported_shared: Collection[str] = (), others: Iterable[str] = ()) -> dict:
    """What the user typed and the assistant's last words before each message that hold ``words``, the most words and the
    newest first. The transcripts are read where they are, when asked: there is no index and nothing is written down.
    ``held_back`` counts what a private project holds, unless ``private``. ``exported``: where the exports of the user's chats
    with ChatGPT and Claude lie. They belong to no project, so all of one are held back until the user shares it (``exported_shared``).
    ``others``: the same in other words; what holds the largest part of any of them comes first."""
    ways = [way for w in (words, *others) if (way := list(dict.fromkeys(_fold(w).split())))]
    terms = ways[0] if ways else []
    out: dict[str, Any] = {"found": [], "held_back": 0, "sessions": 0, "unreadable": 0}
    hits: list[tuple[float, str, dict]] = []
    wanted = projects.named(project).lower() if project else ""

    def look(source: str, session: str, turns: Iterable[tuple[str, str, str, str]]) -> None:
        for who, at, cwd, text in turns:
            folded = _fold(text)
            matched = max(([t for t in way if t in folded] for way in ways), key=len)
            if not matched or (since and datetime.fromisoformat(at) < since):
                continue
            name = projects.of(cwd) if cwd else ""
            if wanted and name.lower() != wanted:
                continue
            shared = source in exported_shared if source in exports.EXPORTED else projects.is_shared(name)
            if not private and (not shared or projects.mentions_private(text)):
                out["held_back"] += 1
                continue
            hits.append((len(matched), at, {"day": at[:10], "project": name, "source": source, "session": session, "who": who, "text": (text, folded.find(matched[0]), matched)}))

    for source, folder in folders.items() if terms else ():
        base = Path(folder).expanduser()
        for session, path in _transcripts(source, base).items() if folder and base.is_dir() else ():
            try:
                if since and path.stat().st_mtime < since.timestamp():
                    continue
                out["sessions"] += 1
                look(source, session.split("/")[-1].split(":")[-1], _turns(source, path))
            except (OSError, Unavailable):
                out["unreadable"] += 1
    for source, path in (exported or {}).items() if terms else ():
        try:
            for session, said in exports.EXPORTED[source](Path(path).expanduser()) if path else ():
                out["sessions"] += 1
                look(source, session, ((who, datetime.fromtimestamp(at, UTC).isoformat(timespec="seconds"), "", text) for who, at, text in said))
        except (OSError, exports.ExportError):
            out["unreadable"] += 1
    best = max((n for n, _, _ in hits), default=0)
    for _, _, hit in sorted((h for h in hits if h[0] == best), key=lambda h: h[1], reverse=True)[:limit]:
        text, place, matched = hit["text"]
        start = max(0, min(place, len(text)) - EXCERPT_CHARS // 3)
        # secrets are hidden in the whole text first: cut out, one may no longer look like one
        shown = " ".join(mask(text[max(0, start - 2000):start + EXCERPT_CHARS + 2000]).split())
        near = next((i for t in matched if (i := _fold(shown).find(t)) >= 0), 0)
        begin = max(0, near - EXCERPT_CHARS // 3)
        out["found"].append(hit | {"text": ("… " if begin else "") + shown[begin:begin + EXCERPT_CHARS]})
    out["words_found"] = f"{best} of {len(terms)}"
    return out


def whole(source: str, folder: str, session: str, most: int) -> str | None:
    """A session in plain text, its end when it is longer than ``most``: who said what, and when. Without secrets.
    ``folder`` is the file of an exported chat."""
    if source in exports.EXPORTED:
        said = next((chat for key, chat in exports.EXPORTED[source](Path(folder).expanduser()) if key == session), None)
        return None if said is None else mask("\n\n".join(f"{datetime.fromtimestamp(at, UTC):%Y-%m-%d %H:%M} {who}\n{text}" for who, at, text in said)[-most:])
    path = next((p for key, p in _transcripts(source, Path(folder).expanduser()).items() if key.split("/")[-1].split(":")[-1] == session), None)
    if path is None:
        return None
    said = [f"{at[:16].replace('T', ' ')} {who}\n{text}" for who, at, _, text in _turns(source, path)]
    return mask("\n\n".join(said)[-most:])


def _turns(source: str, path: Path) -> Iterator[tuple[str, str, str, str]]:
    """``(who, when, folder, text)`` of a whole transcript, without what the assistant said while it was still at work."""
    entries: Callable[[bytes], Iterator[dict]] = _claude if source == "claude_code" else _codex
    cwd, spoken = "", None
    with _open(path) as handle:
        for raw in handle:
            for e in entries(raw):
                cwd = e.get("cwd") or cwd
                if "spoken" in e:
                    spoken = e
                elif "id" in e:
                    if spoken:
                        yield "assistant", spoken["at"], cwd, spoken["spoken"]
                        spoken = None
                    yield "user", e["at"], cwd, _PASTED.sub("[pasted]", e["text"])
        if spoken:
            yield "assistant", spoken["at"], cwd, spoken["spoken"]
