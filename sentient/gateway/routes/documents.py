"""REST routes for the user's documents (owner: documents). A press on this page is the user's own yes, so it may carry out a list."""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from sentient.documents.moves import Refused
from sentient.gateway.deps import AUTH, get_core
from sentient.worklog.readers import Unavailable

router = APIRouter(prefix="/api/documents", tags=["documents"], dependencies=AUTH)
PLAIN = {".md", ".txt", ".csv", ".eml"}


class ListBody(BaseModel):
    type: str = ""
    about: str = Field("", max_length=200)
    words: str = Field("", max_length=300)
    warranty_until: str = Field("", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    due_until: str = Field("", pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    copies: bool = False
    limit: int = Field(60, ge=1, le=200)


def _kind(path: Path) -> tuple[str, bool]:
    """What a browser is told, and whether it may show it itself. A drawing that could carry a script is only downloaded."""
    kind = "text/plain; charset=utf-8" if path.suffix.lower() in PLAIN else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return kind, kind != "image/svg+xml" and (kind.startswith(("text/plain", "image/")) or kind == "application/pdf")


@router.get("")
async def overview(request: Request):
    return await get_core(request).documents.overview()


@router.post("/list")
async def listed(request: Request, body: ListBody):
    return await get_core(request).documents.listed(**body.model_dump())


@router.get("/{doc}")
async def one(request: Request, doc: str):
    found = await get_core(request).documents.one(doc)
    if found is None:
        raise HTTPException(404, "That document isn't there any more.")
    return found


@router.get("/{doc}/file")
async def file(request: Request, doc: str):
    """The file itself, from where it lies now."""
    service = get_core(request).documents
    found = await service.one(doc)
    for place in found["places"] if found else []:
        path = Path(place)
        if path.is_symlink() or not path.is_file() or not any(path.resolve().is_relative_to(r) for r in service.roots()):
            continue
        kind, shown = _kind(path)
        return FileResponse(path, media_type=kind, filename=path.name, content_disposition_type="inline" if shown else "attachment", headers={"X-Content-Type-Options": "nosniff"})
    try:
        copy = await service.elsewhere.original(doc) if found else None
    except Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    if copy is None:
        raise HTTPException(404, "The file isn't there any more.")
    kind, shown = _kind(Path(copy[0]))
    headers = {"X-Content-Type-Options": "nosniff", "Content-Disposition": f"{'inline' if shown else 'attachment'}; filename*=UTF-8''{quote(copy[0])}"}
    return Response(copy[1], media_type=kind, headers=headers)


@router.post("/plans/{plan}/{what}")
async def plan(request: Request, plan: str, what: Literal["carry-out", "take-back", "drop"]):
    moves = get_core(request).documents.moves
    try:
        if what == "drop":
            return {"dropped": await moves.drop(plan)}
        return await (moves.carry_out(plan) if what == "carry-out" else moves.take_back(plan))
    except Refused as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/links/{link}/{what}")
async def link(request: Request, link: int, what: Literal["agree", "untie"]):
    links = get_core(request).documents.links
    return {"ok": await (links.agree(link) if what == "agree" else links.untie(link))}
