"""At most so many API requests at once, the rest wait their turn, oldest first (2026-12-15).

A request keeps its database connection from the sign-in check until its answer is sent, and needs a worker thread
again for each step in between. With more requests than connections the two waits met: every thread waited for a
connection, every connection belonged to a request waiting for a thread, and nothing moved until the pool wait ran
out (measured: 120 requests at once; before, with the sign-in check on the event loop, the whole server stood).
Fewer requests than connections can never meet that way, so a burst is served in order instead.

A request that gets no turn in DB_POOL_TIMEOUT seconds hears the same "ARS is busy" as one that gets no connection.
/health and the screens' files do not pass here. Requests run behind (?background=true) do: they use connections too.
"""
from __future__ import annotations

import asyncio

from loguru import logger
from starlette.responses import JSONResponse

from app.database.session import BUSY_TEXT


def turns_for(pool_connections: int) -> int:
    """A fifth of the connections stays free for jobs and for a request that needs a second one."""
    return max(1, pool_connections - max(2, pool_connections // 5))


class RequestGate:
    state = {"in_use": 0, "max": 0, "waiting": 0}            # read by server_watch

    def __init__(self, app, turns: int, wait: float):
        self.app, self.wait = app, wait
        self._free = asyncio.Semaphore(turns)
        self.state = RequestGate.state = {"in_use": 0, "max": turns, "waiting": 0}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        st = self.state
        st["waiting"] += 1
        try:
            await asyncio.wait_for(self._free.acquire(), self.wait)
        except asyncio.TimeoutError:
            logger.warning(f"[busy] no turn in {self.wait:.0f} s for {scope['method']} {scope['path']} "
                           f"({st['in_use']} running, {st['waiting']} waiting)")
            busy = JSONResponse(status_code=503, headers={"Retry-After": "60"},
                                content={"success": False, "message": BUSY_TEXT, "detail": BUSY_TEXT})
            return await busy(scope, receive, send)
        finally:
            st["waiting"] -= 1
        st["in_use"] += 1
        try:
            await self.app(scope, receive, send)
        finally:
            st["in_use"] -= 1
            self._free.release()
