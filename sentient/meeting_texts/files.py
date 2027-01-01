"""Which files are meeting texts, and what their names say: the day, the project, and whether another file holds the same
meeting. Rules only, no model. Nothing here writes to the user's folders."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from sentient.files.extract import extract_text
from sentient.folders.private import Rules
from sentient.folders.scan import Ignore, supported

_ISO = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
_DOTTED = re.compile(r"(?<!\d)(\d{1,2})\.(\d{1,2})\.((?:20)?\d\d)(?!\d)")
_CLOCK = re.compile(r"\[?\b\d{1,2}:\d\d(?::\d\d)?(?:[.,]\d+)?\]?")
_SPOKEN = re.compile(r"transcri|transkri", re.IGNORECASE)
_NOT_THEIRS = {"node_modules", "venv", "env", "vendor", "site-packages", "__pycache__", "dist", "build"}
MAX_CHARS = 2_000_000
SAME = 0.9  # two texts of one day that share this much of the shorter one are one recording
RUN = 5  # words in a row that are compared


@dataclass(frozen=True)
class Meeting:
    """One meeting text. ``group`` is the path that stands for every copy of it."""

    path: Path
    base: Path  # the project folder, or the folder the user named
    project: str
    day: str | None
    spoken: bool  # what was said, not notes about it
    size: int
    mtime_ns: int
    group: Path
    also: tuple[Path, ...] = ()  # copies in the same project, which are not indexed

    @property
    def rel(self) -> str:
        return self.path.relative_to(self.base).as_posix()


class Only(Ignore):
    """Reads these paths of a folder and nothing else."""

    def __init__(self, keep: Iterable[str]):
        super().__init__([])
        self.keep = {k.lower() for k in keep}
        self.above = {k[:i] for k in self.keep for i, c in enumerate(k) if c == "/"}

    def skip_dir(self, rel: str, name: str) -> bool:
        return rel.lower() not in self.above

    def skip_file(self, rel: str, name: str) -> bool:
        return rel.lower() not in self.keep


def day_in(text: str) -> str | None:
    """The first real date written as numbers."""
    found = [(m.start(), m[1], m[2], m[3]) for m in _ISO.finditer(text)]
    found += [(m.start(), m[3] if len(m[3]) == 4 else f"20{m[3]}", m[2], m[1]) for m in _DOTTED.finditer(text)]
    for _, year, month, day in sorted(found):
        try:
            return date(int(year), int(month), int(day)).isoformat()
        except ValueError:
            continue
    return None


def _day(path: Path, base: Path, text: str) -> str | None:
    """From the file's name, a folder above it, or its first line. Never from when the file was saved."""
    names = [path.stem, *reversed(path.relative_to(base).parts[:-1])]
    first = next((line for line in text.splitlines() if line.strip()), "")
    return next((d for t in (*names, first[:200]) if (d := day_in(t))), None)


def _runs(text: str) -> frozenset[int]:
    words = re.findall(r"\w+", _CLOCK.sub(" ", text).lower())
    return frozenset(hash(tuple(words[i:i + RUN])) for i in range(max(1, len(words) - RUN + 1))) if words else frozenset()


def _same(a: frozenset[int], b: frozenset[int]) -> bool:
    small, big = sorted((len(a), len(b)))
    return small > 0 and small >= 0.8 * big and len(a & b) >= SAME * small


@dataclass
class Survey:
    """The meeting texts there are. Kept between looks, so an unchanged file is not read again."""

    rules: Rules
    meetings: list[Meeting] = field(default_factory=list)
    _read: dict[tuple[Path, int, int], tuple[str | None, frozenset[int]]] = field(default_factory=dict)

    def look(self, roots: list[Path], more: list[Path], project_of: Callable[[Path], str]) -> bool:
        """List the files again. True when something is new, changed or gone."""
        found: dict[tuple[Path, int, int], Path] = {}
        for root in roots:
            for path, size, mtime in self._walk(root):
                if len(path.relative_to(root).parts) > 1:
                    found[path, size, mtime] = root / path.relative_to(root).parts[0]
        for folder in more:
            for path, size, mtime in self._walk(folder):
                found.setdefault((path, size, mtime), folder)
        if found.keys() == self._read.keys():
            return False
        read, known, unread = {}, {path: said for (path, _, _), said in self._read.items()}, []
        for key, base in found.items():
            if (old := self._read.get(key)) is None:
                try:
                    text = extract_text(key[0], MAX_CHARS)
                except ValueError:
                    text = ""
                except OSError:  # a drive that sleeps, a lock: what was known of it holds, and the next look tries again
                    unread.append(key)
                    text = ""
                old = known.get(key[0]) if key in unread and key[0] in known else (_day(key[0], base, text), _runs(text))
            read[key] = old
        self._read = read
        self.meetings = self._group([
            Meeting(path, base, project_of(path), read[path, size, mtime][0], path.suffix.lower() == ".txt" or bool(_SPOKEN.search(path.name)),
                    size, mtime, path)
            for (path, size, mtime), base in found.items()
        ])
        for key in unread:
            del self._read[key]
        return True

    def _walk(self, root: Path):
        for at, folders, names in os.walk(root):
            folders[:] = sorted(f for f in folders if not f.startswith(".") and f.lower() not in _NOT_THEIRS)
            for name in sorted(names):
                if name.startswith(".") or not supported(name):  # first, because there are very many files
                    continue
                path = Path(at) / name
                if not self.rules.match(path) or path.is_symlink():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                yield path, st.st_size, st.st_mtime_ns

    def _group(self, all_of: list[Meeting]) -> list[Meeting]:
        """One entry for each meeting text of a project. A copy in another project stays, under the same ``group``."""
        runs = {m.path: self._read[m.path, m.size, m.mtime_ns][1] for m in all_of}
        best = sorted(all_of, key=lambda m: (not m.project, m.day is None, "timestamp" in m.path.name.lower(), len(m.path.parts), len(str(m.path)), str(m.path)))
        heads: list[Meeting] = []
        kept: dict[tuple[Path, str], Meeting] = {}
        for m in best:
            head = next((h for h in heads if (runs[m.path] and runs[h.path] == runs[m.path])
                         or (m.day is not None and h.day == m.day and _same(runs[h.path], runs[m.path]))), None)
            if head is None:
                heads.append(m)
                head = m
            mine = next((k for (group, project), k in kept.items() if group == head.path and project in (m.project, m.project or project)), None)
            if mine is not None:
                kept[head.path, mine.project] = replace(mine, also=(*mine.also, m.path))
            else:
                kept[head.path, m.project] = replace(m, group=head.path, day=m.day or head.day)
        return sorted(kept.values(), key=lambda m: (m.day or "", str(m.path)), reverse=True)
