"""REST routes for proactivity. OWNER: MEMORY/PROACTIVITY AGENT. Contract: docs/API.md section 6."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from sentient.gateway.deps import AUTH, get_core
from sentient.proactivity.brief import BriefError
from sentient.proactivity.service import SuggestionError
from sentient.signals import unsaid

router = APIRouter(prefix="/api/proactivity", tags=["proactivity"], dependencies=AUTH)


@router.post("/suggestions/{notification_id}")
async def act_on_suggestion(request: Request, notification_id: str, body: dict):
    s = get_core(request)
    try:
        return await s.proactivity.act_on_suggestion(notification_id, str(body.get("action", "")))
    except SuggestionError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.post("/suggestions/{notification_id}/rating")
async def rate_suggestion(request: Request, notification_id: str, body: dict):
    try:
        return await get_core(request).proactivity.rate(notification_id, str(body.get("value", "")))
    except SuggestionError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.get("/status")
async def status(request: Request):
    return await get_core(request).proactivity.status()


@router.get("/report")
async def report(request: Request, days: int = 7):
    return await get_core(request).signals.report(max(1, min(90, days)))


@router.get("/duties")
async def duties(request: Request):
    return await get_core(request).signals.duties()


@router.post("/duties/{key}")
async def answer_duty(request: Request, key: str, body: dict):
    """The user's word: ``done``, ``dropped``, ``postponed`` for some ``days``, or ``open`` (it was closed by mistake)."""
    signals, state, days = get_core(request).signals, str(body.get("state", "")), body.get("days", 1)
    if state not in ("done", "dropped", "open", "postponed"):
        raise HTTPException(400, "state must be done, dropped, postponed or open")
    if state == "postponed" and not (isinstance(days, int) and 1 <= days <= 90):
        raise HTTPException(400, "days must be a number from 1 to 90")
    changed = await (signals.reopen_duty(key) if state == "open" else signals.postpone_duty(key, days) if state == "postponed"
                     else signals.close_duty(key, state))
    if not changed:
        raise HTTPException(404, "There is nothing to change under this key.")
    return {"ok": True}


@router.get("/links")
async def links(request: Request, days: int = 30):
    return await get_core(request).signals.links(max(1, min(90, days)))


@router.post("/links")
async def judge_link(request: Request, body: dict):
    """The user's word on whether a duty and an event are one matter. ``related: false`` undoes a link."""
    if not isinstance(body.get("related"), bool):
        raise HTTPException(400, "related must be true or false")
    undone = await get_core(request).signals.judge_link(str(body.get("key", "")), str(body.get("ref", "")), body["related"])
    if undone is None:
        raise HTTPException(404, "There is no such pair.")
    return {"ok": True, "undone": undone}


@router.get("/unsaid")
async def not_told(request: Request):
    """A few open things of this week that were not told, private ones too."""
    return await unsaid.listed(get_core(request).signals)


@router.post("/unsaid/{key}")
async def judge_silence(request: Request, key: str, body: dict):
    """The user's word on whether ``key`` should have been told."""
    if not isinstance(body.get("should"), bool):
        raise HTTPException(400, "should must be true or false")
    if not await unsaid.rate(get_core(request).signals, key, body["should"]):
        raise HTTPException(404, "There is nothing to answer under this key.")
    return {"ok": True}


@router.get("/closings")
async def closings(request: Request, days: int = 30):
    return await get_core(request).signals.closings(max(1, min(90, days)))


@router.post("/closings/{number}")
async def judge_closing(request: Request, number: int, body: dict):
    """The user's word on whether something was rightly closed. ``right: false`` opens it again."""
    if not isinstance(body.get("right"), bool):
        raise HTTPException(400, "right must be true or false")
    if not await get_core(request).signals.judge_closing(number, body["right"]):
        raise HTTPException(404, "There is no such closing.")
    return {"ok": True}


@router.post("/poll-now")
async def poll_now(request: Request):
    return await get_core(request).proactivity.poll_now()


@router.get("/preferences")
async def preferences(request: Request):
    return await get_core(request).proactivity.preferences()


@router.delete("/preferences/{suggestion_type}")
async def reset_preference(request: Request, suggestion_type: str):
    return {"ok": await get_core(request).proactivity.reset_preference(suggestion_type)}


# ----------------------------------------------------------------------------- Daily Brief
@router.get("/brief")
async def brief_state(request: Request):
    return await get_core(request).proactivity.brief.state()


@router.post("/brief")
async def brief_setup(request: Request, body: dict | None = None):
    try:
        return await get_core(request).proactivity.brief.setup(body or {})
    except BriefError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/brief/run")
async def brief_run(request: Request, body: dict | None = None):
    try:
        return await get_core(request).proactivity.brief.run_now((body or {}).get("kind") or "morning")
    except BriefError as exc:
        raise HTTPException(exc.status, exc.detail) from exc


@router.post("/brief/feedback")
async def brief_feedback(request: Request, body: dict):
    try:
        return await get_core(request).proactivity.brief.feedback(
            str(body.get("brief_id") or ""), str(body.get("value") or ""),
            item=body.get("item_id") or None, section=body.get("section") or None,
        )
    except BriefError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
