"""Which files there are, and which document each one is. Files are only looked at.

A document keeps its id when its file is moved, renamed or changed. Code repositories and program folders are passed over
as a whole: their files belong together, and moving one would break them."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from sentient.files.extract import IMAGE_SUFFIXES
from sentient.files.local import OFFICE
from sentient.folders.private import Rules

KINDS = frozenset({".pdf", ".docx", ".txt", ".md", ".csv", ".eml", *OFFICE, *IMAGE_SUFFIXES})
PROGRAM = frozenset({".git", ".hg", ".svn", "package.json", "pyproject.toml", "setup.py", "cargo.toml", "go.mod", "pom.xml", "build.gradle", "cmakelists.txt",
                     "makefile", "__manifest__.py", "composer.json", "gemfile", ".venv", "node_modules", "manage.py", "requirements.txt", "pyvenv.cfg", "app.asar", "androidmanifest.xml"})
BLOCK = 1 << 20


@dataclass(frozen=True)
class Seen:
    size: int
    mtime_ns: int
    inode: int


@dataclass
class Listing:
    files: dict[str, Seen] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)  # folders that couldn't be looked into: nothing in them counts as gone
    passed: int = 0  # program folders
    too_big: int = 0


def walk(roots: Iterable[Path], leave_out: Iterable[str], max_bytes: int, meetings: Rules | None = None) -> Listing:
    out, names = Listing(), {n.strip().lower().strip("/") for n in leave_out if n.strip()}
    for root in roots:
        stack = [str(root)]
        while stack:
            folder = stack.pop()
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name)
            except OSError:
                out.unread.append(folder)
                continue
            if any(e.name.lower() in PROGRAM for e in entries):
                out.passed += 1
                continue
            for e in entries:
                if e.name.startswith(".") or e.name.lower() in names:
                    continue
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                        continue
                    if not e.is_file(follow_symlinks=False) or Path(e.name).suffix.lower() not in KINDS or (meetings and meetings.match(Path(e.path))):
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    out.unread.append(e.path)
                    continue
                if not st.st_size:
                    continue
                if st.st_size > max_bytes:
                    out.too_big += 1
                    continue
                out.files[e.path] = Seen(st.st_size, st.st_mtime_ns, st.st_ino)
    return out


def fingerprint(path: str) -> str:
    """Of the content. Raises ``OSError``."""
    h = hashlib.sha256()
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as f:
        while block := f.read(BLOCK):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class Place:
    path: str
    doc: str
    hash: str
    inode: int


@dataclass(frozen=True)
class Step:
    """What a changed or new file means: ``doc`` "" is a new document, the same one for each place with this ``hash``; ``of`` the
    one it was copied from before it changed."""

    path: str
    hash: str
    what: str  # found | moved | copied | changed | back
    doc: str = ""
    was: str = ""
    of: str = ""


def settle(known: dict[str, Place], gone: set[str], fresh: dict[str, tuple[str, int]], ever: dict[str, str]) -> list[Step]:
    """``fresh``: ``{path: (hash, inode)}`` of new and changed files. ``ever``: ``{hash: document}`` of every version there was."""
    left: dict[str, list[Place]] = {}  # the places that vanished or hold something else now, by what they held
    for path in gone | (fresh.keys() & known.keys()):
        if path in known:
            left.setdefault(known[path].hash, []).append(known[path])
    still = {p.doc for path, p in known.items() if path not in gone and path not in fresh}
    by_hash = {p.hash: p.doc for path, p in known.items() if path not in gone and path not in fresh}
    out: list[Step] = []
    for path, (digest, inode) in sorted(fresh.items()):
        before = known.get(path)
        if before and before.hash == digest:
            continue
        if came := next((p for p in left.get(digest, []) if p.path != path), None):  # the same content left another place
            left[digest].remove(came)
            out.append(Step(path, digest, "moved", came.doc, came.path))
            still.add(came.doc)
            by_hash[digest] = came.doc
        elif digest in by_hash:  # "" when the other one is new as well
            out.append(Step(path, digest, "copied", by_hash[digest]))
        elif before and before.doc not in still:
            out.append(Step(path, digest, "changed", before.doc, path))
            still.add(before.doc)
            by_hash[digest] = before.doc
        elif before:  # one of several copies was changed: from now on it is a document of its own
            out.append(Step(path, digest, "found", of=before.doc))
            by_hash[digest] = ""
        elif came := next((known[g] for g in sorted(gone) if g in known and known[g].inode == inode and known[g].doc not in still), None):
            out.append(Step(path, digest, "changed", came.doc, came.path))  # renamed and changed at once
            still.add(came.doc)
            by_hash[digest] = came.doc
        elif digest in ever:
            out.append(Step(path, digest, "back", ever[digest]))
            by_hash[digest] = ever[digest]
        else:
            out.append(Step(path, digest, "found"))
            by_hash[digest] = ""
    return out
