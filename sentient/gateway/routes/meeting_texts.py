"""REST routes for the user's meeting texts (owner: meeting_texts). For the user's own screen: no tool and no MCP token gets
here."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from sentient.gateway.deps import AUTH, get_core

router = APIRouter(prefix="/api/meeting-texts", tags=["meeting-texts"], dependencies=AUTH)


class FindBody(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    project: str = ""
    everywhere: bool = False  # don't narrow it to the project the question names


class FileBody(BaseModel):  # in the body: a path in an address would end up in logs
    file: str


@router.get("")
async def list_meetings(request: Request):
    return await get_core(request).meeting_texts.list()


@router.post("/search")
async def find(request: Request, body: FindBody):
    return await get_core(request).meeting_texts.find(body.query, body.project, body.everywhere)


@router.post("/text")
async def text(request: Request, body: FileBody):
    found = await get_core(request).meeting_texts.text(body.file)
    if found is None:
        raise HTTPException(404, "That meeting text isn't there anymore.")
    return {"text": found, "points": await get_core(request).meeting_texts.agreed(file=body.file)}
