"""A stand in for the relay, for tests on this computer only: the three calls the plugin makes, kept in memory.

    stub = RelayStub(code="NUBU7K2M", person={...}); url = await stub.start()   # http://127.0.0.1:<port>/h
    stub.say({"kind": "react", ...})   # what the person does in the app
    await stub.wait_replies(1)         # what the plugin posted back
"""

from __future__ import annotations

import asyncio

from aiohttp import web

KEY = "test-key-not-a-secret"


class RelayStub:
    def __init__(self, code: str = "NUBU7K2M", person: dict | None = None):
        self.code, self.person = code, person or {}
        self.paired: list[dict] = []
        self.replies: list[dict] = []
        self.queue: list[dict] = []
        self.revoked = False
        self.acks: list[str] = []      # turns the plugin said it got
        self.pair_fails = 0            # this many pairings are answered with "try later" first
        self.inbox_calls = 0
        self._next = 1
        self._new = asyncio.Event()
        self._runner: web.AppRunner | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_post("/h/pair", self._pair)
        app.router.add_get("/h/inbox", self._inbox)
        app.router.add_post("/h/reply", self._reply)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/h"

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    def say(self, turn: dict) -> str:
        turn = dict(turn, id=f"t{self._next}")
        self._next += 1
        self.queue.append(turn)
        self._new.set()
        return turn["id"]

    async def wait_replies(self, count: int, timeout: float = 5.0) -> list[dict]:
        end = asyncio.get_event_loop().time() + timeout
        while len(self.replies) < count and asyncio.get_event_loop().time() < end:
            await asyncio.sleep(0.02)
        return self.replies

    def _ok(self, request: web.Request) -> bool:
        return not self.revoked and request.headers.get("Authorization") == f"Bearer {KEY}"

    async def _pair(self, request: web.Request) -> web.Response:
        body = await request.json()
        if self.pair_fails:
            self.pair_fails -= 1
            return web.json_response({"error": "TRY_LATER"}, status=429)
        if body.get("code") != self.code or self.paired:   # a code works once
            return web.json_response({"error": "CODE_GONE"}, status=410)
        self.paired.append(body)
        return web.json_response({"key": KEY, "person": self.person})

    async def _inbox(self, request: web.Request) -> web.Response:
        self.inbox_calls += 1
        if not self._ok(request):
            return web.json_response({"error": "KEY_GONE"}, status=401)
        wait = min(float(request.query.get("wait", "1")), 0.3)   # tests do not sit out a real long poll
        if not self.queue:
            self._new.clear()
            try:
                await asyncio.wait_for(self._new.wait(), wait)
            except asyncio.TimeoutError:
                pass
        turns, self.queue = self.queue, []
        return web.json_response({"turns": turns, "person": self.person})

    async def _reply(self, request: web.Request) -> web.Response:
        if not self._ok(request):
            return web.json_response({"error": "KEY_GONE"}, status=401)
        body = await request.json()
        if body.get("got"):
            self.acks.append(body.get("id"))
        else:
            self.replies.append(body)
        return web.json_response({"ok": True})
