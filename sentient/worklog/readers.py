"""Read the user's recent work where it already lives: Git, Claude Code's transcripts and Herdr. Nothing is written,
copied or sent. Every reader raises :class:`Unavailable` when its source can't be read, so "couldn't look" is never
taken for "nothing happened"."""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property
from pathlib import Path

from sentient.integrations.redact import hide_secrets

GIT_TIMEOUT_S = 20
HERDR_TIMEOUT_S = 10
MENTION_WORDS, MENTION_LETTERS = 400, 3
TAIL_BYTES = 1_000_000  # the end of a transcript holds the last exchange; whole files reach hundreds of megabytes

_HIDDEN = "[hidden]"
_SECRET_WORD = r"(?:passwor[dt]|passphrase|parola|şifre|sifre|kennwort|secret|token|api.?key|otp|pin|puk|tan)"
_PRIVATE = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"[\w.+-]+@[\w-]+\.[\w.-]+",
        r"\b(?:sk|ghp|gho|github_pat|xox[a-z]?|glpat|AKIA)[-_]?[\w-]{12,}",
        r"\b[a-z][\w+.-]*://[^\s/@]+:[^\s/@]+@\S+",
        # a word for a secret, then its value: anything after a colon or equals sign, else something with a digit in it
        rf"\b{_SECRET_WORD}\w*(?:[ \t]+\w+)?\s*[:=]\s*\S+",
        rf"\b{_SECRET_WORD}\w*\W{{1,12}}(?:\w+\W+)?(?=\S*\d)\S+",
        r"(?:kod|code)\w*\W{1,4}(?:\w+\W+)?\d{4,8}\b",
        r"\b\d{4,8}\b(?=\W{0,3}(?:\w+\W+){0,3}(?:kod|code|tan|pin)\w*)",
        r"(?!\d{4}-\d\d-\d\d\b|\d\d?\.\d\d?\.\d{4}\b)(?<![\w.])\+?\d[\d ()/-]{7,}\d",
        r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}",
        r"\b[\w.-]*(?:straße|strasse|str\.|allee|gasse|sokak|cadde)\w*\s*\d+\w?",
        r"(?<!\d)\d{1,3}(?:\.\d{1,3}){3}(?!\d)",
    )
]
# looks random: small and capital letters and digits mixed, as generated passwords and keys are
_RANDOM = re.compile(r"(?<![\w/.])(?=[^\W_]*[a-z])(?=[^\W_]*[A-Z])(?=[^\W_]*\d)(?=(?:[a-z]+|[A-Z]+|\d+){5})[^\W_]{10,}(?!\w)")
_PRIVATE += [
    _RANDOM,
    # the password after a sign-in name: `name@host` / `password`
    re.compile(rf"(?<={re.escape(_HIDDEN)})`?\s*/\s*`?[^\s`]{{6,}}`?"),
]
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)")
_IN_OUTPUT = [
    *_PRIVATE[1:3],
    re.compile(r"\b(?:passwor[dt]|parola|şifre|sifre|kennwort|pin|puk|otp|tan)\w{0,3}\s*[:=]\s*\S+", re.IGNORECASE),
    # the value after a name for a secret, as settings files, JSON and logs write it; a plain count of tokens stays
    re.compile(r"\b[\w.-]*(?:passw|pwd|passphrase|token|secret|api_?key|private_?key|credential)[\w-]*[\"']?\s*[:=]\s*(?!\d+(?:[.,]\d+)?(?!\w))"
               r"(?:\"[^\"\n]*\"|'[^'\n]*'|\S+)", re.IGNORECASE),
    re.compile(r"\b(?:Bearer|Basic)\s+[\w.~+/=-]{12,}"),
    re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*"),
    re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}(?: ?[A-Z0-9]{1,4})?\b"),
    _RANDOM,
]
_SECRET_NAME = re.compile(r"(?:export\s+)?(\w*(?:PASS|PWD|TOKEN|KEY|SECRET|PIN)\w*)\s*=\s*(.+)", re.IGNORECASE)
# a mail quoted or drafted in other text: from its header, "... wrote:" or greeting on
_MAIL = re.compile(
    r"^\W*(?:von|from|kimden)\W*:.*\n(?:.*\n){0,3}\W*(?:an|to|kime|gesendet|sent|betreff|subject|konu)\W*:[\s\S]*"
    r"|^.{0,120}\b(?:schrieb|wrote)\b.{0,40}:\s*\n[\s\S]*"
    r"|^\W*(?:sehr geehrte|hallo|guten (?:tag|morgen)|liebe|dear|hi|merhaba|sayın)\b.{0,60}\n[\s\S]*?"
    r"(?:freundlichen? gr[uü][sß]|viele gr|beste gr|liebe gr|best regards|kind regards|saygılar).*",
    re.IGNORECASE | re.MULTILINE,
)
_HTML = re.compile(r"</?(?:a|b|br|div|em|font|h\d|i|img|li|o:p|ol|p|pre|span|strong|table|tbody|td|th|tr|u|ul)\b[^>\n]{0,400}>", re.IGNORECASE)
_known: tuple[str, ...] = ()


