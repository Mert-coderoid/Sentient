"""REST routes for what the user's phone announced (owner: handset). For the user's own screen: no tool and no MCP token
gets here. Signing a phone in is another matter: ``phone``."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from sentient.gateway.deps import AUTH, get_core

router = APIRouter(prefix="/api/handset", tags=["handset"], dependencies=AUTH)


class CallBody(BaseModel):
    answer: Literal["returned", "no_need"] | None = None  # None: open again


@router.get("")
async def overview(request: Request):
    return await get_core(request).handset.overview()


@router.get("/chats/{chat}")
async def chat(request: Request, chat: str):
    return {"messages": await get_core(request).handset.chat(chat)}


@router.post("/calls/{number}")
async def settle(request: Request, number: int, body: CallBody):
    if not await get_core(request).handset.settle(number, body.answer):
        raise HTTPException(404, "That call isn't there anymore.")
    return {"ok": True}
