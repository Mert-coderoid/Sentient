"""Folders that commands and scripts never see, whatever the user says yes to: Sentient's own (its key, its database, what is
private), the meeting texts, and those in ``terminal.hidden_folders``.

What a command prints is read by the chat's model, so a slip like ``cat`` on the wrong file would hand it over. With
bubblewrap (Linux) the folders are empty inside the command. It guards against slips and against text that talks the model
into something; a command made to get out can still ask other programs of the user, and Git's history keeps what was
committed, so the user's yes stays the gate.
"""

from __future__ import annotations

import logging
import shutil
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from sentient import paths

log = logging.getLogger(__name__)


class NoFence(RuntimeError):
    """The settings hide folders, but this computer can't."""


def _bwrap() -> str | None:
    return shutil.which("bwrap") if sys.platform.startswith("linux") else None


async def hidden(app: Any) -> list[Path]:
    """What is there now: folders and single files, the outermost only."""
    found = [paths.home(), *(Path(f).expanduser() for f in app.config.terminal.hidden_folders if f.strip())]
    if (texts := getattr(app, "meeting_texts", None)) is not None and texts.cfg.enabled:
        found += await texts.files()
    real = sorted({p.resolve() for p in found if p.exists()})
    return [p for p in real if not any(q in p.parents for q in real)]


async def fenced(app: Any, argv: list[str], cwd: Path, keep: Iterable[Path] = ()) -> list[str]:
    """``argv`` without sight of the hidden folders, except ``keep`` inside them."""
    bwrap = _bwrap()
    if bwrap is None:
        if app.config.terminal.hidden_folders:
            raise NoFence("Some folders are hidden from commands in the settings, and that needs the program bubblewrap, which "
                          "isn't installed. So nothing was run.")
        return argv
    out = [bwrap, "--dev-bind", "/", "/"]
    for p in await hidden(app):
        out += ["--tmpfs", str(p)] if p.is_dir() else ["--ro-bind", "/dev/null", str(p)]
    for p in keep:
        if p.exists():
            out += ["--bind", str(p.resolve()), str(p.resolve())]
    return [*out, "--chdir", str(cwd), "--", *argv]
