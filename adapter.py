"""The Nubu app as a chat channel of this Hermes.

It listens on no port. It asks the relay (an outgoing HTTPS call that stays open for a while) whether the
person said something in the app, hands that to the agent with the brief on top, and posts the agent's
words back. See link.py for the three calls and for everything that needs no Hermes.

Linking: the app gives the person a connect code. It reaches this plugin through `/nubu <code>` in any
chat with this Hermes, or `hermes nubu connect <code>` in a terminal; both leave it in the Hermes home,
where the loop below finds it within a few seconds, trades it for a key at the relay and removes it.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from datetime import date, datetime
from typing import Any, Dict, Optional

from gateway.config import Platform, PlatformConfig
from gateway.platforms._shared import extra_or_secret
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.platforms.event import MessageEvent, MessageType

from . import link

logger = logging.getLogger(__name__)

PLATFORM_NAME = "nubu"
CHAT_ID = "nubu"
USER_ID = "nubu-app-person"
CODE_EVERY = 3.0          # seconds between looks for a connect code while this Hermes is not linked
TURN_TIMEOUT = 240.0      # seconds the agent gets for one turn before the next one is handed over
MIN_GAP = 1.0             # seconds between two calls that brought nothing: never ask in a tight loop
PAIR_TRIES = 5            # times a connect code is offered again when the relay does not answer
BACKOFF = (2, 5, 10, 30, 60)


def hermes_home() -> str:
    from hermes_constants import get_hermes_home
    return str(get_hermes_home())


class NubuAppAdapter(BasePlatformAdapter):
    MAX_MESSAGE_LENGTH = link.MAX_REPLY

    def __init__(self, config: PlatformConfig):
        super().__init__(config, Platform(PLATFORM_NAME))
        extra = config.extra or {}
        self._home = str(extra.get("home") or hermes_home())
        self._relay_url = str(extra_or_secret(extra, "relay", "NUBU_RELAY_URL", link.DEFAULT_RELAY)
                              or link.DEFAULT_RELAY).rstrip("/")
        self._agent_name = str(extra.get("agent_name") or "Hermes")
        self._wait = int(extra.get("wait") or 25)
        self._state: dict = {}
        self._brief = ""
        self._session = None
        self._relay: Optional[link.Relay] = None
        self._task: Optional[asyncio.Task] = None
        self._turn_id = ""                       # the turn the agent is answering now
        self._turn_done: Optional[asyncio.Event] = None
        self._recent: deque = deque(maxlen=64)   # turns already handed to the agent
        self._pair_tries = 0

    # -- lifecycle ---------------------------------------------------------

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        if not link.relay_ok(self._relay_url):
            logger.error("nubu-app: the relay address must be https; not starting")
            return False
        import aiohttp
        self._session = aiohttp.ClientSession()
        self._use_state(link.load_state(self._home))
        self._turn_done = asyncio.Event()
        self._task = asyncio.create_task(self._run())
        self._mark_connected()
        logger.info("nubu-app: %s", "linked, asking the relay" if self._state else "waiting for a connect code")
        return True

    async def disconnect(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        if self._session is not None:
            await self._session.close()
            self._session = None
        self._mark_disconnected()

    def _use_state(self, state: dict) -> None:
        # a key is only ever sent to the relay it was given by
        if state and state.get("relay") != self._relay_url:
            logger.warning("nubu-app: the saved link belongs to another relay; waiting for a new connect code")
            state = {}
        self._state = state
        self._relay = link.Relay(self._session, self._relay_url, str(state.get("key") or ""))
        self._brief = link.read_brief(state.get("person"), _day(state.get("paired_on"))) if state else ""

    # -- the loop ----------------------------------------------------------

    async def _run(self) -> None:
        fails = 0
        while True:
            try:
                code = link.take_code(self._home)
                if code:
                    try:
                        await self._pair(code)
                        self._pair_tries = 0
                    except (link.Gone, asyncio.CancelledError):
                        self._pair_tries = 0
                        raise
                    except Exception:
                        # The relay did not answer. The code is still good there: offer it again.
                        self._pair_tries += 1
                        if self._pair_tries < PAIR_TRIES:
                            link.put_code(self._home, code)
                        else:
                            self._pair_tries = 0
                            logger.warning("nubu-app: gave up on this connect code; ask the app for a new one")
                        raise
                elif not self._state:
                    await asyncio.sleep(CODE_EVERY)
                else:
                    began = time.monotonic()
                    data = await self._relay.inbox(self._wait)
                    self._person_changed(data.get("person"))
                    turns = data.get("turns") or []
                    for turn in turns:
                        await self._take(turn)
                    if not turns:
                        gap = MIN_GAP - (time.monotonic() - began)
                        if gap > 0:
                            await asyncio.sleep(gap)
                fails = 0
            except asyncio.CancelledError:
                raise
            except link.Gone as exc:
                if self._state:
                    logger.warning("nubu-app: the link ended (%s); waiting for a new connect code", exc)
                    link.forget_state(self._home)
                    self._use_state({})
                else:
                    logger.warning("nubu-app: %s", exc)
            except Exception as exc:
                wait = BACKOFF[min(fails, len(BACKOFF) - 1)]
                fails += 1
                logger.warning("nubu-app: the relay did not answer (%s); again in %ss", type(exc).__name__, wait)
                await asyncio.sleep(wait)

    async def _pair(self, code: str) -> None:
        fresh = link.Relay(self._session, self._relay_url)
        data = await fresh.pair(code, self._agent_name)
        person = data.get("person") if isinstance(data.get("person"), dict) else {}
        state = {"key": fresh.key, "relay": self._relay_url, "person": link.person_fields(person),
                 "paired_on": date.today().isoformat()}
        link.save_state(self._home, state)
        self._use_state(state)
        logger.info("nubu-app: linked")

    def _person_changed(self, person) -> None:
        """The person changed their guide, language or times in the app: the brief follows."""
        if not isinstance(person, dict) or not self._state:
            return
        fields = dict(link.person_fields(person), connected_on=self._state["person"].get("connected_on", ""))
        if fields != self._state.get("person"):
            state = dict(self._state, person=fields)
            link.save_state(self._home, state)
            self._use_state(state)

    async def _take(self, turn: dict) -> None:
        turn_id = link.one_line((turn or {}).get("id") if isinstance(turn, dict) else "", 64)
        if not turn_id:
            return
        # Tell the relay the turn arrived: until then it keeps the turn and hands it over again, in
        # case the call that carried it went to a connection that was dead. So a turn can come twice.
        again = turn_id in self._recent
        self._recent.append(turn_id)
        await self._post({"id": turn_id, "got": True})
        if again:
            return
        name = self._state["person"].get("name", "")
        text = link.turn_text(turn, name)
        if text is None:
            await self._post({"id": turn_id, "done": True, "ok": False, "error": "UNKNOWN_KIND"})
            return
        event = MessageEvent(text=text, message_type=MessageType.TEXT)
        event.channel_prompt = self._brief
        event.source = self.build_source(chat_id=CHAT_ID, chat_name="Nubu app", chat_type="dm",
                                         user_id=USER_ID, user_name=name)
        event.user_id = USER_ID
        event.user_name = name
        event.message_id = turn_id
        event.timestamp = datetime.now()
        self._turn_id = turn_id
        self._turn_done.clear()
        try:
            await self.handle_message(event)
            await asyncio.wait_for(self._turn_done.wait(), TURN_TIMEOUT)
        except asyncio.TimeoutError:
            logger.warning("nubu-app: the agent did not finish a turn in %ss", int(TURN_TIMEOUT))
            await self._post({"id": turn_id, "done": True, "ok": False, "error": "TIMEOUT"})
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("nubu-app: handing a turn to the agent failed")
            await self._post({"id": turn_id, "done": True, "ok": False, "error": "AGENT"})
        finally:
            self._turn_id = ""

    async def _post(self, body: dict) -> bool:
        try:
            await self._relay.reply(body)
            return True
        except link.Gone:
            raise
        except Exception as exc:
            logger.warning("nubu-app: could not post to the relay (%s)", type(exc).__name__)
            return False

    # -- what Hermes calls ---------------------------------------------------

    async def on_processing_complete(self, event: MessageEvent, outcome) -> None:
        turn_id = str(getattr(event, "message_id", "") or "")
        ok = str(getattr(outcome, "value", outcome)) == "success"
        if turn_id:
            try:
                await self._post({"id": turn_id, "done": True, "ok": ok})
            except link.Gone:
                pass   # the loop notices at its next call
        if turn_id == self._turn_id and self._turn_done is not None:
            self._turn_done.set()

    async def send(self, chat_id: str, content: str, reply_to: Optional[str] = None,
                   metadata: Optional[Dict[str, Any]] = None) -> SendResult:
        turn_id = self._turn_id
        if not self._state or self._relay is None:
            return SendResult(success=False, error="the Nubu app is not linked")
        parsed = link.parse_reply(content)
        if not (parsed["text"] or parsed["draft"] or parsed["remember"]):
            return SendResult(success=True, message_id=uuid.uuid4().hex[:12])
        # Words outside a turn (a reminder, a cron job that delivers here) go as a message of their own.
        body = dict(parsed, id=turn_id) if turn_id else dict(parsed, id="", push=True)
        try:
            sent = await self._post(body)
        except link.Gone:
            sent = False
        if not sent:
            return SendResult(success=False, error="the relay did not take the reply")
        return SendResult(success=True, message_id=uuid.uuid4().hex[:12])

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        return {"name": "Nubu app", "type": "dm"}

    # -- for the commands ----------------------------------------------------

    def status(self) -> str:
        if not self._state:
            return "The Nubu app is not linked to this Hermes yet."
        p = self._state.get("person", {})
        return f"The Nubu app is linked: {p.get('name', '')}, since {self._state.get('paired_on', '')}."


def _day(text) -> date | None:
    try:
        return date.fromisoformat(str(text))
    except ValueError:
        return None


def check_requirements() -> bool:
    try:
        import aiohttp  # noqa: F401
    except ImportError:
        return False
    return True