class Unavailable(Exception):
    """The source could not be read. The message is a plain sentence."""


def learn_secrets(patterns: list[str]) -> int:
    """Remember the values in the user's own secret files (NAME=value lines), so ``clean`` hides each one wherever it is
    written. They stay in memory. Returns how many there are. Raises :class:`Unavailable` when a file that was named
    can't be read: without its values nothing may be shown, because nobody would notice what got through."""
    global _known
    found = set()
    for pattern in patterns:
        path = Path(pattern).expanduser()
        try:
            files = [f for f in path.parent.iterdir() if fnmatch.fnmatchcase(f.name, path.name)]
            texts = [f.read_text(encoding="utf-8", errors="replace") for f in files]
        except OSError as exc:
            raise Unavailable(f"The files with your passwords couldn't be read ({type(exc).__name__}), so nothing is shown.") from None
        if not files:
            raise Unavailable("The files with your passwords aren't where the settings say, so nothing is shown.")
        for line in "\n".join(texts).splitlines():
            m = _SECRET_NAME.match(line.strip())
            value = m[2].strip().strip("'\"") if m else ""
            if len(value) >= 6:
                found.add(value)
    _known = tuple(sorted(found, key=len, reverse=True))
    return len(_known)


def known_secret(text: str) -> bool:
    """Whether one of the values ``learn_secrets`` remembers is in it."""
    return any(value in text for value in _known)


def looks_random(text: str) -> bool:
    return bool(_RANDOM.search(text))


def hide(text: str) -> str:
    """``text`` without secrets, contact details and copied mails; its lines stay."""
    text = _HTML.sub("", text or "")  # a mail pasted with its formatting is still a mail
    for value in _known:
        text = text.replace(value, _HIDDEN)
    text = hide_secrets(_MAIL.sub("[mail]", text))
    for pattern in _PRIVATE:
        text = pattern.sub(_HIDDEN, text)
    return text


def hide_in_output(text: str, secret_files: list[str]) -> str:
    """What a command printed, without secrets, bank numbers and mails. Dates, sizes, addresses of computers and phone-like
    numbers stay: listings and logs are full of them, and hiding them would leave nothing to work with."""
    learn_secrets(secret_files)
    for value in _known:
        text = text.replace(value, _HIDDEN)
    text = hide_secrets(_MAIL.sub("[mail]", _KEY_BLOCK.sub(_HIDDEN, text)))
    for pattern in _IN_OUTPUT:
        text = pattern.sub(_HIDDEN, text)
    return text


def clean(text: str, limit: int) -> str:
    """One line of ``hide``. Of a long text the start and the end stay: the answer usually stands at the start and the
    question at the end."""
    text = " ".join(hide(text).split())
    if len(text) <= limit:
        return text
    head = limit // 2
    return f"{text[:head]} … {text[-(limit - head):]}"


