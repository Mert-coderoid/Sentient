"""Connecting the user's own phone (gateway/phone.py): a one-time code from this computer, a token for the phone."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from sentient.gateway.auth import require_token

router = APIRouter(prefix="/api/phone", tags=["phone"])


class Claim(BaseModel):
    code: str = Field(max_length=20)


@router.post("/code", dependencies=[Depends(require_token)])
async def new_code(request: Request):
    return {"code": request.app.state.phones.new_code()}


@router.post("/claim")
async def claim(request: Request, body: Claim):
    token = request.app.state.phones.claim(body.code)
    if token is None:
        raise HTTPException(403, "That code is wrong, used or too old.")
    return {"token": token}


@router.delete("", dependencies=[Depends(require_token)])
async def forget(request: Request):
    return {"forgotten": request.app.state.phones.forget()}
