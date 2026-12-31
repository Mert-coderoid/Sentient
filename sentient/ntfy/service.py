"""Suggestions on the phone through the user's own ntfy server, with buttons for the user's answer.

Three answers are kept apart: how good a notice was (a rating), how the duty it is about stands (done, dropped, put
off), and whether two connected things belong together. None of them says anything about the others. Nothing on the phone
can approve or start anything: a pressed button writes ``s:<notification id> <answer>`` to a second topic, which this
service reads. The token inside a button can write to that topic and do nothing else, and an answer counts only for a
suggestion Sentient itself sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta

import httpx

from sentient import secrets as keychain
from sentient.config.schema import NtfyConfig
from sentient.proactivity.service import RATINGS, SuggestionError
from sentient.services import Service
from sentient.signals.texts import say
from sentient.store.db import now_iso
from sentient.tools.sensitive import mask

log = logging.getLogger(__name__)

TOKEN = "ntfy_token"  # may publish to ``topic``
READ_TOKEN = "ntfy_reply_read_token"  # may read ``reply_topic``
BUTTON_TOKEN = "ntfy_reply_write_token"  # travels in the buttons: may only write to ``reply_topic``
LAST_REPLY = "ntfy.last_reply"
FIRST = ("useful", "useless", "more")  # Android shows at most three buttons
MORE = ("known", "wrong", "later")
DUTY, DUTY_MORE, DUTY_RATE = ("done", "postpone", "more"), ("dropped", "wrong", "rate"), ("useful", "useless", "known")
PUT_OFF = {"day": 1, "days": 3, "week": 7}
PAIR = {"same": True, "apart": False}
CLOSING = {"yes": True, "notyet": False}
ASKS_ON = ("more", "postpone", "rate")  # these lead to other buttons
QUIET = 2  # priority of what only confirms an answer
MAX_AGE = timedelta(hours=12)
LOOK_EVERY_S = 60
RETRY_S = 15
_REPLY = re.compile(r"^s:([0-9a-f]{32}) ([a-z]{3,9})$")


class NtfyService(Service):
    name = "ntfy"
    model_kind = "background"

    @property
    def cfg(self):
        return self.app.config.ntfy

    async def start(self) -> None:
        if self.app.enable_background:
            self._loops.append(asyncio.create_task(self._send_loop(), name="ntfy:send"))
            self._loops.append(asyncio.create_task(self._reply_loop(), name="ntfy:replies"))

    def _client(self, **kw) -> httpx.AsyncClient:
        return httpx.AsyncClient(trust_env=False, **kw)

    # ------------------------------------------------------------------ to the phone
    async def _send_loop(self) -> None:
        async with self.app.bus.subscribe() as queue:
            while True:
                try:
                    if self.cfg.enabled:
                        await self.send_waiting()
                except Exception as exc:
                    log.warning("the phone could not be reached: %s", type(exc).__name__)
                try:
                    async with asyncio.timeout(LOOK_EVERY_S):
                        while (await queue.get()).get("type") != "notification.new":
                            pass
                    await asyncio.sleep(1)  # its row turns pending right after the event
                except TimeoutError:
                    pass

    async def send_waiting(self) -> int:
        """Send every open suggestion that hasn't gone out since it was last delivered."""
        rows = await self.app.store.fetchall(
            "SELECT s.notification_id AS nid, s.payload FROM proactive_suggestions s LEFT JOIN ntfy_sent n"
            " ON n.notification_id = s.notification_id WHERE s.status = 'pending' AND s.notification_id IS NOT NULL"
            " AND s.brief_id IS NULL AND s.delivered_at >= ? AND (n.sent_at IS NULL OR n.sent_at < s.delivered_at)"
            " ORDER BY s.delivered_at",
            ((datetime.now(UTC) - MAX_AGE).isoformat(),),
        )
        for r in rows:
            suggestion = json.loads(r["payload"])["suggestion"]
            about, _ = await self.app.signals.about(r["nid"])
            await self._publish(self._message(r["nid"], suggestion["description"], {"duty": DUTY, "link": tuple(PAIR), "closing": tuple(CLOSING)}.get(about, FIRST)))
            await self.app.store.execute(
                "INSERT OR REPLACE INTO ntfy_sent(notification_id, sent_at) VALUES(?,?)", (r["nid"], now_iso())
            )
        return len(rows)

    def _message(self, nid: str, text: str, answers: tuple[str, ...], priority: int | None = None) -> dict:
        cfg = self.cfg
        labels = NtfyConfig().labels | cfg.labels
        out = {
            "topic": cfg.topic, "title": self.app.config.assistant.name, "message": mask(text)[:3500],
            "priority": priority or cfg.priority, "sequence_id": nid,  # the details replace the first message
        }
        if at := self.app.config.gateway.phone_url:
            out["click"] = f"{at.rstrip('/')}/#/chat?about={nid}"
        token = keychain.get_secret(BUTTON_TOKEN)
        if token and cfg.reply_topic:
            out["actions"] = [
                {"action": "http", "label": labels.get(a, a), "method": "POST", "clear": a not in ASKS_ON,
                 "url": f"{(cfg.phone_url or cfg.url).rstrip('/')}/{cfg.reply_topic}",
                 "headers": {"Authorization": f"Bearer {token}"}, "body": f"s:{nid} {a}"}
                for a in answers
            ]
        return out

    async def _publish(self, body: dict) -> None:
        async with self._client(timeout=10) as client:
            r = await client.post(self.cfg.url, json=body, headers=self._auth(TOKEN))
            r.raise_for_status()

    @staticmethod
    def _auth(name: str) -> dict[str, str]:
        token = keychain.get_secret(name)
        return {"Authorization": f"Bearer {token}"} if token else {}

    # ------------------------------------------------------------------ from the phone
    async def _reply_loop(self) -> None:
        while True:
            try:
                if self.cfg.enabled and self.cfg.reply_topic:
                    await self._read_replies()
            except Exception as exc:
                log.info("reading answers from the phone stopped: %s", type(exc).__name__)
            await asyncio.sleep(RETRY_S)

    async def _read_replies(self) -> None:
        """Follow the answers topic. Those given while Sentient was off come first."""
        since = await self.app.store.get_meta(LAST_REPLY)
        if not since:
            since = str(int(time.time()))
            await self.app.store.set_meta(LAST_REPLY, since)
        url = f"{self.cfg.url.rstrip('/')}/{self.cfg.reply_topic}/json"
        # the server says something every 45 seconds: longer silence means the connection is dead
        async with self._client(timeout=httpx.Timeout(10, read=120)) as client, client.stream(
            "GET", url, params={"since": since}, headers=self._auth(READ_TOKEN)
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                event = json.loads(line) if line.strip() else {}
                if event.get("event") == "message":
                    try:
                        await self.on_reply(str(event.get("message") or ""))
                    except httpx.HTTPError:
                        raise  # not marked as read: asked again after reconnecting
                    except Exception:
                        log.exception("an answer from the phone could not be stored")
                    await self.app.store.set_meta(LAST_REPLY, str(event["id"]))

    async def on_reply(self, text: str) -> bool:
        m = _REPLY.match(text.strip())
        if not m:
            return False
        nid, answer = m.groups()
        if not await self.app.store.fetchone("SELECT 1 FROM ntfy_sent WHERE notification_id = ?", (nid,)):
            return False
        about, what = await self.app.signals.about(nid)
        if answer in ASKS_ON:  # no answer yet: shows when somebody gives up halfway
            await self.app.signals.count(f"pressed:{answer}")
        try:
            if about == "duty" and answer in ("done", "dropped", "open", "postpone", "rate", *PUT_OFF):
                return await self._on_duty(nid, what, answer)
            if about == "link" and answer in PAIR:
                return await self._on_link(nid, what, PAIR[answer])
            if about == "closing" and answer in CLOSING:
                if not await self.app.signals.judge_closing(int(what), CLOSING[answer]):
                    return False
                await self._publish(self._message(nid, say(self.app.config.assistant.language, "said_right" if CLOSING[answer] else "said_wrong"), (), QUIET))
                return True
            if answer == "more":
                await self._publish(self._message(nid, await self.app.proactivity.details(nid), DUTY_MORE if about == "duty" else MORE))
            elif answer in RATINGS:
                await self.app.proactivity.rate(nid, answer, channel="ntfy")
            else:
                return False
        except SuggestionError as exc:
            log.info("answer from the phone not used: %s", exc.detail)
            return False
        return True

    async def _on_duty(self, nid: str, key: str, answer: str) -> bool:
        """The user's word on the duty itself. It is no rating, so it teaches nothing about notices."""
        signals = self.app.signals
        text = (await self.app.proactivity.details(nid)).split("\n")[0]
        if answer in ("postpone", "rate"):
            # as loud as the notice itself: Android moves a quieter one out of sight before it is answered
            await self._publish(self._message(nid, text, tuple(PUT_OFF) if answer == "postpone" else DUTY_RATE))
            return True
        day = None
        if answer in PUT_OFF:
            done = day = await signals.postpone_duty(key, PUT_OFF[answer])
        else:
            done = await (signals.reopen_duty(key) if answer == "open" else signals.close_duty(key, answer))
        if not done:
            return False
        await signals.count(f"phone:{answer}")
        said = say(self.app.config.assistant.language, f"said_{'postponed' if day else answer}", line=text, day=day)
        await self._publish(self._message(nid, said, ("open", "rate") if answer in ("done", "dropped") else ("done", "dropped", "rate"), QUIET))
        return True

    async def _on_link(self, nid: str, pair: str, related: bool) -> bool:
        key, ref = pair.split("|", 1)
        undone = await self.app.signals.judge_link(key, ref, related)
        if undone is None:
            return False
        await self._publish(self._message(nid, say(self.app.config.assistant.language, "said_same" if related else "said_undone" if undone else "said_apart"), (), QUIET))
        return True
