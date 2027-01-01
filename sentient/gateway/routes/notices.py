"""What a notice rests on, for the user's own eyes (signals/behind.py)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from sentient.gateway.deps import AUTH, get_core
from sentient.worklog.readers import Unavailable

router = APIRouter(prefix="/api/notices", tags=["notices"], dependencies=AUTH)


@router.get("/{notification_id}/mail")
async def mail(request: Request, notification_id: str):
    """The mails behind it, the same words the model is given."""
    behind = get_core(request).signals.behind
    if await behind.notice(notification_id) is None:
        raise HTTPException(404, "That notice isn't there any more.")
    try:
        messages = await behind.messages(notification_id)
    except Unavailable as exc:
        raise HTTPException(503, str(exc)) from None
    return {"messages": [{"who": m.who, "mine": m.mine, "at": m.at, "text": m.text, "files": [name for name, _ in m.attached]} for m in messages]}
