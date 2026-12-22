"""
BIN2BIN ALC — Step 3: run an allocation as a session. Spec: blueprint §6–§7.

Each run is a new row in ARS_BBA_SESSION — nothing is ever overwritten — with
the pack it read, every setting it was given, the warehouse rule (required, no
default), live progress, the balance checks and the totals. bba_engine is the
computation; this module is the job around it:

    gates      a frozen pack that is not stale, a warehouse rule, no other job
    run        engine.allocate on a background thread: pause / resume / stop /
               cancel at bin boundaries; progress on the session row
    check      BB_* on the in-memory result
    write      (not on a dry run) aligned rows, unaligned bins and the log in ONE
               transaction, then BB_STORED on the stored rows, before commit
    record     totals, by pass, by reason, by RDC pair, stores, categories, timings

Statuses: RUNNING ⇄ PAUSED → PARKED (a stored run) | DONE (a dry run) |
STOPPED (partial: export only, never approved) | CANCELLED (nothing written) | FAILED.
"""
from __future__ import annotations

import time
import traceback
from collections import defaultdict
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import data_engine
from app.services import bba_engine as E
from app.services import bba_jobs as J
from app.services import bba_pack_service as P
from app.services import bba_schema as S
from app.services import bba_settings

BATCH = 10_000


