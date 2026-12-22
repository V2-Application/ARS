"""Install or update ARS_DBA (Auto Indexing, Phase A) on a SQL Server.

Runs the numbered .sql files of this folder in order, against the server named in backend/.env (DB_SERVER).

    python scripts/dba/auto_index/install.py                        shows what would run; changes nothing
    python scripts/dba/auto_index/install.py --apply HOPC871        runs every file
    python scripts/dba/auto_index/install.py --apply HOPC871 --only 050A
    python scripts/dba/auto_index/install.py --apply HOPC871 --only 030,035

--apply needs the name of the server, and it must be the name the server itself gives (@@SERVERNAME), so a wrong .env
never installs anything on a wrong server. Every file can be run again. The password is never printed.

Order: 090 (settings) runs before 040 (jobs), so the first job run finds its settings. 050 runs last.
050 has two parts that can run alone: 050A = automatic plan correction, 050B = Query Store options.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.normpath(os.path.join(HERE, "..", "..", "..", "backend"))

STEPS = [
    ("001", "001_create_db.sql", "the ARS_DBA database"),
    ("010", "010_tables.sql", "its tables"),
    ("020", "020_ola_maintenance_solution.sql", "Ola Hallengren's IndexOptimize and DatabaseIntegrityCheck"),
    ("030", "030_procs.sql", "the Recorder, the quiet check, the settings procedure"),
    ("035", "035_maintenance_procs.sql", "the night maintenance procedures"),
    ("090", "090_seed_settings_exclude.sql", "start values: settings and exclude list"),
    ("040", "040_agent_jobs.sql", "three SQL Agent jobs"),
    ("050A", "050_query_store.sql", "automatic plan correction for Rep_Data and Claude"),
    ("050B", "050_query_store.sql", "Query Store options (4,096 MB)"),
]
_GO = re.compile(r"^[ \t]*GO[ \t]*(?:--.*)?$", re.I | re.M)


def batches(sql: str) -> list[str]:
    """The batches of a script: split at lines that hold only GO. Empty and comment-only batches are left out."""
    out = []
    for part in _GO.split(sql):
        bare = re.sub(r"/\*.*?\*/", "", part, flags=re.S)
        bare = re.sub(r"--.*", "", bare)
        if bare.strip():
            out.append(part.strip("\r\n"))
    return out


def script(step: str, name: str) -> str:
    """The text of a step: the whole file, or for 050A / 050B the part between its markers."""
    with open(os.path.join(HERE, name), encoding="utf-8-sig") as f:
        sql = f.read()
    if step[-1] in "AB":
        m = re.search(rf"-- >>> PART {step[-1]}\r?\n(.*?)-- <<< PART {step[-1]}", sql, flags=re.S)
        if not m:
            raise SystemExit(f"{name}: part {step[-1]} not found")
        sql = m.group(1)
    return sql


def pick(only: str | None) -> list[tuple[str, str, str]]:
    if not only:
        return STEPS
    want = [w.strip().upper() for w in only.split(",") if w.strip()]
    if "050" in want:
        want += ["050A", "050B"]
    chosen = [s for s in STEPS if s[0] in want]
    unknown = [w for w in want if w != "050" and w not in {s[0] for s in STEPS}]
    if unknown or not chosen:
        raise SystemExit(f"Unknown step: {', '.join(unknown) or only}. Steps: {', '.join(s[0] for s in STEPS)}")
    return chosen


def connect():
    """Autocommit connection to master, with the login of backend/.env (ALTER DATABASE cannot run in a transaction)."""
    sys.path.insert(0, BACKEND)
    os.chdir(BACKEND)                     # the app reads .env from the working folder
    import pyodbc
    from app.core.config import get_settings
    s = get_settings()
    pwd = s.DB_PASSWORD.replace("}", "}}")
    return s.DB_SERVER, pyodbc.connect(
        f"DRIVER={{{s.DB_DRIVER}}};SERVER={s.DB_SERVER};DATABASE=master;UID={s.DB_USERNAME};PWD={{{pwd}}};"
        f"TrustServerCertificate=yes;Encrypt={s.DB_ENCRYPT};APP=ars-dba-install", autocommit=True, timeout=15)


def run_batch(cur, sql: str) -> list[str]:
    """Run one batch to its end and return its PRINT lines. Raises on the first error, also one after a PRINT."""
    said = []

    def note():
        said.extend(re.sub(r"^(\[[^\]]*\])+", "", m[1]) for m in (cur.messages or []))
    cur.execute(sql)
    note()
    while cur.nextset():
        note()
    return said


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Install or update ARS_DBA (Auto Indexing, Phase A)")
    ap.add_argument("--apply", metavar="SERVER", help="run the scripts; SERVER must be the server's own name")
    ap.add_argument("--only", help="comma list of steps, e.g. 030,035 or 050A")
    a = ap.parse_args(argv)
    chosen = pick(a.only)

    missing = [n for _, n, _ in chosen if not os.path.exists(os.path.join(HERE, n))]
    if missing:
        print(f"[STOP] File not there yet: {', '.join(sorted(set(missing)))}")
        return 2
    if not a.apply:
        for step, name, what in chosen:
            print(f"  {step:<5} {name:<36} {what} ({len(batches(script(step, name)))} batches)")
        print("Nothing was run. To run it: --apply <SERVER>")
        return 0

    server, conn = connect()
    cur = conn.cursor()
    real, version, edition = cur.execute(
        "SELECT @@SERVERNAME, CAST(SERVERPROPERTY('ProductVersion') AS varchar(40)), CAST(SERVERPROPERTY('Edition') AS varchar(80))").fetchone()
    if real.upper() != a.apply.upper():
        print(f"[STOP] backend/.env points to {real}, not to {a.apply}. Nothing was run.")
        return 2
    print(f"Server {real}, SQL Server {version}, {edition}")
    for step, name, what in chosen:
        print(f"[..] {step} {name}: {what}")
        for n, sql in enumerate(batches(script(step, name)), 1):
            try:
                for line in run_batch(cur, sql):
                    if not line.startswith("Changed database context"):
                        print(f"     {line}")
            except Exception as e:
                print(f"[FAILED] {name}, batch {n}: {str(e)[:600]}")
                print("Stopped here. Every file can be run again after the cause is fixed.")
                return 1
        print(f"[OK] {step}")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
