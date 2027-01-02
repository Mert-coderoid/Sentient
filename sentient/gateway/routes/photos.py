"""REST routes for the user's photos (owner: photos). For the user's own screen: no model gets a picture from here."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from sentient.gateway.deps import AUTH, get_core

router = APIRouter(prefix="/api/photos", tags=["photos"], dependencies=AUTH)


@router.get("")
async def overview(request: Request):
    service = get_core(request).photos
    return {"enabled": service.cfg.enabled, "google_photos": service.cfg.google_photos, "last": service.last}


@router.get("/{photo}")
async def picture(request: Request, photo: str, big: bool = False):
    data = await get_core(request).photos.picture(photo, big)
    if data is None:
        raise HTTPException(404, "That photo isn't there any more.")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})
