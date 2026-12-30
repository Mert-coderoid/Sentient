"""Read the user's recent work where it already lives: Git, Claude Code's transcripts and Herdr. Nothing is written,
copied or sent. Every reader raises :class:`Unavailable` when its source can't be read, so "couldn't look" is never
taken for "nothing happened"."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from sentient.integrations.redact import hide_secrets

GIT_TIMEOUT_S = 20
HERDR_TIMEOUT_S = 10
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
        r"\b(?:kod|code)\w*\W{1,4}(?:\w+\W+)?\d{4,8}\b",
        r"\b\d{4,8}\b(?=\W{0,3}(?:\w+\W+){0,3}(?:kod|code|tan|pin)\w*)",
        r"(?!\d{4}-\d\d-\d\d\b|\d\d?\.\d\d?\.\d{4}\b)(?<![\w.])\+?\d[\d ()/-]{7,}\d",
        r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,}",
        r"\b[\w.-]*(?:straße|strasse|str\.|allee|gasse|sokak|cadde)\w*\s*\d+\w?",
        r"(?<!\d)\d{1,3}(?:\.\d{1,3}){3}(?!\d)",
    )
]


class Unavailable(Exception):
    """The source could not be read. The message is a plain sentence."""


def clean(text: str, limit: int) -> str:
    """One line without secrets and contact details. Of a long text the start and the end stay: the answer usually
    stands at the start and the question at the end."""
    text = hide_secrets(text or "")
    for pattern in _PRIVATE:
        text = pattern.sub(_HIDDEN, text)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    head = limit // 2
    return f"{text[:head]} … {text[-(limit - head):]}"


class Projects:
    """Which project a folder belongs to, and which projects a model may hear about."""

    def __init__(self, roots: list[str], shared: list[str], private_words: list[str]):
        self.roots = [Path(os.path.realpath(Path(r).expanduser())) for r in roots]
        self.shared = [s.lower() for s in shared]
        words = [re.escape(w.strip()) for w in private_words if w.strip()]
        self._private = re.compile("|".join(words), re.IGNORECASE) if words else None

    def of(self, folder: str | Path) -> str:
        """The folder right under a root, whatever is open inside it; "" outside every root."""
        path = Path(os.path.realpath(folder)) if folder else None
        for root in self.roots if path else []:
            if path != root and path.is_relative_to(root):
                return path.relative_to(root).parts[0]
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
                    yield git.relative_to(root).parts[0], git.parent


def _run(args: list[str], timeout: float) -> str:
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout)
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
    found: dict[tuple[str, str], dict] = {}
    held, failed = set(), 0
    for project, folder in projects.repositories():
        git = ["git", "-C", str(folder)]
        try:
            me = _run([*git, "config", "--default", "", "user.email"], GIT_TIMEOUT_S).strip().lower()
            out = _run([*git, "log", "--branches", "HEAD", f"--since=@{int(since.timestamp())}",
                        "--format=%H%x09%ct%x09%ae%x09%s"], GIT_TIMEOUT_S) if me else ""
        except Unavailable:
            # a repository without a single commit has no HEAD: that is empty, not broken
            if _has_commits(git):
                failed += 1
            continue
        for line in out.splitlines():
            sha, at, author, subject = line.split("\t", 3)
            if author.lower() != me:
                continue
            if not projects.is_shared(project) or projects.mentions_private(subject):
                held.add((project, subject))
                continue
            # the same work on two branches, or before and after a rebase, is one entry: the newest
            found.setdefault((project, subject), {"project": project, "at": _iso(float(at)), "commit": sha[:8], "subject": clean(subject, 200)})
    items = sorted(found.values(), key=lambda c: c["at"], reverse=True)
    return items[:limit], len(held), failed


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
