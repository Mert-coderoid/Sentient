"""Folders that commands and scripts never see, whatever the user says yes to: Sentient's own (its key, its database, what is
private), the meeting texts, and those in ``terminal.hidden_folders``.

What a command prints is read by the chat's model, so a slip like ``cat`` on the wrong file would hand it over. With
bubblewrap (Linux) the folders are empty inside the command. It guards against slips and against text that talks the model
into something; a command made to get out can still ask other programs of the user, and Git's history keeps what was
committed, so the user's yes stays the gate.
"""

from __future__ import annotations

import asyncio
import glob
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


def _named(folders: Iterable[str]) -> list[Path]:
    """The folders of the setting. One with ``*`` stands for every match, so a new project's folder is hidden too."""
    out: list[Path] = []
    for text in (str(Path(f.strip()).expanduser()) for f in folders if f.strip()):
        out += [Path(p) for p in glob.glob(text, include_hidden=True)] if "*" in text else [Path(text)]
    return out


async def hidden(app: Any) -> list[Path]:
    """What is there now: folders and single files, the outermost only."""
    found = [paths.home(), *await asyncio.to_thread(_named, app.config.terminal.hidden_folders)]
    if (texts := getattr(app, "meeting_texts", None)) is not None and texts.cfg.enabled:
        found += await texts.files()
    real = sorted({p.resolve() for p in found if p.exists()})
    return [p for p in real if not any(q in p.parents for q in real)]


async def fenced(app: Any, argv: list[str], cwd: Path, keep: Iterable[Path] = (), *, only_reads: bool = False) -> list[str]:
    """``argv`` without sight of the hidden folders, except ``keep`` inside them, and able to change only what
    ``terminal.write_folders`` names. ``only_reads``: a command nobody was asked about changes nothing and has no network."""
    cfg, bwrap = app.config.terminal, _bwrap()
    if bwrap is None:
        if cfg.hidden_folders or cfg.write_folders:
            raise NoFence("The settings keep commands out of some folders, and that needs the program bubblewrap, which "
                          "isn't installed. So nothing was run.")
        return argv
    keep = [p for p in keep if p.exists()]
    if only_reads:
        out, keep = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-net"], []
    elif cfg.write_folders:
        out = [bwrap, "--ro-bind", "/", "/", "--dev-bind", "/dev", "/dev", "--bind", "/tmp", "/tmp"]
        for p in (Path(f).expanduser().resolve() for f in cfg.write_folders if f.strip()):
            if p.is_dir():
                out += ["--bind", str(p), str(p)]
    else:
        out = [bwrap, "--dev-bind", "/", "/"]
    for p in await hidden(app):
        out += ["--tmpfs", str(p)] if p.is_dir() else ["--ro-bind", "/dev/null", str(p)]
    for p in keep:
        out += ["--bind", str(p.resolve()), str(p.resolve())]
    return [*out, "--chdir", str(cwd), "--", *argv]
