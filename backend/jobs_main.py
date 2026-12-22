"""
ARS jobs process (2026-12-15): Get Data loads, reports, SAP pulls and approval mails, away from the pages.

    venv\\Scripts\\python.exe jobs_main.py            run (START_SERVERS.cmd starts it in a window of its own)
    venv\\Scripts\\python.exe jobs_main.py --switch   exit code 10 = switched on for this server, 0 = off
    venv\\Scripts\\python.exe jobs_main.py --needed   exit code 10 = switched on, and none of this folder is running

It has no port. START_SERVERS.cmd starts it again 10 seconds after it ended, unless the exit code is 0:
    0  switched off, or ended with Ctrl+C     3  another one of this folder is running     1  anything else
Switch: Settings › Server (JOBS_PROCESS in backend/.env). What it does: app/services/job_worker.py.
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EXIT_ON, EXIT_SECOND = 10, 3


def only_one():
    """A lock file of this folder, held open while this process lives (the system lets go when it dies).
    None = another jobs process has it."""
    os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
    f = open(os.path.join(HERE, "logs", "jobs.lock"), "a+")
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def running() -> bool:
    """A jobs process of this folder is running now."""
    f = only_one()
    if f is None:
        return True
    f.close()
    return False


def _log():
    """Its own file: two processes cannot share app.log on Windows (it could not be rotated)."""
    from loguru import logger
    from app.core.config import get_settings
    level = get_settings().LOG_LEVEL
    logger.remove()
    logger.add(sys.stderr, level=level, format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {message}")
    logger.add(os.path.join(HERE, "logs", "jobs.log"), rotation="10 MB", retention="30 days", level=level,
               format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {name}:{function}:{line} | {message}")
    return logger


def main() -> int:
    from app.core import process_role
    if not process_role.wanted():
        print("The second process is switched off on this server (Settings > Server). Nothing to do.")
        return 0
    lock = only_one()
    for _ in range(6):                          # running() of another program holds the file for a moment
        if lock is not None:
            break
        time.sleep(0.5)
        lock = only_one()
    if lock is None:
        print("The jobs process of this folder is already running.")
        return EXIT_SECOND
    logger = _log()
    process_role.set_role("jobs")
    from app.services import job_queue
    from app.services.background_duties import env_enabled, env_watcher, start_duties, stop_duties
    from app.services.job_worker import JobWorker, recover
    import app.services.cont_plan_sf  # noqa: F401 — its "after each load" hook must be known where the loads run
    logger.info(f"ARS jobs process {os.getpid()} for {process_role.server_key()}")
    job_queue.ensure_tables()
    recover()                                   # before the timers: they close what looks left over
    start_duties(env_enabled(), part="jobs")
    env_watcher.start()
    worker = JobWorker()
    try:
        worker.run()
    except KeyboardInterrupt:
        logger.info("[jobs] Ctrl+C: ending")
        worker.stop()
        env_watcher.stop()
        stop_duties()
        job_queue.gone(os.getpid())
    finally:
        lock.close()
    return 0


if __name__ == "__main__":
    os.chdir(HERE)                              # .env and logs are found from here, as for the API process
    sys.path.insert(0, HERE)
    if "--switch" in sys.argv or "--needed" in sys.argv:
        from app.core import process_role as _pr
        sys.exit(EXIT_ON if _pr.wanted() and not ("--needed" in sys.argv and running()) else 0)
    try:
        rc = main()
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)                                # running jobs' threads must not hold an ended process open
