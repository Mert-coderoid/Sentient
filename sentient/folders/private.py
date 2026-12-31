"""Texts that ordinary folders leave out, because models read ordinary folders: the user's meetings (see
``sentient.meeting_texts``)."""

from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase
from pathlib import Path

from sentient.folders.scan import Ignore, supported


class Rules:
    """What counts as a meeting text, from the settings."""

    def __init__(self, folder_names: Iterable[str], file_words: Iterable[str], leave_out: Iterable[str]):
        self.folders = [n.strip().lower() for n in folder_names if n.strip()]
        self.words = [w.strip().lower() for w in file_words if w.strip()]
        self.out = [n.strip().lower() for n in leave_out if n.strip()]

    def match(self, path: Path) -> bool:
        parts = [p.lower() for p in path.parts]
        if not supported(path.name) or any(fnmatchcase(p, o) for p in parts for o in self.out):
            return False
        return any(w in parts[-1] for w in self.words) or any(fnmatchcase(p, n) for p in parts[:-1] for n in self.folders)


class Without(Ignore):
    """An ordinary folder's rules that also leave out every meeting text, because models read ordinary folders."""

    def __init__(self, patterns: list[str], root: Path, rules: Rules):
        super().__init__(patterns)
        self.root, self.rules = root, rules

    def skip_file(self, rel: str, name: str) -> bool:
        return super().skip_file(rel, name) or self.rules.match(self.root / rel)
