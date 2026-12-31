"""Connecting the user's own phone (gateway/phone.py): a one-time code from this computer, a token for the phone."""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from sentient.gateway import trusted
from sentient.gateway.auth import require_token

router = APIRouter(prefix="/api/phone", tags=["phone"])


class Claim(BaseModel):
    code: str = Field(max_length=20)


@router.post("/code", dependencies=[Depends(require_token)])
async def new_code(request: Request):
    return {"code": request.app.state.phones.new_code()}


@router.post("/ask")
async def ask(request: Request):
    """The sign-in page's own request for a code. The answer only says which way it went."""
    app, phones = request.app.state.sentient, request.app.state.phones
    if not (app.config.gateway.phone_login and request.headers.get("tailscale-user-login")):
        raise HTTPException(403, "Only for the sign-in page on your phone.")
    before = phones.asked()
    if before is None:
        raise HTTPException(429, "Too many codes were asked for. Wait ten minutes.")
    way = await trusted.hand_over(app, phones.new_code(), before)
    if way is None:
        raise HTTPException(503, "No way to your phone that was set up before is open now.")
    return {"way": way}


@router.post("/claim")
async def claim(request: Request, body: Claim):
    token = request.app.state.phones.claim(body.code)
    if token is None:
        raise HTTPException(403, "That code is wrong, used or too old.")
    with contextlib.suppress(Exception):  # signing in doesn't depend on the notice
        async with asyncio.timeout(trusted.WAIT_S):
            await trusted.tell(request.app.state.sentient, "phone_connected")
    return {"token": token}


@router.delete("", dependencies=[Depends(require_token)])
async def forget(request: Request):
    return {"forgotten": request.app.state.phones.forget()}
