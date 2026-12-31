"""Talking about a private notice with the model on this computer (signals/private_chat.py)."""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from sentient.gateway.deps import AUTH, get_core
from sentient.worklog.readers import Unavailable

router = APIRouter(prefix="/api/private-chats", tags=["private chats"], dependencies=AUTH)


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


async def _notice(request: Request, notification_id: str) -> dict:
    row = await get_core(request).signals.private.notice(notification_id)
    if row is None:
        raise HTTPException(404, "That notice isn't there, or it isn't a private one.")
    return row


@router.get("/{notification_id}")
async def read(request: Request, notification_id: str):
    row = await _notice(request, notification_id)
    chat = get_core(request).signals.private
    chat.get_ready(notification_id)
    said = await chat.said(notification_id)
    return {"notice": {"id": row["id"], "message": row["body"], "created_at": row["created_at"]}, "messages": said}


@router.get("/{notification_id}/mail")
async def mail(request: Request, notification_id: str):
    """The mail behind it, for the user's own eyes."""
    await _notice(request, notification_id)
    try:
        messages = await get_core(request).signals.private.conversation(notification_id)
    except Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return {"messages": [{"who": m.who, "mine": m.mine, "at": m.at, "text": m.text, "files": [name for name, _ in m.attached]} for m in messages]}


@router.post("/{notification_id}")
async def ask(request: Request, notification_id: str, body: Question):
    """One JSON object a line: ``{"text"}`` pieces, then ``{"done"}`` or ``{"error"}``."""
    await _notice(request, notification_id)
    chat = get_core(request).signals.private

    async def lines():
        try:
            async for piece in chat.ask(notification_id, body.text):
                yield json.dumps({"text": piece}, ensure_ascii=False) + "\n"
            yield json.dumps({"done": True}) + "\n"
        except Unavailable as exc:
            yield json.dumps({"error": str(exc)}) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")