def run_settings(overrides: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Saved settings with the run's own choices on top (run keys only)."""
    bad = [k for k in (overrides or {}) if k not in bba_settings.RUN_KEYS]
    if bad:
        raise ValueError(f"Not a run setting: {', '.join(bad)}")
    return bba_settings.clean(overrides or {}, bba_settings.get_all_safe())


def gates(pack_id: Optional[int], rule: Optional[str]) -> Dict[str, Any]:
    """Can a run start? {ok, block[], warn[], pack}. Read only."""
    from app.services.bba_scope_service import chk
    block, warn = [], []
    pack = None
    try:
        pack = P.get(int(pack_id)) if pack_id else P.current_pack()
    except ValueError as e:
        block.append(chk("RG_NO_PACK", "block", str(e), 1, [], "Freeze a pack on Prepare › Validate & freeze."))
    if not pack and not block:
        block.append(chk("RG_NO_PACK", "block", "No frozen pack yet", 0, [], "Prepare the inputs and freeze a pack."))
    elif pack and pack.get("STATUS") != "DONE":
        block.append(chk("RG_NO_PACK", "block", f"Pack {pack['BUILD_ID']} failed its checks", 1, [], "Fix the inputs and freeze again."))
    elif pack and pack.get("stale"):
        block.append(chk("RG_PACK_STALE", "block", f"Pack {pack['BUILD_ID']} is out of date: " + "; ".join(pack["stale_reasons"]),
                         1, [], "Freeze a new pack (Prepare all does every step)."))
    try:
        bba_settings.rule(rule)
    except ValueError as e:
        block.append(chk("RG_NO_WAREHOUSE_RULE", "block", str(e), 0, [], None))
    live = J.running()
    if live:
        block.append(chk("RG_JOB_RUNNING", "block", f"{J.KIND_WORDS.get(live['kind'], 'A job')} {live['id']} is running", 1, [],
                         "Wait for it to finish."))
    return {"ok": not block, "block": block, "warn": warn, "pack": pack}


def simulate(pack_id: int, overrides: Optional[Dict[str, Any]], rule: str,
             levels: Optional[List[float]] = None) -> Dict[str, Any]:
    """Threshold sweep in memory — nothing is written."""
    rule = bba_settings.rule(rule)
    st = run_settings(overrides)
    pack = P.get(int(pack_id))
    t0 = time.perf_counter()
    with data_engine.connect() as conn:
        packin = P.load_pack(conn, pack["SCOPE_ID"], pack["INV_ID"], pack["REQ_ID"])
    load_s = round(time.perf_counter() - t0, 1)
    prep = E.Prepared(packin)
    lv = [float(x) for x in (levels or (95, 90, 85, 80, 75, 70, 65, 60, 55, 50))]
    rows = E.simulate(prep, st, rule, lv)
    return {"pack_id": pack["BUILD_ID"], "rule": rule, "levels": rows, "load_seconds": load_s,
            "seconds": round(time.perf_counter() - t0, 1)}


def start(pack_id: Optional[int], overrides: Optional[Dict[str, Any]], rule: Optional[str], dry_run: bool,
          note: Optional[str], user: Optional[str]) -> int:
    S.ensure_tables()
    st = run_settings(overrides)
    rule = bba_settings.rule(rule)
    control = E.Control()
    with J.job_slot():
        g = gates(pack_id, rule)
        if not g["ok"]:
            raise ValueError("; ".join(b["title"] for b in g["block"]))
        pack = g["pack"]
        with data_engine.begin() as conn:
            sid = conn.execute(text(f"""
                INSERT INTO {S.q(S.SESSION)} (PACK_ID, STATUS, IS_DRY_RUN, WAREHOUSE_RULE, SETTINGS_JSON, PROGRESS, PROGRESS_PCT,
                                              NOTE, CREATED_BY)
                OUTPUT INSERTED.SESSION_ID
                VALUES (:p, 'RUNNING', :d, :r, :s, :pg, 0, :n, :by)"""),
                {"p": pack["BUILD_ID"], "d": int(bool(dry_run)), "r": rule, "s": J.dumps(st),
                 "pg": J.dumps({"text": "Loading the pack"}), "n": (note or "")[:400] or None, "by": user}).scalar()
        J.start_job("RUN", sid, _run, (sid, pack, st, rule, bool(dry_run), control), control)
    return sid


def control(session_id: int, action: str) -> Dict[str, Any]:
    """pause | resume | stop | cancel a run of THIS process."""
    c = J.control_of("RUN", session_id)
    if c is None:
        raise ValueError(f"Session {session_id} is not running here")
    if action == "pause":
        c.pause.set()
        J.update_session(session_id, STATUS="PAUSED")
    elif action == "resume":
        c.pause.clear()
        J.update_session(session_id, STATUS="RUNNING")
    elif action == "stop":
        c.stop.set()
        c.pause.clear()
    elif action == "cancel":
        c.cancel.set()
        c.pause.clear()
    else:
        raise ValueError("action must be pause, resume, stop or cancel")
    return {"session_id": session_id, "action": action}


def _summaries(prep: E.Prepared, res: E.Result, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Stores, categories, RDC pairs — kept on the session so dry runs have them too."""
    served = E.serve_positions(res)
    st = {i: {"ST_CD": s.st_cd, "ST_NM": s.st_nm, "RDC": s.rdc, "STORE_SEQ": served.get(i, s.seq),
              "REQ_MJ": int(prep.req_mj0[i].sum()), "BINS": 0, "UNITS": 0, "REQ_CONSUMED": 0, "EXCESS": 0, "CROSS_BINS": 0}
          for i, s in enumerate(prep.stores)}
    pairs: Dict[str, Dict[str, int]] = defaultdict(lambda: {"BINS": 0, "UNITS": 0})
    for a in res.aligned:
        b, s = prep.bins[a.bin_i], st[a.store_i]
        s["BINS"] += 1
        s["UNITS"] += b.tot
        s["REQ_CONSUMED"] += int(a.key_cons.sum())
        s["EXCESS"] += b.tot - int(a.key_cons.sum())
        cross = prep.stores[a.store_i].rdc != b.rdc
        s["CROSS_BINS"] += int(cross)
        k = f"{b.rdc} → {prep.stores[a.store_i].rdc}"
        pairs[k]["BINS"] += 1
        pairs[k]["UNITS"] += b.tot
    for s in st.values():
        s["FILL_PCT"] = round(s["REQ_CONSUMED"] * 100.0 / s["REQ_MJ"], 2) if s["REQ_MJ"] else None
        s["EXCESS_PCT"] = round(s["EXCESS"] * 100.0 / s["UNITS"], 2) if s["UNITS"] else None
    cats: Dict[str, Dict[str, Any]] = {}
    for bi, b in enumerate(prep.bins):
        for r in b.rows:
            c = cats.setdefault(r.maj_cat, {"MAJ_CAT": r.maj_cat, "BIN_UNITS": 0, "ALIGNED": 0, "REQ_CONSUMED": 0, "EXCESS": 0})
            c["BIN_UNITS"] += int(r.qty)
    for r in rows:
        c = cats[r["MAJ_CAT"]]
        c["ALIGNED"] += r["QTY"]
        c["REQ_CONSUMED"] += r["REQ_CONSUMED"]
        c["EXCESS"] += r["EXCESS"]
    req_by_cat: Dict[str, int] = defaultdict(int)
    for (stc, mc), v in prep.pack.req_mj.items():
        if stc in prep.st_index:
            req_by_cat[mc] += int(v or 0)
    for c in cats.values():
        c["REQ_MJ"] = req_by_cat.get(c["MAJ_CAT"], 0)
        c["UNALIGNED"] = c["BIN_UNITS"] - c["ALIGNED"]
    return {"stores": sorted(st.values(), key=lambda x: (-x["UNITS"], x["STORE_SEQ"])),
            "categories": sorted(cats.values(), key=lambda x: -x["BIN_UNITS"]),
            "rdc_pairs": [{"PAIR": k, **v} for k, v in sorted(pairs.items())]}


def _run(sid: int, pack: Dict[str, Any], st: Dict[str, Any], rule: str, dry_run: bool, control: E.Control) -> None:
    t0 = time.perf_counter()
    timings: Dict[str, float] = {}
    last = [0.0]

    def progress(pg: Dict[str, Any]) -> None:
        now = time.perf_counter()
        if now - last[0] < 0.7 and pg["done"] < pg["total"]:
            return
        last[0] = now
        frac = ((pg["pass_no"] - 1) + (pg["done"] / pg["total"] if pg["total"] else 1)) / max(pg["passes"], 1)
        J.update_session(sid, PROGRESS=J.dumps({**pg, "text": f"{'Phase SIZE' if pg['phase'] == 'SIZE' else 'Phase MAJ_CAT'} · "
                                                          f"threshold {pg['threshold']:g}% · pass {pg['pass_no']} of {pg['passes']}"}),
                         PROGRESS_PCT=int(5 + frac * 80))

    try:
        with data_engine.connect() as conn:
            packin = P.load_pack(conn, pack["SCOPE_ID"], pack["INV_ID"], pack["REQ_ID"])
        timings["load_pack"] = round(time.perf_counter() - t0, 2)
        t1 = time.perf_counter()
        prep = E.Prepared(packin)
        res = E.allocate(prep, st, rule, control=control, progress=progress)
        timings["engine"] = round(time.perf_counter() - t1, 2)
        t2 = time.perf_counter()
        rows = E.aligned_rows(prep, res, st["STRATEGY"])
        unal = E.unaligned_rows(prep, res)
        logs = E.log_rows(prep, res)
        checks = E.checks(prep, res, rows, st, rule)
        summary = {"passes": res.passes, "by_reason": res.totals.get("by_reason", {}), **_summaries(prep, res, rows),
                   "log_capped": res.log_capped, "thresholds": E.thresholds(st), "phases": E.phases(st)}
        timings["checks"] = round(time.perf_counter() - t2, 2)
        if not dry_run:
            J.update_session(sid, PROGRESS=J.dumps({"text": "Writing the session"}), PROGRESS_PCT=88)
            t3 = time.perf_counter()
            stored = _write(sid, pack, rows, unal, logs)
            checks.append(stored)
            timings["write"] = round(time.perf_counter() - t3, 2)
        t = res.totals
        status = "STOPPED" if res.stopped else ("DONE" if dry_run else "PARKED")
        J.update_session(sid, STATUS=status, IS_PARTIAL=int(res.stopped), PROGRESS=J.dumps({"text": "Finished"}), PROGRESS_PCT=100,
                         BINS_TOTAL=t["bins_total"], BINS_ALIGNED=t["bins_aligned"], QTY_TOTAL=t["qty_total"],
                         QTY_ALIGNED=t["qty_aligned"], QTY_EXCESS=t["qty_excess"], EXCESS_PCT=t["excess_pct"],
                         REQ_TOTAL=t["req_total"], REQ_CONSUMED=t["req_consumed"], STORES_TOTAL=t["stores_total"],
                         STORES_SERVED=t["stores_served"], CROSS_RDC_BINS=t["cross_rdc_bins"],
                         CHECKS_JSON=J.dumps(checks), CHECKS_PASSED=int(all(c["ok"] for c in checks)),
                         SUMMARY_JSON=J.dumps({**summary, "totals": t}),
                         TIMINGS_JSON=J.dumps({**timings, "total": round(time.perf_counter() - t0, 2)}), FINISHED_AT=J.NOW)
    except E.Cancelled:
        J.update_session(sid, STATUS="CANCELLED", PROGRESS=J.dumps({"text": "Cancelled — nothing written"}), FINISHED_AT=J.NOW)
    except Exception as e:  # noqa: BLE001
        logger.error(f"[bba] session {sid} failed: {e}\n{traceback.format_exc()}")
        J.update_session(sid, STATUS="FAILED", ERROR=str(e)[:4000], PROGRESS=J.dumps({"text": "Failed — nothing written"}),
                         FINISHED_AT=J.NOW)


ALIGNED_COLS = ("SESSION_ID", "BIN", "ART", "ALIGN_SEQ", "BIN_RDC", "MAJ_CAT", "SZ", "ALLOC_KEY", "ST_CD", "ST_NM", "ST_RDC",
                "STORE_SEQ", "CROSS_RDC", "QTY", "BIN_QTY_AFTER_ALIGNMENT", "REQ_ORIGINAL", "REV_REQ", "MIN_BIN_QTY_OR_REV_QTY",
                "REQ_CONSUMED", "EXCESS", "REQ_AFTER", "TOTAL_QTY_BIN_WISE", "TOTAL_MIN_BIN_REV_QTY_BIN_WISE", "CONT_PERCENT",
                "THRESHOLD_USED", "PHASE", "PASS_NO", "STRATEGY_USED")
UNALIGNED_COLS = ("SESSION_ID", "BIN", "BIN_RDC", "QTY", "ROWS_N", "KEYS_N", "REASON", "BEST_ST_CD", "BEST_CONT_PCT",
                  "CEILING_ST_CD", "CEILING_CONT_PCT", "LAST_THRESHOLD")
LOG_COLS = ("SESSION_ID", "LOG_SEQ", "PHASE", "PASS_NO", "THRESHOLD", "BIN", "ST_CD", "RANK_NO", "POTENTIAL_QTY",
            "TOTAL_BIN_QTY", "CONT_PCT", "IS_ELIGIBLE", "IS_CHOSEN")


def _insert(cur, table: str, cols: tuple, rows: List[Dict[str, Any]], sid: int) -> None:
    if not rows:
        return
    sql = f"INSERT INTO {S.q(table)} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
    for i in range(0, len(rows), BATCH):
        cur.executemany(sql, [tuple(sid if c == "SESSION_ID" else r.get(c) for c in cols) for r in rows[i:i + BATCH]])


def _write(sid: int, pack: Dict[str, Any], rows, unal, logs) -> Dict[str, Any]:
    """Every row in ONE transaction; BB_STORED proves the stored rows equal the
    in-memory result before the commit."""
    raw = data_engine.raw_connection()
    try:
        cur = raw.cursor()
        cur.fast_executemany = True
        _insert(cur, S.ALIGNED, ALIGNED_COLS, rows, sid)
        _insert(cur, S.UNALIGNED, UNALIGNED_COLS, unal, sid)
        _insert(cur, S.ELIG_LOG, LOG_COLS, logs, sid)
        # article attributes from the inventory the pack froze
        cur.execute(f"""UPDATE a SET GEN_ART_NUMBER = s.GEN_ART_NUMBER, CLR = s.CLR, SEG = s.SEG, DIV = s.DIV,
                               SUB_DIV = s.SUB_DIV, SSN = s.SSN
                          FROM {S.q(S.ALIGNED)} a JOIN {S.q(S.BIN_STOCK)} s ON s.BUILD_ID = ? AND s.BIN = a.BIN AND s.ART = a.ART
                         WHERE a.SESSION_ID = ?""", pack["INV_ID"], sid)
        cur.execute(f"""SELECT (SELECT COUNT(*) FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = ?),
                               (SELECT ISNULL(SUM(CAST(QTY AS BIGINT)), 0) FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = ?),
                               (SELECT ISNULL(SUM(CAST(EXCESS AS BIGINT)), 0) FROM {S.q(S.ALIGNED)} WHERE SESSION_ID = ?),
                               (SELECT COUNT(*) FROM {S.q(S.UNALIGNED)} WHERE SESSION_ID = ?),
                               (SELECT COUNT(*) FROM {S.q(S.ELIG_LOG)} WHERE SESSION_ID = ?)""", sid, sid, sid, sid, sid)
        got = tuple(int(x) for x in cur.fetchone())
        want = (len(rows), sum(r["QTY"] for r in rows), sum(r["EXCESS"] for r in rows), len(unal), len(logs))
        ok = got == want
        if not ok:
            raw.rollback()
            raise RuntimeError(f"Stored rows do not match the run (stored {got}, computed {want}) — nothing written")
        raw.commit()
        return {"key": "BB_STORED", "name": "Stored rows = the run: aligned rows, units, excess, unaligned bins, log",
                "ok": True, "examples": []}
    except BaseException:
        try:
            raw.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        raw.close()


def get_run(sid: int) -> Dict[str, Any]:
    """The session row for polling (progress parsed)."""
    J.heal_interrupted()
    with data_engine.connect() as conn:
        r = J.one(conn, f"""SELECT SESSION_ID, PACK_ID, STATUS, IS_DRY_RUN, IS_PARTIAL, WAREHOUSE_RULE, PROGRESS, PROGRESS_PCT,
                                   BINS_TOTAL, BINS_ALIGNED, QTY_ALIGNED, QTY_EXCESS, EXCESS_PCT, STORES_SERVED, CHECKS_PASSED,
                                   ERROR, CREATED_AT, FINISHED_AT FROM {S.q(S.SESSION)} WHERE SESSION_ID = :s""", {"s": sid})
    if not r:
        raise ValueError(f"Session {sid} not found")
    r["PROGRESS"] = J.loads(r.get("PROGRESS"), {"text": r.get("PROGRESS")})
    r["live_here"] = J.is_live("RUN", sid)
    return r