def _letters(name: str) -> str:
    return re.sub(r"[\W_]", "", name.lower())


_NOT_THEIRS = {"node_modules", "venv", "env", "vendor", "site-packages", "__pycache__", "dist", "build"}  # copies of other people's work


def coding_notes(path: str | Path) -> str:
    """The name of the folder Claude Code keeps its notes about one working folder in (``-home-me-Work-garden``), or ""
    for any other file: ``~/.claude/projects/<name>/memory/...``."""
    parts = Path(path).parts
    return next((a for before, a, b in zip(parts, parts[1:], parts[2:], strict=False)
                 if before == "projects" and b == "memory" and a.startswith("-")), "")


def _flat(path: str | Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(path))  # how Claude Code writes a path as one name


class Projects:
    """Which project a folder belongs to, and which projects a model may hear about."""

    def __init__(self, roots: list[str], shared: list[str], private_words: list[str], same: dict[str, list[str]] | None = None):
        self.roots = [Path(os.path.realpath(Path(r).expanduser())) for r in roots]
        self.shared = [s.lower() for s in shared]
        words = [re.escape(w.strip()) for w in private_words if w.strip()]
        self._private = re.compile("|".join(words), re.IGNORECASE) if words else None
        self._same = {project: [n.lower() for n in (project, *names)] for project, names in (same or {}).items()}

    @cached_property
    def folders(self) -> list[str]:
        """The project folders there are."""
        return sorted({p.name for root in self.roots if root.is_dir() for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")})

    def named(self, name: str) -> str:
        """The project a name stands for: another folder, a notebook or a client's name, as the settings say, or else
        the one folder written the same but for case, spaces and dashes."""
        low = name.strip().lower()
        if not low:
            return ""
        for project, names in self._same.items():
            if any(fnmatch.fnmatchcase(low, n) for n in names):
                return project
        alike = [f for f in self.folders if _letters(f) == _letters(low)]
        return alike[0] if len(alike) == 1 else name

    def called(self, folder: str) -> str:
        """The project a folder right under a root belongs to. One a model may not hear about never gets a shared name."""
        project = self.named(folder)
        return folder if self.is_shared(project) and not self.is_shared(folder) else project

    def mentioned(self, text: str) -> list[str]:
        """The projects a text names: by a folder's name or another name the settings know, also with an ending on it
        ("Birdhousede"). A name inside a longer word doesn't count."""
        words = [_letters(w) for w in re.findall(r"\w+", text)][:MENTION_WORDS]
        runs = {"".join(words[i:i + n]) for i in range(len(words)) for n in (1, 2, 3)}
        out: list[str] = []
        for folder in self.folders:
            project = self.named(folder)
            for name in {_letters(folder), *(_letters(n) for n in self._same.get(project, []) if "*" not in n)}:
                if len(name) >= MENTION_LETTERS and project not in out and any(
                        r == name or (len(name) >= 6 and r.startswith(name) and len(r) - len(name) <= 4) for r in runs):
                    out.append(project)
        return out

    def look_alikes(self) -> list[tuple[str, str]]:
        """``(folder, project)`` where a folder's name holds a whole other one and the settings don't say whether they
        belong together. Nothing is joined on a guess."""
        out = []
        for folder in self.folders:
            words = re.split(r"[\W_]+", folder.lower())
            for other in self.folders:
                parts = re.split(r"[\W_]+", other.lower())
                inside = len(parts) < len(words) and any(words[i:i + len(parts)] == parts for i in range(len(words)))
                if inside and len(_letters(other)) >= 5 and self.named(folder) == folder:
                    out.append((folder, other))
        return out

    def files(self, names: list[str], depth: int = 3) -> Iterator[tuple[str, Path]]:
        """``(project, file)`` for every file so named, in whatever case and up to so many folders deep."""
        wanted = {n.lower() for n in names}
        for root in self.roots:
            if not root.is_dir():
                raise Unavailable(f"The project folder {root.name} isn't there.")
            for at, folders, files in os.walk(root):
                level = len(Path(at).relative_to(root).parts)
                folders[:] = sorted(f for f in folders if not f.startswith(".") and f.lower() not in _NOT_THEIRS) if level < depth else []
                for name in sorted(files):
                    if level and name.lower() in wanted:
                        yield self.of(at), Path(at) / name

    def of(self, folder: str | Path) -> str:
        """The folder right under a root, whatever is open inside it; "" outside every root. A note of Claude Code belongs
        to the project it was written in."""
        path = Path(os.path.realpath(folder)) if folder else None
        if path and (name := coding_notes(path)):
            for root in self.roots:
                inside = [f for f in self.folders if (root / f).is_dir() and f"{name}-".startswith(f"{_flat(root / f)}-")]
                if inside:
                    return self.called(max(inside, key=len))
            return ""
        for root in self.roots if path else []:
            if path != root and path.is_relative_to(root):
                return self.called(path.relative_to(root).parts[0])
        return ""

    def is_shared(self, project: str) -> bool:
        return bool(project) and any(fnmatch.fnmatchcase(project.lower(), s) for s in self.shared)

    def mentions_private(self, *texts: str) -> bool:
        return self._private is not None and any(self._private.search(t or "") for t in texts)

    def repositories(self) -> Iterator[tuple[str, Path]]:
        for root in self.roots:
            if not root.is_dir():
                raise Unavailable(f"The project folder {root.name} isn't there.")
            for pattern in ("*/.git", "*/*/.git"):
                for git in sorted(root.glob(pattern)):
                    yield self.called(git.relative_to(root).parts[0]), git.parent


def _run(args: list[str], timeout: float, **env: str) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, env={**os.environ, **env})
    except FileNotFoundError:
        raise Unavailable(f"{args[0]} isn't installed.") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unavailable(f"{args[0]} didn't answer ({type(exc).__name__}).") from None
    if done.returncode:
        raise Unavailable(f"{args[0]} failed (code {done.returncode}).")
    return done.stdout


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


def commits(projects: Projects, since: datetime, limit: int) -> tuple[list[dict], int, int]:
    """The user's own commits on local branches, newest first: ``(items, held back, repositories that failed)``.
    Commits fetched from others are left out: they are not the user's work, and someone else wrote their text."""
    found: dict[tuple[str, str, str], dict] = {}
    held, failed = set(), 0
    for project, folder in projects.repositories():
        git = ["git", "-C", str(folder)]
        try:
            me = _run([*git, "config", "--default", "", "user.email"], GIT_TIMEOUT_S).strip().lower()
            out = _run([*git, "log", "--branches", "HEAD", f"--since=@{int(since.timestamp())}",
                        "--format=%H%x09%ct%x09%at%x09%ae%x09%s"], GIT_TIMEOUT_S) if me else ""
        except Unavailable:
            # a repository without a single commit has no HEAD: that is empty, not broken
            if _has_commits(git):
                failed += 1
            continue
        for line in out.splitlines():
            sha, at, written, author, subject = line.split("\t", 4)
            if author.lower() != me:
                continue
            if not projects.is_shared(project) or projects.mentions_private(subject):
                held.add((project, written, subject))
                continue
            # the same work on two branches, or before and after a rebase, is one entry: the newest. It keeps the time it was written
            found.setdefault((project, written, subject), {"project": project, "at": _iso(float(at)), "commit": sha[:8], "subject": clean(subject, 200)})
    items = sorted(found.values(), key=lambda c: c["at"], reverse=True)
    return items[:limit], len(held), failed


def commits_about(projects: Projects, words: list[str], since: datetime | None, limit: int) -> list[dict]:
    """The user's own commits whose message holds one of ``words``, of every project, newest first. ``text`` is the whole message."""
    found: dict[tuple[str, str, str], dict] = {}
    for project, folder in projects.repositories():
        git = ["git", "-C", str(folder)]
        with contextlib.suppress(Unavailable):  # one without a commit has nothing to say
            if me := _run([*git, "config", "--default", "", "user.email"], GIT_TIMEOUT_S).strip():
                out = _run([*git, "log", "--branches", "HEAD", "-i", "-F", f"--author={me}", *(f"--grep={w}" for w in words), *([f"--since=@{int(since.timestamp())}"] if since else []),
                            f"--max-count={limit}", "--format=%h%x1f%ct%x1f%at%x1f%s%x1f%b%x1e"], GIT_TIMEOUT_S)
                for entry in out.split("\x1e"):
                    if entry.strip():
                        sha, at, written, subject, body = entry.strip("\n").split("\x1f")  # a bare strip() eats the separator before an empty body
                        found.setdefault((project, written, subject), {"project": project, "at": _iso(float(at)), "commit": sha, "subject": clean(subject, 200), "text": f"{subject}\n{body}".strip()})
    return sorted(found.values(), key=lambda c: c["at"], reverse=True)


def commit(projects: Projects, project: str, sha: str) -> str | None:
    """The message of a commit and the files it changed, not their content."""
    folder = next((f for p, f in projects.repositories() if p == project), None) if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None
    return _run(["git", "-C", str(folder), "show", "--stat=120", "--format=%an, %ad%n%n%B", "--date=iso", sha, "--"], GIT_TIMEOUT_S) if folder else None


def last_worked(projects: Projects, folder: str) -> dict[str, dict[str, str]]:
    """When each project a model may hear about was last worked on, by source: ``{project: {"git": day, "sessions": day}}``.
    What can't be read is left out: this only says where to look."""
    out: dict[str, dict[str, str]] = {}

    def saw(project: str, source: str, stamp: float) -> None:
        if projects.is_shared(project):
            day = datetime.fromtimestamp(stamp, UTC).astimezone().date().isoformat()
            by = out.setdefault(project, {})
            by[source] = max(day, by.get(source, ""))

    for project, path in projects.repositories():
        git = ["git", "-C", str(path)]
        with contextlib.suppress(Unavailable, ValueError):
            me = _run([*git, "config", "--default", "", "user.email"], GIT_TIMEOUT_S).strip()
            if me and projects.is_shared(project):
                saw(project, "git", float(_run([*git, "log", "-1", "--branches", "HEAD", "-F", f"--author={me}", "--format=%ct"], GIT_TIMEOUT_S)))
    base = Path(folder).expanduser() if folder else None
    for path in base.glob("*/*.jsonl") if base and base.is_dir() else ():
        with contextlib.suppress(OSError):
            for said in _last_words(path).values():
                saw(projects.of(said["cwd"]), "sessions", said["at"].timestamp())
    return out


def _has_commits(git: list[str]) -> bool:
    try:
        return bool(_run([*git, "for-each-ref", "--count=1", "refs/heads"], GIT_TIMEOUT_S).strip())
    except Unavailable:
        return True


def _last_words(path: Path) -> dict[str, dict]:
    """The user's last message and Claude's last finished answer in a transcript."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, size - TAIL_BYTES))
        if size > TAIL_BYTES:
            handle.readline()  # the seek landed inside a line
        lines = handle.read().splitlines()
    last: dict[str, dict] = {}
    for raw in reversed(lines):
        if b'"human"' not in raw and b'"end_turn"' not in raw:
            continue
        try:
            entry = json.loads(raw)
            message, at = entry["message"], datetime.fromisoformat(entry["timestamp"])
        except (ValueError, KeyError, TypeError):
            continue
        if any(entry.get(k) for k in ("isSidechain", "isCompactSummary", "isMeta")):
            continue
        if entry.get("type") == "user" and (entry.get("origin") or {}).get("kind") == "human":
            speaker = "user"
        elif entry.get("type") == "assistant" and message.get("stop_reason") == "end_turn":
            speaker = "assistant"
        else:
            continue
        content = message.get("content")
        text = content if isinstance(content, str) else " ".join(
            p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")
        if speaker not in last and text.strip():
            last[speaker] = {"at": at, "text": text, "cwd": entry.get("cwd") or ""}
        if len(last) == 2:
            break
    return last


def sessions(projects: Projects, folder: str, since: datetime, limit: int) -> tuple[list[dict], int]:
    """Claude Code sessions with a message since then, newest first: ``(items, held back)``."""
    base = Path(folder).expanduser()
    if not base.is_dir():
        raise Unavailable("Claude Code has no sessions on this computer.")
    items, held = [], 0
    for path in base.glob("*/*.jsonl"):
        try:
            if path.stat().st_mtime < since.timestamp():
                continue
            last = _last_words(path)
        except OSError:  # removed while we looked
            continue
        if not last:
            continue
        newest = max(last.values(), key=lambda m: m["at"])
        if newest["at"] < since:
            continue
        project = projects.of(newest["cwd"])
        said = {who: clean(m["text"], 300 if who == "user" else 500) for who, m in last.items()}
        # the whole messages are checked, not only the part that is kept
        if not projects.is_shared(project) or projects.mentions_private(*(m["text"] for m in last.values())):
            held += 1
            continue
        items.append({"project": project, "session": path.stem, "at": newest["at"].astimezone(UTC).isoformat(timespec="seconds"),
                      "last_speaker": "user" if newest is last.get("user") else "claude",
                      "user_said": said.get("user", ""), "claude_said": said.get("assistant", "")})
    items.sort(key=lambda s: s["at"], reverse=True)
    return items[:limit], held


def agents(projects: Projects) -> tuple[list[dict], int]:
    """The coding agents open in Herdr right now: ``(items, held back)``. Asks Herdr's server; never starts one."""
    try:
        listed = json.loads(_run(["herdr", "agent", "list"], HERDR_TIMEOUT_S))["result"]["agents"]
    except (ValueError, KeyError, TypeError):
        raise Unavailable("Herdr's answer couldn't be read.") from None
    items, held = [], 0
    for a in listed:
        project, title = projects.of(a.get("cwd") or ""), a.get("terminal_title_stripped") or ""
        if not projects.is_shared(project) or projects.mentions_private(title):
            held += 1
            continue
        items.append({"project": project, "agent": a.get("agent") or "", "state": a.get("agent_status") or "unknown",
                      "title": clean(title, 120), "session": (a.get("agent_session") or {}).get("value") or ""})
    return items, held


@dataclass(frozen=True)
class JoplinNote:
    id: str
    title: str
    body: str
    notebook: str
    changed: float       # seconds
    created: float
    todo: bool
    due: float | None    # a to-do's alarm
    done: float | None   # when a to-do was ticked off
    pictures: str        # the words Joplin itself read in the note's pictures and scans


def joplin_notes(db: str, since: datetime, open_todos: bool = False) -> list[JoplinNote]:
    """The notes changed since then, newest first. ``open_todos``: and every to-do that isn't ticked off."""
    path = Path(db).expanduser()
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as con:
            rows = con.execute(
                "SELECT n.id, n.title, n.body, COALESCE(f.title, ''), n.user_updated_time, n.user_created_time, n.is_todo, n.todo_due, n.todo_completed,"
                " COALESCE((SELECT group_concat(r.ocr_text, char(10)) FROM note_resources nr JOIN resources r ON r.id = nr.resource_id"
                " WHERE nr.note_id = n.id AND nr.is_associated = 1 AND r.encryption_applied = 0 AND r.ocr_text != ''), '')"
                " FROM notes n LEFT JOIN folders f ON f.id = n.parent_id WHERE (n.user_updated_time >= ? OR (? AND n.is_todo = 1 AND n.todo_completed = 0))"
                " AND n.deleted_time = 0 AND n.encryption_applied = 0 ORDER BY n.user_updated_time DESC", (int(since.timestamp() * 1000), open_todos),
            ).fetchall()
    except sqlite3.Error as exc:
        raise Unavailable(f"Joplin's notes couldn't be read ({type(exc).__name__}).") from None
    return [JoplinNote(i, title, body, notebook, at / 1000, made / 1000, bool(todo), due / 1000 if todo and due else None, done / 1000 if todo and done else None, pictures)
            for i, title, body, notebook, at, made, todo, due, done, pictures in rows]


def joplin(projects: Projects, db: str, notebooks: list[str], since: datetime, limit: int) -> tuple[list[dict], int]:
    """Joplin notes the user changed since then, newest first: ``(items, held back)``."""
    allowed = {n.lower() for n in notebooks}
    items, held = [], 0
    for n in joplin_notes(db, since):
        if n.notebook.lower() not in allowed or projects.mentions_private(n.title, n.body, n.pictures):
            held += 1
            continue
        items.append({"notebook": n.notebook, "at": _iso(n.changed), "title": clean(n.title, 160), "text": clean(n.body, 240),
                      **({"todo": "done" if n.done else "open"} if n.todo else {}), **({"due": local_day(n.due)} if n.due else {})})
    return items[:limit], held


def local_day(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).astimezone().date().isoformat()


_TASKS = """SELECT json_build_object('id', t.id, 'name', t.name, 'text', left(coalesce(t.description, ''), 4000), 'project', p.name,
 'stage', s.name, 'state', t.state, 'starred', t.priority = '1', 'created', extract(epoch from t.create_date at time zone 'utc'), 'due', to_char(t.date_deadline, 'YYYY-MM-DD'),
 'at', extract(epoch from t.write_date at time zone 'utc'))
FROM project_task t LEFT JOIN project_project p ON p.id = t.project_id LEFT JOIN project_task_type s ON s.id = t.stage_id
WHERE t.active AND (t.write_date >= to_timestamp({since}) at time zone 'utc'
 OR (t.state NOT LIKE '1\\_%' AND ({every_open} OR t.date_deadline <= to_timestamp({due}) at time zone 'utc')))
ORDER BY t.write_date DESC"""


def odoo_tasks(
    projects: Projects, database: str, allowed: list[str] | None, since: datetime, due_days: int, limit: int, every_open: bool = False, chars: int = 240
) -> tuple[list[dict], int]:
    """Tasks of the user's own Odoo that changed since then or are due soon: ``(items, held back)``. ``every_open``: and
    all others that aren't finished.
    ``allowed`` None: every project, for rules on this computer."""

    def name(value: object) -> str:  # translated fields are a dict of languages
        return str(next(iter(value.values()), "")) if isinstance(value, dict) else str(value or "")

    due = datetime.now(UTC) + timedelta(days=due_days)
    out = _run(["psql", "-X", "-d", database, "-v", "ON_ERROR_STOP=1", "-Atc",
                _TASKS.format(since=int(since.timestamp()), due=int(due.timestamp()), every_open=every_open)],
               GIT_TIMEOUT_S, PGOPTIONS="-c default_transaction_read_only=on")
    shared = {a.lower() for a in allowed or []}
    items, held = [], 0
    for t in map(json.loads, out.splitlines()):
        project, text = name(t["project"]), re.sub(r"<[^>]+>", " ", t["text"])
        if (allowed is not None and project.lower() not in shared) or projects.mentions_private(name(t["name"]), text):
            held += 1
            continue
        items.append({"id": t["id"], "project": project, "changed": _iso(t["at"]), "created": _iso(t["created"]), "starred": bool(t["starred"]), "task": clean(name(t["name"]), 160), "stage": name(t["stage"]),
                      "state": t["state"] or "", "due": t["due"] or "", "text": clean(text, chars)})
    return items[:limit], held
