"""
Which part of ARS this process is (2026-12-15).

  all    one process does everything — the only way until JOBS_PROCESS is switched on
  pages  the API process: pages and quick work. Get Data loads, reports, SAP pulls and approval mails
         are handed to the jobs process through ARS_JOB_QUEUE (services/job_queue.py)
  jobs   the second process (backend/jobs_main.py): no port, does the handed-over work and runs its timers

Switch: JOBS_PROCESS in this server's backend/.env (default off), set in Settings › Server. It is per server, like
SCHEDULERS_ENABLED, and is read once when the API process starts: turning it on or off takes effect with the next
restart, so the two processes can never disagree half-way through a run.
"""
import os
from datetime import datetime
from typing import Optional

from app.core import server_env

SWITCH_KEY = "JOBS_PROCESS"

_role = "all"
_since: Optional[datetime] = None


def wanted() -> bool:
    """What this server's .env says now."""
    return server_env.read_bool(SWITCH_KEY, False)


def set_role(role: str) -> str:
    global _role, _since
    if role not in ("all", "pages", "jobs"):
        raise ValueError(f"unknown role {role!r}")
    from app.core.ist_time import now_ist
    _role, _since = role, now_ist()
    return _role


def decide() -> str:
    """The API process at its start: pages when the switch is on, else all."""
    return set_role("pages" if wanted() else "all")


def role() -> str:
    return _role


def since() -> Optional[datetime]:
    """When this process took its role (IST)."""
    return _since


def hands_over() -> bool:
    """True = Get Data loads, reports, SAP pulls and approval mails go through the queue."""
    return _role in ("pages", "jobs")


def server_key() -> str:
    """This installation: PC name + folder. Every queue row carries it and is only picked up by the same one, so a
    developer PC on the same database can never take PROD's work."""
    folder = os.path.dirname(server_env.BACKEND_ROOT)
    return f"{server_env.host_name()}|{os.path.normcase(os.path.abspath(folder))}"[:200]
