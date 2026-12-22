"""Does the server answer, and if not, what is it doing? (2026-12-15)

One process serves every user from one event loop. Work that blocks it stops everybody, login included, and until
now nothing said what had blocked it (14-Dec-2026, 16:06 IST: found by hand from a thread dump). This module:

- `[loop-lag]` in the log when the loop has not run for LATE seconds, with what it is doing at that moment, and
  again when it runs again, with how long it took;
- `[busy]` once a minute while a connection pool or the request gate is more than HIGH in use;
- the figures /health and /health/deep answer with.

The loop beats every TICK; a plain thread looks at the last beat, so it can still write while the loop stands.
"""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

from loguru import logger

from app.core.ist_time import now_ist

TICK = 0.5                  # seconds between two beats of the loop
LATE = 2.0                  # no beat for this long after it was due = standing
REPEAT = 10.0               # what the loop is doing is written at most once in so many seconds
BUSY_EVERY = 60.0
HIGH = 0.7
PING_WAIT = 3.0             # /health/deep: how long a database may take to answer
_APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_WAITING = {"select", "_poll", "wait", "get", "_run_once", "_wait_for_tstate_lock", "accept"}


def _mine(filename: str) -> bool:
    return filename.startswith(_APP) and "site-packages" not in filename and filename != os.path.abspath(__file__)


def _short(f: traceback.FrameSummary) -> str:
    return f"{os.path.relpath(f.filename, _APP) if _mine(f.filename) else os.path.basename(f.filename)}:{f.lineno} {f.name}"


def what_runs(loop_thread: int) -> str:
    """What the loop's thread is doing; when it only waits its turn, what the other threads are doing."""
    frames = sys._current_frames()
    stack = traceback.extract_stack(frames[loop_thread]) if loop_thread in frames else []
    if stack and stack[-1].name not in _WAITING:
        return "It is doing:\n" + "\n".join(f"  {_short(f)}  |  {f.line}" for f in stack[-15:])
    names = {t.ident: t.name for t in threading.enumerate()}
    out: List[str] = []
    for ident, frame in frames.items():
        if ident in (loop_thread, threading.get_ident()):
            continue
        st = traceback.extract_stack(frame)
        mine = [f for f in st if _mine(f.filename)]
        if mine and st[-1].name not in _WAITING:
            out.append(f"  {names.get(ident, ident)}: {_short(mine[-1])}  →  {_short(st[-1])}")
    return ("The loop itself waits for its turn: other work holds Python (a big pandas or Excel step) or the PC is "
            "overloaded. Running now:\n" + ("\n".join(out[:12]) or "  nothing of ARS"))


class ServerWatch:
    def __init__(self) -> None:
        self.last_freeze: Optional[Dict[str, Any]] = None       # {at (IST), seconds, doing}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._doing = ""
        self._due = 0.0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._handle = None
        self._ident = 0

    # ── on the loop ─────────────────────────────────────────────────────────
    def start(self) -> None:
        """Call on the running loop (main.lifespan)."""
        if self._thread and self._thread.is_alive():
            return
        self._loop = asyncio.get_running_loop()
        self._ident = threading.get_ident()
        self._stop = threading.Event()
        self._due = time.monotonic() + TICK
        self._handle = self._loop.call_later(TICK, self._beat)
        self._thread = threading.Thread(target=self._watch, args=(self._stop,), name="ServerWatch", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._handle:
            self._handle.cancel()

    def _beat(self) -> None:
        now = time.monotonic()
        late = now - self._due
        if late >= LATE:
            self.last_freeze = {"at": now_ist(), "seconds": round(late, 1), "doing": self._doing}
            logger.warning(f"[loop-lag] the server answers again; it stood for {late:.1f} s"
                           + ("" if self._doing else " (nothing seen: the whole process was held)"))
        self._doing = ""
        self._due = now + TICK
        self._handle = self._loop.call_later(TICK, self._beat)

    # ── on its own thread ───────────────────────────────────────────────────
    def _watch(self, stop: threading.Event) -> None:
        written = -REPEAT
        busy_at = time.monotonic() + BUSY_EVERY
        while not stop.wait(TICK):
            try:
                now = time.monotonic()
                late = now - self._due
                if late >= LATE and now - written >= REPEAT:
                    written = now
                    doing = what_runs(self._ident)
                    logger.warning(f"[loop-lag] the server has not answered anyone for {late:.1f} s. {doing}")
                    if time.monotonic() > self._due + LATE:      # still the same stop
                        self._doing = doing
                if now >= busy_at:
                    busy_at = now + BUSY_EVERY
                    high = [f"{k} {v['in_use']} of {v['max']}" for k, v in self.use().items()
                            if v["max"] and v["in_use"] >= HIGH * v["max"]]
                    if high:
                        logger.warning(f"[busy] in use now: {', '.join(high)}")
            except Exception as e:                               # noqa: BLE001 — the watch never ends on an error
                logger.warning(f"[loop-lag] watch: {e}")

    # ── figures ─────────────────────────────────────────────────────────────
    def use(self) -> Dict[str, Dict[str, int]]:
        from app.database.session import data_engine, system_engine
        from app.middleware.request_gate import RequestGate
        out = {name: {"in_use": e.pool.checkedout(), "max": e.pool.size() + e.pool._max_overflow}
               for name, e in (("system_db_pool", system_engine), ("data_db_pool", data_engine))}
        return {**out, "requests": dict(RequestGate.state)}


server_watch = ServerWatch()


# ── /health/deep: the databases, asked from threads of its own ──────────────
_pings = ThreadPoolExecutor(2, thread_name_prefix="health-ping")
_asked: Dict[str, Any] = {}             # database → the ping still waiting for an answer


def _ping(check) -> float:
    t = time.monotonic()
    if not check():
        raise RuntimeError("no connection")
    return round((time.monotonic() - t) * 1000)


async def deep() -> Dict[str, Any]:
    """Both databases (each may take PING_WAIT), pools, requests and the last stop. A database that still has
    not answered the check before is not asked again, so checks never pile up."""
    from app.database.session import check_data_db_connection, check_db_connection
    asked = {}
    for name, check in (("system_db", check_db_connection), ("data_db", check_data_db_connection)):
        f = _asked.get(name)
        if f is None or f.done():
            f = _asked[name] = _pings.submit(_ping, check)
        asked[name] = asyncio.wrap_future(f)
        asked[name].add_done_callback(lambda x: x.cancelled() or x.exception())     # a late error is nobody's news
    await asyncio.wait(asked.values(), timeout=PING_WAIT)
    out: Dict[str, Any] = {}
    for name, f in asked.items():
        if not f.done():
            out[name] = {"ok": False, "note": f"no answer in {PING_WAIT:.0f} s"}
        elif f.exception():
            out[name] = {"ok": False, "note": "no connection (see the log)"}
        else:
            out[name] = {"ok": True, "ms": f.result()}
    last = server_watch.last_freeze
    return {"ok": all(v["ok"] for v in out.values()), **out, **server_watch.use(),
            "last_stop": last and {"at": last["at"].isoformat(sep=" ", timespec="seconds"), "seconds": last["seconds"]}}
