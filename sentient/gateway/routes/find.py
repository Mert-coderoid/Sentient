"""REST routes for the search over everything (owner: find). For the user's own screen: no tool and no MCP token gets here."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from sentient.gateway.deps import AUTH, get_core
from sentient.worklog.readers import Unavailable

router = APIRouter(prefix="/api/find", tags=["find"], dependencies=AUTH)

Source = Literal["file", "memory", "duty", "event", "calendar", "chat", "meeting", "phone", "session", "mail", "document", "note", "task", "commit", "photo"]


class FindBody(BaseModel):  # in the body: words in an address would end up in logs
    query: str = Field(min_length=1, max_length=500)
    since: date | None = None
    until: date | None = None
    project: str = Field("", max_length=200)
    person: str = Field("", max_length=200)
    sources: list[Source] = []


class LookedBody(BaseModel):
    until: datetime | None = None


class OpenBody(BaseModel):
    open: dict


@router.post("")
async def find(request: Request, body: FindBody):
    return await get_core(request).find.search(
        body.query, since=body.since.isoformat() if body.since else "", until=body.until.isoformat() if body.until else "",
        project=body.project, person=body.person, sources=body.sources)


@router.post("/open")
async def original(request: Request, body: OpenBody):
    try:
        found = await get_core(request).find.original(body.open)
    except Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    except (KeyError, TypeError, ValueError):
        raise HTTPException(400, "That can't be opened.") from None
    if found is None:
        raise HTTPException(404, "That isn't there any more.")
    return found


@router.get("/news")
async def news(request: Request):
    return await get_core(request).find.news()


@router.post("/looked")
async def looked(request: Request, body: LookedBody | None = None):
    until, now = body.until if body else None, datetime.now(UTC)
    await get_core(request).find.looked(min(until.astimezone(UTC), now) if until else now)
    return {"ok": True}


@router.get("/left-off")
async def left_off(request: Request):
    return await get_core(request).find.left_off()
