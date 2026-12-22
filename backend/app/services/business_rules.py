"""
Business Rules registry — module-wise behavior switches with Active/Inactive.

One row per rule in ARS_BUSINESS_RULES. Code reads rules through
`rule_value()` / `rule_flag()`; **Inactive (or missing row) always falls
back to the caller-supplied default**, i.e. the hardcoded behavior — so
switching every rule off returns the system to plain code behavior and a
missing/broken table can never take a run down.

Seed metadata (name, description, consequence, bounds, wiring) self-heals
on rows still owned by 'seed'; the user's state (IS_ACTIVE, RULE_VALUE)
is NEVER overwritten by the seed.

Every change is appended to ARS_BUSINESS_RULES_LOG (who / when / old→new).
"""
import time
import threading
from typing import Any, Dict, List, Optional

from loguru import logger
from sqlalchemy import text

from app.database.session import get_data_engine

TABLE = "ARS_BUSINESS_RULES"
LOG_TABLE = "ARS_BUSINESS_RULES_LOG"

# ── Seed — (module, key, name, description, consequence_when_off,
#            value_type, default_value, value_min, value_max, choices,
#            is_wired, default_active, algorithm)
# value_type: 'flag' (on/off only), 'number', 'choice'
# is_wired=0 → registered but no code reads it yet; UI shows "wiring
# pending" and disables the toggle so the page never lies.
# algorithm: plain-English step-by-step + a small worked example — rendered
# in the page's Algorithm tab.
SEED: List[tuple] = [
    ("Listing & Alloc", "LST_IROD_AMIX_FLOOR", "I_ROD floor for assorted colours",
     "Options with colour 'A' or 'A_MIX' represent multiple real colours on one rod, so they are stocked at deeper density. This rule lifts their I_ROD to at least the floor value. MAX semantics: a maintained higher value from the calc masters is always kept, never overridden down.",
     "A/A_MIX options keep their maintained I_ROD (default 1) — display depth halves from the next run.",
     "number", "2", 1, 4, None, 1, 1),
    ("Listing & Alloc", "LST_OPT_STATUS_STAMP", "OPT_STATUS stamping (Part 8.5)",
     "After allocation, stamp every option with its post-alloc status (NL / RL / WRL / TBL / L / MIX) plus TBL_LISTED_DATE on first allocation.",
     "OPT_STATUS stays NULL after runs; reports lose the post-alloc verdict. The Part 8.55 hold release also stops (it keys on OPT_STATUS = MIX).",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "LST_STATUS_BEFORE_PARK", "Stamp statuses before parking (history keeps OPT_STATUS)",
     "The run stamps OPT_STATUS, TBL_LISTED_DATE and the hold release (Parts 8.5 / 8.55) BEFORE it keeps the run's rows for review (Part 8.4), so ARS_LISTING_WORKING_PARKED and, after Approve, ARS_LISTING_WORKING_HISTORY carry every option's post-alloc status. Same allocation, same holds, same statuses — only the order changes.",
     "Old order: the rows are kept for review first and stamped after, so OPT_STATUS, TBL_LISTED_DATE and HOLD_RELEASED_QTY stay NULL in ARS_LISTING_WORKING_PARKED / _HISTORY (the grid report's status columns and usp_park_temp ART_TYPE_FINAL come out empty). Every approved run up to 2 Dec 2026 is like that.",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "LST_ONE_GROWTH", "One growth number (display and pieces per option)",
     "The store × MAJ_CAT display growth DISP_GR_DGR (GR) grows the pieces each option slot holds as well as the display: listing sets ACS_D = ACS_D × GR once (Part 3.5, and the MIX lines in Part 3.7) and keeps the original in ACS_D_BASE (GR used in ACS_GR); Grid Builder counts slots without GR, OPT_CNT = ROUND(DISP_Q × CONT ÷ ACS_D); its MBQ keeps DISP_Q × GR. The display check (Stock % × ACS_D), OPT_TYPE, OPT_MBQ, allocation's display rounds and OPT_STATUS follow the grown ACS_D; the per-option sale rate counts options with ACS_D_BASE and takes the display growth out of the grid MBQ, so growth is not counted twice. An article's MANUAL_DENSITY stays as typed. Nothing changes where GR = 1 (every row on 4 Dec 2026). Grid Builder reads the rule when it builds, listing when the run starts: rebuild the grids after a change.",
     "Today's behaviour: GR grows only the display pieces, so a GR of 1.2 plans 20% more option slots of the same size (OPT_CNT = DISP_Q × GR × CONT ÷ ACS_D) and ACS_D stays the master value. ACS_D_BASE = ACS_D and ACS_GR = 1 on every row.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_MIX_AGGREGATE", "MIX aggregation mode",
     "Collapse MIX-tagged rows to one line per store × MAJ_CAT during listing (Part 3.7), or keep every MIX row as its own line.",
     "Handled by the Run Setup mix_mode for now — this registry entry is not wired to code yet.",
     "choice", "st_maj", None, None, "st_maj,each", 0, 1),
    ("Listing & Alloc", "LST_RL_REQUIRES_MSA", "RL needs fresh MSA (not hold-only)",
     "An adequately-stocked option needs fresh MSA supply to classify RL; an open prior-run hold alone is not enough (2026-07-30 rule).",
     "CAUTION: off restores the pre-2026-07-30 classification where a hold alone could make RL. Not wired yet.",
     "flag", None, None, None, None, 0, 1),
    ("Listing & Alloc", "ALC_HOLD_RELEASE_855", "Post-run hold release (Part 8.55)",
     "An option that ends the run NOT covered (OPT_STATUS = MIX) releases its warehouse hold back to the free pool — on the working, alloc and parked copies — instead of committing it at Approve.",
     "Not-covered options keep their holds; the pieces are reserved at Approve for displays that are not viable (pre-2026-07-30 behavior).",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "ALC_TBL_HOLD_RETRY", "In-run hold retry (Option B)",
     "After the TBL waterfall, holds of not-covered options are released into the live pool and ONE extra TBL pass lets still-hungry options consume the freed pieces in the same run. All caps and gates re-apply.",
     "Freed pieces wait for the next run instead of shipping the same run (Part 8.55 still releases them post-run).",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "ALC_PLAIN_NOTES", "Plain-language result and notes",
     "After every run and Retry failed, every size line and every article at every store gets ALLOC_RESULT (Sent in full / Sent in part / Not sent / Not needed / Not in this run), ALLOC_WHY (one reason label), ALLOC_NOTE (one sentence with the numbers) and ALLOC_STEPS (the remark read out step by step), and ALLOC_REASON / the article ALLOC_STATUS are put right (the most important reason instead of 'warehouse ran out' on every unsent article). Words only: no quantity changes.",
     "The four columns stay empty for new runs, ALLOC_REASON keeps Stage D's codes (BLOCKED_NO_POOL_MSA on most unsent articles) and the article ALLOC_STATUS says ALLOCATED as soon as every size got something. The run is a few minutes shorter.",
     "flag", None, None, None, None, 1, 1),
    # ── Central RDC Pool (spec v1.5) ────────────────────────────────────────
    # These are DEFAULTS for the cockpit's RDC Sourcing panel, not switches.
    # Whether the warehouses are clubbed is decided by RDC Scope on the run
    # itself (`All RDCs` vs `Own`/`Cross`) — deliberately NOT by a business
    # rule, so there is exactly one control for the concept.
    ("Listing & Alloc", "ALC_RDC_SPLIT_POLICY", "RDC sourcing policy",
     "How a shipment line is sourced when the store's own warehouse cannot cover it (D1). SPLIT_ALWAYS takes what each warehouse has, in preference order, until the line is filled. SINGLE_PREFERRED first looks for one warehouse that can cover the WHOLE line and only splits as a last resort. SINGLE_STRICT never splits and reduces the line instead. Holds are always single-source regardless of this setting (BR-RDC-12).",
     "SINGLE_PREFERRED is used. SINGLE_STRICT is the only value that can lose served demand — it reduces a line no single warehouse can cover.",
     "choice", "SINGLE_PREFERRED", None, None,
     "SPLIT_ALWAYS,SINGLE_PREFERRED,SINGLE_STRICT", 0, 1),
    ("Listing & Alloc", "ALC_RDC_PRIORITY", "RDC fallback order",
     "Which warehouse to try after the store's own one, as an ordered list separated by '>'. Used for stores whose RDC tag is blank or unknown, and as the tie-break everywhere else. NOTE the separator is '>' and not a comma: the rules registry splits the allowed-values list on commas, so a comma inside the value cannot be validated. '>' also reads as an order. Live warehouses 2026-09-21: DW01, DH24.",
     "No preference order is applied and sourcing falls back to largest-available-first (PREF_TIER 3). With only two warehouses the order after 'own' is forced, so this matters little today and becomes decisive from the third warehouse onward.",
     "choice", "DW01>DH24", None, None, "DW01>DH24,DH24>DW01", 0, 1),
    ("Listing & Alloc", "ALC_RDC_MAX_SPLIT", "Max source warehouses per line",
     "Upper bound on how many warehouses may be combined to fill ONE store-size shipment (BR-RDC-09). 1 is equivalent to SINGLE_STRICT. With only two warehouses live a cap of 2 can never bind, so today this is pure insurance for the day a third is added.",
     "Engine default 2 is used. Raising it above the number of live warehouses has no effect; lowering it to 1 turns every policy into strict single-source.",
     "number", "2", 1, 6, None, 0, 1),
    ("Listing & Alloc", "ALC_RDC_HOLD_SPLIT", "Allow a hold to span warehouses",
     "Reserved. BR-RDC-12 forbids splitting a hold: ARS_NL_TBL_HOLD_TRACKING is keyed on (WERKS, VAR_ART, SZ, ALLOC_TYPE), so two source warehouses for one hold would collide on the primary key. A hold no single warehouse can cover is sourced from the largest one available and reduced, stamped RDC_HOLD_SHORT. Cross-warehouse holds remain fully allowed — only splitting one is not. Turning this on would require widening that primary key across 2.75 M hold rows and 6.56 M snapshot rows.",
     "Holds are always sourced from exactly one warehouse — the safe and only currently supported behaviour.",
     "flag", None, None, None, None, 0, 0),
    ("Listing & Alloc", "ALC_MIN_CROSS_SHIP_QTY", "Minimum cross-warehouse shipment",
     "Reserved for the phase-4 freight guardrail. Below this quantity a line would not be sourced from a warehouse other than the store's own, to stop central pooling generating uneconomic single-piece movements between warehouses.",
     "No minimum — any quantity may be cross-shipped. Not wired yet; enable only once freight data shows small movements are a real cost.",
     "number", "0", 0, 500, None, 0, 0),
    ("Listing & Alloc", "ALC_MJREQ_SKIP_FACTOR", "MJ_REQ skip factor",
     "In the sequential per-OPT walk, an option is skipped when the remaining MAJ_CAT requirement is below this factor × OPT_MBQ.",
     "Engine constant 0.5 is used. Not wired yet.",
     "number", "0.5", 0.1, 1.0, None, 0, 1),
    ("Grid Builder", "GRID_ROW_SCOPE", "Grid row universe — company vs own RDC",
     "Which store × category rows every non-pivot grid (MJ, MJ_MERGE_RNG_SEG, MJ_RNG_SEG, MJ_FIT, MJ_FAB, MJ_CLR, MJ_M_VND_CD, … — Primary and Secondary alike) carries on top of the rows a store's own stock produces. COMPANY: a store gets a row for every MAJ_CAT (and sub-key) the company carries in ARS_MSA_TOTAL at ANY RDC. RDC: only the categories its own RDC carries (behaviour before 2026-10-12). Display, sale and MBQ fill is unchanged: a new row takes DISP_Q / SAL_PD from ARS_CALC_ST_MAJ_CAT (store display master Master_ALC_INPUT_ST_MAJ_CAT); without a maintained display it stays DISP_Q 0 / MBQ 0 and receives no stock. Takes effect from the next grid build (Run All / Generate full pipeline).",
     "COMPANY is used (the code default since 2026-10-12). To return to own-RDC rows, keep the rule Active and set the value to RDC.",
     "choice", "COMPANY", None, None, "COMPANY,RDC", 1, 1),
    # Grid Builder speed Part E (DEV hand-off 2026-12-14, app/services/grid_build_one_pass.py) — ship OFF
    ("Grid Builder", "GB_ONE_PASS", "Grid build in one pass",
     "Grid Builder builds each grid's lookups, MBQ / OPT_CNT / STR / L-7 × LW / DISP_Q, the NULL key fill and de-duplication in one SELECT in tempdb, then inserts the rows once into the emptied grid table with its primary key already on, instead of saving the rows and going over the whole table 8-10 more times (one UPDATE per lookup and per calculation, NULL fill, de-duplication, primary key drop and re-add). The grid table comes out the same (columns, types, rows, values, key). A grid the one-pass build cannot prove (a lookup key matching more than one row, an extra index or trigger on the grid table, a key over 900 bytes, any SQL error before the grid table is written) is built the old way. Run All reads the rule once and, with it on, starts the grids with the most rows first. Takes effect from the next grid build.",
     "Today's build: rows saved first, then one UPDATE / DELETE pass over the whole grid table per lookup and per calculation, the NULL key fill, de-duplication and primary key re-build; Run All starts grids in seq order.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "GRD_SEC_CAP_DEFAULT", "Default sec-cap % when grid blank",
     "Secondary-grid cap percentage used when a participating grid has no sec_cap_pct maintained.",
     "Hardcoded 130% is used. Not wired yet.",
     "number", "130", 100, 300, None, 0, 1),
    ("Listing & Alloc", "GRD_R09_FACTOR", "R09 headroom factor",
     "R09 skips upcoming options when the remaining MJ headroom is below this factor × ACS_D.",
     "Engine constant 0.5 is used. Not wired yet.",
     "number", "0.5", 0.1, 1.0, None, 0, 1),
    ("Pending Allocation", "DSP_BDC_SUPPRESS", "BDC suppression master",
     "Apply the hold-article and division-delete control tables when generating BDC, so controlled stock stays pending.",
     "Suppression tables are ignored — BDC generates for all pending rows. Not wired yet (tables are always applied today).",
     "flag", None, None, None, None, 0, 1),
    ("Pending Allocation", "MANUAL_BIG_STORE_LINES", "Manual Entry: ask before many lines for one store",
     "Before a manual upload is sent, the page asks \"N lines for 1 store, Q qty: is this a store-opening fill?\" "
     "for every store with at least this many lines in the upload (2026-12-11: 10,000 lines for HU89). Only a "
     "question: Yes sends the upload as it is.",
     "No question — a manual upload of any size for one store is sent at once.",
     "number", "2000", 100, 100000, None, 1, 1),
    ("Listing & Alloc", "MSA_NET_ARS_PEND", "Net ARS pending in FNL_Q",
     "Free-to-allocate stock nets off pendings created by ARS runs themselves (FNL_Q = STK − PEND).",
     "CAUTION: off means free stock ignores ARS-created pendings — double-allocation risk. Not wired yet.",
     "flag", None, None, None, None, 0, 1),
    ("Listing & Alloc", "ALC_MULTI_PARKED", "Multi-parked runs (parking mode)",
     "Allow new listing runs to stack alongside parked sessions that are still awaiting approve/reject. MIGRATED 2026-07-31 from Settings → Application (Parking Mode toggle) — this rule is now the source of truth; the old toggle reads/writes it too.",
     "Single-parked mode: a new run is BLOCKED (409) while any parked session awaits review, so the parked snapshot can't be overwritten. Admins can still bypass with a logged warning.",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "LST_AUDIT_ALL_TO_WORKING", "Audit mode — all rows to working",
     "Listing Part 7 copies EVERY ARS_LISTING row into ARS_LISTING_WORKING, including ineligible ones, so reviewers can see every excluded option and why. Allocation still processes only ELIG_FLAG=1 rows — run output is byte-identical either way. MIGRATED 2026-07-31 from Settings → Application (shift_all_to_working).",
     "Working table carries only eligible (ELIG_FLAG=1) rows — leaner and faster, but excluded options are not visible for audit.",
     "flag", None, None, None, None, 1, 1),
    ("Listing & Alloc", "LST_GRID_REQ_SINGLE_PASS", "Grid REQ after excess in one pass (Part 4e)",
     "Listing Part 4e deducts ART_EXCESS from every grid's stock and recomputes its REQ in ONE UPDATE: excess rows are read once and aggregated per grid in small temp tables. Same formulas as the per-grid path, so results are identical; any failure falls back to the per-grid path for the grids not yet written.",
     "Per-grid path — each grid aggregates and rewrites the whole listing (2 full passes per grid, ~39 min on a 9-grid, 9M-row run). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_MP_ONCE", "Product master read once (Parts 3.6 / 4 / 4c)",
     "Listing reads vw_master_product ONCE per run into a small indexed temp table (#lst_mp) for the articles on the listing, and the Part 4 pre-resolve pass writes the grid attribute columns and GEN_ART_DESC from it in one pass — instead of joining the view to the whole listing in Part 3.6 and again in Part 4. Part 4c SEG uses the same per-MAJ_CAT aggregate from #lst_seg. Same expressions; any failure falls back to the view path for that step.",
     "The view is joined to the whole listing in Part 3.6 (GEN_ART_DESC, 13M rows incl. MIX rows deleted later) and again in Part 4 pre-resolve (~28 min on 2026-10-18). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_WORKING_CALC_IN_SELECT", "Working-table calculations in the SELECT INTO (Part 7)",
     "Listing Part 7 computes the MBQ growth columns of every grid (ORIG, REV, promoted MBQ/REQ, MJ WITH/NO_EXC) as column expressions of the SELECT INTO that creates ARS_LISTING_WORKING — no extra passes. Same values, column order and types as the per-prefix path; falls back to it on any problem. (FS-LAR-25 — growth part; GH/H, PRI_CT%, ALLOC_FLAG, ST_RANK and ELIG not yet moved.)",
     "Per-prefix path — 4 ALTERs + up to 6 full UPDATEs of the 9.2M-row working table per grid (54 passes, ~22 min on 2026-10-18). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_GRID_JOIN_SINGLE_PASS", "Grid columns in one pass (Part 4a)",
     "Listing Part 4a writes every grid's STK_TTL / STR / CONT / MBQ / OPT_CNT / DISP_Q columns in ONE UPDATE with a LEFT JOIN per Grid Builder grid (dynamic); a column is written only where its grid matched, exactly like the per-grid INNER JOIN. Falls back to per-grid updates on any problem. (FS-LAR-22)",
     "Per-grid path — one full UPDATE of the listing per grid (9 passes, ~14 min on 2026-10-18). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_OPT_CALC_SINGLE_PASS", "Option formulas in one pass (Parts 4b–4d)",
     "Listing Parts 4b–4d compute PER_OPT_SALE, the MANUAL_DENSITY override of ACS_D, SEG, OPT_MBQ, OPT_REQ, OPT_MBQ_WH (with hold suppression), OPT_REQ_WH, OPT_REQ_ROD, MAX_DAILY_SALE, ART_EXCESS and EXCESS_STK in ONE UPDATE that keeps today's order of evaluation. Falls back to the per-step code on any problem. (FS-LAR-23)",
     "Per-step path — about 11 full passes plus 3 diagnostic scans (~20 min on 2026-10-18). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    # Listing speed Part F (DEV hand-off 2026-12-14, app/services/listing_passes.py) — ship OFF
    ("Listing & Alloc", "LST_FEWER_PASSES", "Parts 3.5 – 3.6 in one pass",
     "Listing build Parts 3.5 – 3.6 — ACS_D / ALC_D (+ACS_D_BASE, ACS_GR), LISTING / I_ROD / CLR_MIN / CLR_MAX / FOCUS caps, the A / A_MIX I_ROD floor, AUTO_GEN_ART_SALE, AGE, RL_HOLD_QTY, MSA_FNL_Q, VAR_COUNT / VAR_FNL_COUNT and the OPT_TYPE classification — in ONE UPDATE over ARS_LISTING (hash joins) plus one count read, instead of ten UPDATEs and four count reads. Same value in every column. Cross RDC mode, All RDCs when ARS_MSA_VAR_ART has neither SZ nor ARTICLE_NUMBER, or a written column that is not FLOAT keep the per-step updates; a failed one pass is rolled back and the per-step updates run.",
     "Ten full passes over the listing as today (run 20261212_102231_703: Parts 3.5 + 3.55 + 3.6 = 48 min). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Listing & Alloc", "LST_LISTING_CX", "Listing option key clustered + fresh statistics",
     "Part 2.5 (listings of 5000+ rows) builds (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR) as the CLUSTERED index of ARS_LISTING, then IX_WERKS_MJ and IX_GENART (IX_OPTKEY would repeat the key); after Part 3.7, UPDATE STATISTICS on ARS_LISTING so Part 4 plans on the row count left after the MIX delete. Physical only: same rows, same values. A failed clustered build falls back to today's three nonclustered indexes.",
     "ARS_LISTING stays a heap: rows move to forwarded records as Parts 3.5 – 4 add columns, and Part 4 plans on statistics from before the Part 3.7 MIX delete (run 20261212_102231_703: Part 4 UPDATE estimated 1.9 M rows, did 7.65 M). Same results, slower.",
     "flag", None, None, None, None, 1, 0),
    ("Reports", "UPC_TRACKING_ENABLED", "UPC Store Tracking module",
     "Master switch for the UPC Store Tracking module (/reports/upc-tracking): uploads, event history and live MBQ/stock joins.",
     "Module continues to work — this switch is not read by any code yet (wiring pending).",
     "flag", None, None, None, None, 0, 1),
    ("Settings", "SEC_SINGLE_LOGIN", "Single login per user",
     "When ACTIVE, each user may hold only ONE live session: a new login automatically signs out that user's other sessions (their tokens die on the next request). When INACTIVE (default), the same user may stay logged in from any number of devices/browsers at once.",
     "Default behavior — unlimited concurrent logins per user; sessions are still recorded and individually revocable from the sessions API.",
     "flag", None, None, None, None, 1, 0),
    ("Performance", "PERF_LISTING_SUMMARY_CACHE", "Listing summary cache",
     "Listing & Alloc's summary (tiles, RDC / MAJ_CAT / status charts) is worked out once per data scope and kept in each server's memory until one of its tables changes — a run, approve, reject, revert, MSA or store-master change by any server. Users opening the page together share one calculation. Same numbers; at most 15 s old while a run is writing.",
     "Every open of Listing & Alloc recounts the summary from the 5.9 M-row listing and working tables (~40 s on prod, more when several users open it at once).",
     "flag", None, None, None, None, 1, 0),
    ("Performance", "UPLOAD_DELETE_SETBASED", "Upload Delete in one pass",
     "An upload in Delete mode stages the file's keys once, counts which exist, and deletes them in batches of 50,000 file rows with a commit after each — the table is locked for seconds per batch. Same deleted / not found / error counts. Stop keeps the batches already deleted.",
     "Row-by-row: a SELECT and a DELETE per file row (100,000 round trips for 50,000 rows) inside ONE transaction that locks the table until the last row.",
     "flag", None, None, None, None, 1, 0),
    ("Performance", "ALC_APPROVE_BATCHED", "Approve and revert in batches",
     "Approve moves a parked session's rows to history 50,000 at a time, each batch in its own short transaction (alloc last, so a new run stays blocked until the move ends); revert of an approve moves them back the same way. A stopped approve carries on from the rows still parked when run again. Reject waits for a running approve instead of deleting a half-approved session.",
     "Approve moves every row of the session (~8.4 M on a full run) in one transaction: other users wait on its locks for tens of minutes and very large sessions can fill the transaction log (Msg 9002).",
     "flag", None, None, None, None, 1, 0),
    ("Performance", "ALC_APPROVE_ASYNC", "Approve in the background",
     "Approve returns at once and runs as a background job; the Listing page shows its step and rows moved until it ends, and the job keeps its start / end time. Report events and the MSA vs Alloc review build follow as before.",
     "Approve is one browser request: after 5 minutes the browser shows a timeout error while the server carries on.",
     "flag", None, None, None, None, 1, 0),
    ("Settings", "SEC_IDLE_LOGOUT", "Idle sign-out",
     "Signs a user out after SEC_IDLE_MINUTES without mouse, key, click or scroll in any ARS tab of their browser, after a warning with Stay signed in. Never while an action is still waiting for the server or a job the user started is running (upload, export, MSA, Get Data, report, listing run, approve, DO update, revert, BDC) — the clock restarts when the job ends. Sign-out closes the server session too. Also: tokens last 60 min (renewed silently while the user works) / 12 h, and the prod server closes sessions not seen for SEC_SESSION_BACKSTOP_HOURS unless a job runs. Signing out never stops a job.",
     "Nobody is signed out: tokens last 8 h and renew for 7 days, Sign Out only clears the browser, and session rows stay active forever (374 for 5 users on 29 Oct). Idle tabs keep calling the server.",
     "flag", None, None, None, None, 1, 0),
    ("Settings", "SEC_IDLE_MINUTES", "Idle sign-out after (minutes)",
     "Minutes without activity before an idle user is signed out (when SEC_IDLE_LOGOUT is on).",
     "30 minutes.",
     "number", "30", 5, 480, None, 1, 1),
    ("Settings", "SEC_IDLE_WARN_MINUTES", "Idle warning before sign-out (minutes)",
     "How long before the sign-out the warning with Stay signed in appears.",
     "2 minutes.",
     "number", "2", 1, 10, None, 1, 1),
    ("Settings", "SEC_SESSION_BACKSTOP_HOURS", "Close sessions not seen for (hours)",
     "The prod server closes active sessions whose browser has not called it for this many hours (a closed laptop, a lost tab), unless that user has a job running. Runs every 15 minutes when SEC_IDLE_LOGOUT is on.",
     "2 hours.",
     "number", "2", 1, 24, None, 1, 1),
    ("Performance", "HIST_ARCHIVE_ON", "History archive (nightly move)",
     "Every night at HIST_ARCHIVE_HOUR the prod server applies Settings › History & Archive: each switched history table (ARS_ALLOC_HISTORY, ARS_LISTING_WORKING_HISTORY, …) whose row is on keeps its newest X approved runs and moves older ones into its columnstore <table>_ARCHIVE in committed batches; archived runs older than that table's Y days are deleted and the archive reorganised; date-keyed archives (ET_STORE_STOCK_ARCHIVE_DATA) lose rows older than Y days. X and Y are set per table on that page. Only tables switched by hand (scripts/042_history_archive.py) move. Waits while a listing run or approve is in progress; every run is in ARS_HIST_RUN_LOG.",
     "History tables keep growing as heaps (~370 GB on 12 Nov 2026, ~18 GB per approved run); nothing moves to an archive. Run now on the History & Archive page still works.",
     "flag", None, None, None, None, 1, 0),
    ("Performance", "HIST_ARCHIVE_HOUR", "History: nightly move hour (IST)",
     "Hour of the day (IST) the nightly move runs — after the night's approve, before the first DO update.",
     "05:00 IST.",
     "number", "5", 0, 23, None, 1, 1),
    ("Performance", "HIST_ARCHIVE_BUDGET_MIN", "History: nightly move time limit (minutes)",
     "The nightly move (and Run now) stops starting new work after this many minutes; the next run carries on where it stopped.",
     "120 minutes.",
     "number", "120", 15, 360, None, 1, 1),
    ("Reports", "RPT_REVIEW_PREBUILD", "MSA vs Alloc Review: build every part after approve",
     "After a run's review is built, the same background job works out the parts otherwise built when a reviewer first opens them: why MSA was left and stock by SLOC (every MAJ_CAT), then could still go for every MAJ_CAT, biggest first. The first reviewer never waits (could still go of the biggest MAJ_CAT took ~35 s on first open).",
     "Those parts are built on first open, so the first reviewer of each MAJ_CAT waits for them.",
     "flag", None, None, None, None, 1, 0),
    ("Reports", "RPT_REVIEW_KEEP", "MSA vs Alloc Review: sessions kept",
     "When active, only the newest N reviews are kept (N = this value); older ones are deleted after each build, in addition to the 30-day limit.",
     "Reviews are kept 30 days, however many runs that is.",
     "number", "10", 3, 60, None, 1, 0),
    ("Reports", "RPT_REVIEW_SNAP", "MSA vs Alloc Review: one copy of each run (runs kept)",
     "When active, the review build copies the run's listing, allocation and MSA rows once into its own tables (ARS_RPT_MSA_ALLOC_SNAP_LISTING / _ALLOC / _MSA__<batch>, sorted by MAJ_CAT, page-compressed), and every review screen reads that copy: a MAJ_CAT opens in seconds instead of 30-60 s and the pre-build takes minutes, not hours. The copies of the newest N runs are kept (N = this value); older ones are dropped at the next build. No copy when the data drive has less than 40 GB free.",
     "Every review screen reads the run from the history heaps (ARS_LISTING_WORKING_HISTORY: only a SESSION_ID index), 30-60 s per MAJ_CAT on first open; the pre-build takes hours.",
     "number", "6", 1, 20, None, 1, 0),
    ("Data Management", "DAT_DICT_SELF_HEAL", "Dictionary seed self-heal",
     "Refresh system-owned data-dictionary rows from the in-code SEED when their text drifts; user-edited rows are never touched.",
     "Dictionary text freezes at its current state; only brand-new columns are inserted. Not wired yet.",
     "flag", None, None, None, None, 0, 1),
]

# Plain-English algorithm + worked example per rule — rendered in the
# page's Algorithm tab. Kept separate from SEED so tuples stay readable.
ALGO: Dict[str, str] = {
    "LST_IROD_AMIX_FLOOR": (
        "I_ROD is filled in 3 layers, in order:\n"
        "  1. MAJ_CAT cascade — I_ROD from ARS_CALC_ST_MAJ_CAT\n"
        "  2. Article override — ARS_CALC_ST_ART value wins where maintained\n"
        "  3. THIS RULE — for CLR 'A'/'A_MIX' only:\n"
        "       if I_ROD (or blank/0) < floor F  →  set I_ROD = F\n"
        "       if I_ROD >= F                    →  KEEP maintained (MAX semantics)\n"
        "Result: I_ROD = MAX(maintained, F). The rule can only lift, never lower.\n"
        "Downstream: option gets rounds 1..I_ROD, per-size target/cap = I_ROD × SZ_MBQ,\n"
        "excess ceiling = MAX(I_ROD, excess multiplier).\n\n"
        "Example (F=2): maintained NULL→2, 1→2, 2→2, 3→3 (kept), 6→6 (kept);\n"
        "CLR 'RED' rows never touched. With SZ_MBQ=3: floored option targets 6 pcs\n"
        "over 2 rounds; a maintained-3 option targets 9 pcs over 3 rounds."
    ),
    "LST_OPT_STATUS_STAMP": (
        "After allocation (Part 8.5), per option compute post = STK_TTL + ALLOC_QTY\n"
        "and shelf-need g = Stock% × ACS_D (18 if blank). First match wins:\n"
        "  1. OPT_TYPE L   → L        2. OPT_TYPE MIX → MIX\n"
        "  3. RL,  alloc=0 → WRL      4. TBL, alloc=0 → UNQ   (unqualified this run)\n"
        "  5. post < g     → MIX      (shipped but display under threshold)\n"
        "  6. TBL → NL     7. TBC → RL     8. RL → RL\n"
        "  9. leftovers: alloc>0 → RL, else L.   No 'NA' — vocabulary is exhaustive.\n"
        "Also stamps TBL_LISTED_DATE on a TBL's first allocation.\n\n"
        "Example (ACS_D=20 → g=12): TBL shipped 15 → NL; TBL shipped 5 → MIX;\n"
        "TBL shipped 0 → UNQ; RL shipped 0 → WRL; TBC shipped to 14 → RL."
    ),
    "LST_STATUS_BEFORE_PARK": (
        "End of a listing run, in this order while the rule is ON:\n"
        "  8.37 RDC split  →  8.38 plain notes  →  8.5 OPT_STATUS + TBL_LISTED_DATE\n"
        "  →  8.55 hold release  →  8.4 keep the rows for review (PARKED)\n"
        "Approve copies the PARKED rows into *_HISTORY, so history keeps what\n"
        "the working tables held when the rows were parked.\n"
        "OFF = old order: 8.4 parks first, 8.5 / 8.55 stamp only the working\n"
        "table afterwards (8.55 also patches ARS_ALLOC_PARKED and the split\n"
        "rows), so the listing history has OPT_STATUS NULL.\n\n"
        "Example (run 20261202_163401_044): ARS_LISTING_WORKING 3,625,051 rows,\n"
        "all stamped (2,629,989 UNQ, 13,417 NL ...); the same 3,625,051 rows in\n"
        "ARS_LISTING_WORKING_HISTORY had OPT_STATUS NULL. With the rule ON the\n"
        "history row of an option says UNQ / NL / RL / WRL / L / MIX like the\n"
        "working row."
    ),
    "LST_ONE_GROWTH": (
        "GR = DISP_GR_DGR of the store × MAJ_CAT (ARS_CALC_ST_MAJ_CAT; blank / 0 = 1).\n"
        "Rule ON:\n"
        "  1. Listing Part 3.5: ACS_D = ACS_D × GR, ACS_D_BASE = ACS_D, ACS_GR = GR\n"
        "     (same UPDATE that loads ACS_D, no extra pass); MIX lines in Part 3.7\n"
        "     take the same grown value.\n"
        "  2. Grid Builder: OPT_CNT = ROUND(DISP_Q × CONT ÷ ACS_D) — no GR.\n"
        "     MBQ = (SAL_PD × BGT_SL_GR_DGR) × ALC_D + DISP_Q × GR, unchanged.\n"
        "  3. Part 4b PER_OPT_SALE = ((MBQ − DISP × GR) ÷ DISP × ACS_D_BASE) ÷ ALC_D\n"
        "     (today: (MBQ − DISP) ÷ DISP × ACS_D, which counts the display growth\n"
        "     as sale when GR ≠ 1).\n"
        "  4. Everything after reads ACS_D and follows: display check (Stock % ×\n"
        "     ACS_D), OPT_TYPE, OPT_MBQ = ACS_D + rate × ALC_D, allocation display\n"
        "     rounds, OPT_STATUS. MANUAL_DENSITY replaces ACS_D as typed.\n"
        "Rule OFF: today — ACS_D_BASE = ACS_D, ACS_GR = 1, OPT_CNT with GR.\n\n"
        "Example (HO20 M_JEANS): display 840 pcs, ACS_D 10, GR 1.2.\n"
        "  OFF: 1,008 display pcs ÷ 10 = 101 slots of 10; a design is displayed\n"
        "       from 6 pcs (60%).\n"
        "  ON : 840 ÷ 10 = 84 slots of 12 (1,008 pcs); displayed from 7.2 pcs;\n"
        "       each design's target grows by 2 (OPT_MBQ 11 → 13).\n"
        "  GR 1.0: ON = OFF, every figure the same."
    ),
    "LST_MIX_AGGREGATE": (
        "Listing Part 3.7: collect all OPT_TYPE='MIX' rows per (store, MAJ_CAT),\n"
        "sum the numeric columns, fetch ACS_D/ALC_D fresh (not summed), write ONE\n"
        "row with GEN_ART=0, CLR='MIX'; delete the originals.\n"
        "'each' keeps every MIX row as its own line instead.\n\n"
        "Example: store 101 × M_TEES_HS has 9 MIX options → one MIX line whose\n"
        "STK_TTL is the 9-row sum. Last run: 836 MIX rows → ~90 lines."
    ),
    "LST_RL_REQUIRES_MSA": (
        "OPT_TYPE classification (Part 3.6) — the RL branch requires fresh supply:\n"
        "  RL = (stock >= g AND (MSA_FNL_Q > 0 OR hold > 0))\n"
        "       OR (sold-out AND hold-only)\n"
        "With this rule OFF the pre-2026-07-30 branch returns: adequate stock +\n"
        "an open hold alone (MSA=0) would classify RL.\n\n"
        "Example: stock 15 (g=12), MSA=0, hold=5 → ON: RL only via the hold-release\n"
        "path at alloc; OFF: classified RL purely because a hold exists."
    ),
    "ALC_HOLD_RELEASE_855": (
        "Part 8.55, after OPT_STATUS stamping: for every option with\n"
        "OPT_STATUS='MIX' AND HOLD_QTY>0:\n"
        "  1. remember qty in HOLD_RELEASED_QTY (option row)\n"
        "  2. zero HOLD_QTY on ARS_LISTING_WORKING, ARS_ALLOC_WORKING and this\n"
        "     session's ARS_ALLOC_PARKED (parked feeds hold-tracking at Approve;\n"
        "     with LST_STATUS_BEFORE_PARK on, parking comes after this step and\n"
        "     copies the zeroed rows, so the parked update finds nothing)\n"
        "  3. stamp ';HOLD_RELEASED_NOT_COVERED(n)' in ALLOC_REMARKS\n"
        "Freed pieces simply stay in the free pool for the next run.\n\n"
        "Example: option shipped 5 of need 12 (under cover) holding 3 at RDC →\n"
        "3 pcs released to pool. Covered NL options keep their holds untouched."
    ),
    "ALC_PLAIN_NOTES": (
        "Run Part 8.38 (after the RDC split pass, before parking) and after Retry failed:\n"
        "  1. each size line: Result from what it got against its plan over all displays;\n"
        "     the reason from SKIP_REASON, else from its own remark (warehouse empty,\n"
        "     pack, size check, budget, plan limit ...)\n"
        "  2. each listed article: Sent in full when it got what the store needs now\n"
        "     (OPT_REQ) and no size it needed went empty; the reason = the most important\n"
        "     of its own stops and its sizes' reasons (plan details missing > plan limit >\n"
        "     type limit > budget > no room for a new article > close to target > sizes >\n"
        "     category full / need met / no room in plan > half a pack > warehouse ran out\n"
        "     > already has enough)\n"
        "  3. a note with the numbers and the remark read out step by step\n"
        "  4. articles left out at listing: their listing reasons in words (Stage D)\n"
        "  5. check: every listed article has a note; no size says 'warehouse ran out'\n"
        "     while the warehouse still had it (logged as CHECK)\n\n"
        "Example: HA10 girls' cap 1133101986 -> Sent in part / Warehouse ran out / 'Sent 2 of\n"
        "the 4 pcs the store needs: the warehouse had only 2 of this article left.'"
    ),
    "ALC_TBL_HOLD_RETRY": (
        "Engine, end of each MAJ_CAT's TBL waterfall (Option B):\n"
        "  1. find TBL options that shipped but stayed under cover\n"
        "     (STK_TTL + Σ SHIP < Stock% × ACS_D)\n"
        "  2. release their HOLD_QTY into the LIVE pool_dict\n"
        "  3. run ONE extra TBL band pass — still-hungry options (PARTIAL /\n"
        "     POOL_EMPTY sizes) consume the freed pieces the SAME run; all gates\n"
        "     re-apply; gate-vetoed (SKIPPED) options stay skipped\n"
        "  4. a released option cannot re-take its own pieces (POOL_CONSUMED\n"
        "     stays spent). Part 8.55 remains the post-run safety net.\n\n"
        "Example: store S2 under cover holding 4 pcs of size M → released; store\n"
        "S3 (same article, POOL_EMPTY on M) receives them in the retry pass.\n"
        "Measured potential on live data: 133/133 freed pcs had same-run takers."
    ),
    "ALC_MJREQ_SKIP_FACTOR": (
        "Sequential per-OPT walk within (store, MAJ_CAT), priority RL→TBC→TBL:\n"
        "req_rem starts at MJ_REQ and each shipping OPT consumes its ship qty.\n"
        "Before each OPT: if req_rem < factor × OPT_MBQ → SKIP the OPT\n"
        "(remaining budget too small to make a meaningful display).\n\n"
        "Example (factor 0.5): req_rem 4, next OPT_MBQ 10 → 4 < 5 → skipped;\n"
        "req_rem 6 → 6 >= 5 → OPT is allowed to ship."
    ),
    "GB_ONE_PASS": (
        "rule OFF → stage SELECT → chunked INSERT into the grid table → S5 store\n"
        "  rows → one UPDATE per lookup (+ CO fallback, LISTING DELETE) → MBQ ×2,\n"
        "  OPT_CNT, L-7 × LW, STR, DISP_Q → NULL key fill → de-duplication →\n"
        "  primary key drop + add  (8-10 full passes over the grid table)\n"
        "rule ON  → stage SELECT → #gb_src (typed like the grid) + S5 rows →\n"
        "  ONE SELECT … INTO #gb_calc (every lookup a LEFT JOIN, each old\n"
        "  UPDATE one nested level, same formula text, same order) → old ALTERs\n"
        "  + primary key on the EMPTY grid table → chunked insert, once.\n"
        "Old steps instead when: a lookup key matches more than one row, a grid\n"
        "column has an unexpected type / collation, an extra index or trigger,\n"
        "a key over 900 bytes, any SQL error in the tempdb steps.\n\n"
        "SQL Express (synthetic, tempdb tables): MJ + CLR + GEN_ART + VAR_ART\n"
        "27.0 s OFF vs 27.4 s ON — the gain is in Rep_Data writes, not measured."
    ),
    "GRID_ROW_SCOPE": (
        "Grid build, step S5 (synthetic rows, non-pivot grids only), after the\n"
        "stock pivot has produced a row for every store × key the store STOCKS:\n"
        "  COMPANY → universe = every ST_MASTER store (ST_STATUS OLD/NEW/UPC)\n"
        "            × every DISTINCT key in the latest ARS_MSA_TOTAL, any RDC\n"
        "  RDC     → universe = ARS_MSA_TOTAL joined to ST_MASTER ON RDC, so a\n"
        "            store only sees keys its own RDC carries\n"
        "Universe rows with no grid row at the full key are inserted with\n"
        "stock 0, then the normal LISTING=1 filter, CONT lookup and MBQ /\n"
        "OPT_CNT maths run on them exactly as on stock rows. A Run All pins the\n"
        "value once so all grids of a run share one universe.\n"
        "MBQ needs DISP_Q > 0 (no fixture ⇒ MBQ 0) and listing blocks options\n"
        "with MJ_DISP_Q = 0 (NO_DISPLAY), so a new row ships stock only when the\n"
        "store has a display maintained in Master_ALC_INPUT_ST_MAJ_CAT.\n\n"
        "Example: HA13 (Ziro, RDC DW01) × YGW_SKEEVY — only DH24 holds stock.\n"
        "RDC: no ARS_GRID_MJ row. COMPANY: row created (stock 0, ACS_D 22,\n"
        "ALC_D 5) with DISP_Q 0 / MBQ 0 until a display is maintained for it.\n"
        "Measured 2026-10-12: +10,921 ARS_GRID_MJ rows (303 stores, 107 cats);\n"
        "342 of them have a maintained display and get MBQ > 0."
    ),
    "GRD_SEC_CAP_DEFAULT": (
        "Sec-cap pre-gate per participating grid:\n"
        "  budget = MAX(0, grid MBQ_ORIG × cap% − grid STK_TTL); breach = block.\n"
        "cap% comes from ARS_GRID_BUILDER.sec_cap_pct; when NULL/blank, THIS\n"
        "value is used as the default.\n\n"
        "Example (default 130): grid MBQ_ORIG 100, stock 110 → budget =\n"
        "130 − 110 = 20 pcs headroom; at 140 stock the grid blocks new ships."
    ),
    "GRD_R09_FACTOR": (
        "R09 headroom check at each OPT_TYPE boundary (after RL, before TBC…):\n"
        "per (store, MAJ_CAT), headroom = cap% × MJ_MBQ − MJ_STK_TTL − Σ allocated.\n"
        "If headroom < factor × ACS_D → all PENDING rows of the UPCOMING types\n"
        "are skipped (not enough room left for even a fraction of one option).\n\n"
        "Example (factor 0.5, ACS_D 18): headroom 7 < 9 → upcoming TBC/TBL\n"
        "options at that store×MAJ_CAT are skipped this run."
    ),
    "DSP_BDC_SUPPRESS": (
        "BDC generation (/pend-alc/bdc-generate) applies NOT EXISTS against three\n"
        "control tables: ARS_HOLD_ARTICLE_BDC, ARS_DIVISION_DELETE_BDC and\n"
        "ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC — matching pending rows are excluded\n"
        "from the BDC so the stock stays pending (controlled). STORE = ALL = every\n"
        "store; a rule with VALID_FROM / VALID_TO holds only inside that period\n"
        "(kept on Pending Allocation › BDC Hold, every change in history).\n\n"
        "Example: ALL × L_UPRIGHT until 15-Dec → no L_UPRIGHT goes in any BDC till\n"
        "then; BDC Hold › Gap report lists the pending it holds."
    ),
    "MSA_NET_ARS_PEND": (
        "MSA free stock per (article, RDC):\n"
        "  FNL_Q = MAX(STK_QTY − PEND_QTY, 0)\n"
        "where PEND_QTY sums the open (undelivered) pendings, including those\n"
        "created by earlier ARS runs.\n\n"
        "Example: warehouse 100 pcs, open pendings 30 → FNL_Q = 70. Without\n"
        "netting the run would see 100 and could promise the same 30 twice."
    ),
    "DAT_DICT_SELF_HEAL": (
        "On every dictionary load (GET /data-dictionary → _ensure_table):\n"
        "  1. INSERT any SEED column not present\n"
        "  2. for rows still system-owned (updated_by in seed/code-sweep) whose\n"
        "     text differs from the in-code SEED → UPDATE to the SEED text\n"
        "  3. user-edited rows (updated_by = a username) are NEVER touched.\n\n"
        "Example: OPT_TYPE description changed in code → next page load refreshes\n"
        "the row; a column you edited by hand keeps your wording forever."
    ),
    "ALC_MULTI_PARKED": (
        "Guard at the start of /listing/generate:\n"
        "  if THIS RULE is OFF and any parked session is awaiting approve/reject\n"
        "  → block the run (HTTP 409) so the parked snapshot can't be overwritten\n"
        "    by a new run recreating ARS_ALLOC_WORKING / ARS_LISTING_WORKING.\n"
        "  ADMIN / SUPER_ADMIN bypass the block (logged as a warning).\n"
        "  ON → runs stack alongside pending parked sessions (multi-parked).\n\n"
        "Example: session A parked awaiting review; user starts run B —\n"
        "OFF: 409 'approve/reject first'; ON: run B proceeds and parks alongside."
    ),
    "LST_AUDIT_ALL_TO_WORKING": (
        "Listing Part 7 builds ARS_LISTING_WORKING from ARS_LISTING:\n"
        "  rule OFF → SELECT ... WHERE ELIG_FLAG = 1   (eligible rows only)\n"
        "  rule ON  → SELECT ... (no WHERE — every row, incl. ineligible)\n"
        "Allocation always processes only ELIG_FLAG=1 rows either way, so run\n"
        "output is byte-identical — ON only adds audit visibility (query\n"
        "ELIG_REASON to see why a row was excluded). Larger working/parked tables.\n\n"
        "Example: 2.1M listing rows, 18k eligible → OFF: working has 18k rows;\n"
        "ON: working has all rows with ELIG_REASON = NOT_LISTED / NO_STOCK / …"
    ),
    "LST_GRID_REQ_SINGLE_PASS": (
        "For every grid Part 4a joined (dynamic — read from Grid Builder):\n"
        "  exc        = SUM(ART_EXCESS) by WERKS, MAJ_CAT + the grid's keys\n"
        "  <g>_STK_TTL = MAX(0, ROUND(<g>_STK_TTL - exc))\n"
        "  <g>_REQ     = MAX(0, ROUND(<g>_MBQ - deducted stock))\n"
        "  (MJ: MJ_REQ = MIN(WITH_EXC, NO_EXC), audit cols kept)\n"
        "rule ON  → 1 read of rows with ART_EXCESS <> 0, one small aggregate\n"
        "           per grid, ONE UPDATE writing every grid\n"
        "rule OFF → per grid: aggregate the whole listing + rewrite it\n\n"
        "Example: 9 grids, 9.2M rows → OFF = 18 full passes; ON = 1 filtered\n"
        "read + 1 rewrite. A row with no excess gets exc = 0 either way, so\n"
        "every STK_TTL / REQ value is identical."
    ),
    "LST_MP_ONCE": (
        "Part 3.6 (rule ON): #lst_mp = vw_master_product rows for the articles on\n"
        "  the listing (+ article 0, the MIX lines), one row per article,\n"
        "  columns = GEN_ART_DESC + every grid attribute Grid Builder needs.\n"
        "  GEN_ART_DESC is not written yet.\n"
        "Part 4 pre-resolve: ONE UPDATE from #lst_mp writes the attributes\n"
        "  (same ISNULL/TRIM expressions) and GEN_ART_DESC where still NULL —\n"
        "  MIX lines keep 'MIX'.\n"
        "Part 4c: SEG = the same MAX(SEG) per MAJ_CAT, from #lst_seg.\n"
        "rule OFF: the view is joined to the whole listing in 3.6 and in 4.\n\n"
        "Example: 13.4M rows at 3.6, 9.2M at Part 4, ~20k articles → OFF = two\n"
        "full joins to the view + two rewrites; ON = one view read of ~20k\n"
        "articles + one rewrite. If the view has two rows for one article the\n"
        "old path picked either; ON keeps the one with a description (logged)."
    ),
    "LST_WORKING_CALC_IN_SELECT": (
        "Per grid prefix p (MJ + every active non-pivot grid — dynamic), g = growth %:\n"
        "  p_MBQ_ORIG = p_MBQ ; p_REQ_ORIG = p_REQ\n"
        "  p_MBQ_REV  = ROUND(p_MBQ_ORIG × g/100, 0)\n"
        "  p_REQ_REV  = MAX(0, ROUND(p_MBQ_REV − p_STK_TTL, 0))   (MJ: MIN(WITH_EXC, NO_EXC))\n"
        "  g ≠ 100 → p_MBQ = p_MBQ_REV, p_REQ = p_REQ_REV\n"
        "rule ON  → all of it inside the SELECT INTO that builds the working table\n"
        "rule OFF → SELECT INTO, then per prefix 4 ALTERs + up to 6 UPDATEs\n\n"
        "Example: 9 grids, 9.2M rows, g = 110 → OFF = 54 full passes after the\n"
        "copy; ON = 0. Every value, column and column order is the same."
    ),
    "LST_GRID_JOIN_SINGLE_PASS": (
        "For every active, non-pivot Grid Builder grid whose keys are on the listing:\n"
        "  <prefix>_<col> = TRY_CAST(grid.<col> AS FLOAT) where the grid row matches\n"
        "rule ON  → ONE UPDATE … LEFT JOIN grid1 … LEFT JOIN grid9; a column is set\n"
        "           only where its own grid matched (else it keeps its value)\n"
        "rule OFF → one UPDATE … INNER JOIN per grid\n\n"
        "Example: 9 grids × 9.2M rows → OFF = 9 full rewrites; ON = 1."
    ),
    "LST_OPT_CALC_SINGLE_PASS": (
        "One UPDATE, layered so every value reads what it reads today:\n"
        "  X0  ACS_D after the MANUAL_DENSITY override; PER_OPT_SALE from the\n"
        "      ORIGINAL ACS_D (4b runs before the override); SEG after the merge\n"
        "  X1  OPT_MBQ, OPT_MBQ_WH (hold days for TBL)\n"
        "  X2  hold suppression: OPT_MBQ_WH = OPT_MBQ where UPC / APP / GM toggles hit\n"
        "  X3  OPT_REQ, OPT_REQ_WH, OPT_REQ_ROD, MAX_DAILY_SALE, ART_EXCESS (= EXCESS_STK)\n"
        "rule OFF → each of these is its own full UPDATE (~11 passes + 3 scans).\n\n"
        "Example: 9.2M rows with all three skip-hold toggles set → OFF computes\n"
        "OPT_MBQ_WH, then rewrites 9.18M rows to undo the hold; ON computes the\n"
        "final value once."
    ),
    "LST_FEWER_PASSES": (
        "One UPDATE … FROM ARS_LISTING LEFT JOIN each source, OPTION (HASH JOIN),\n"
        "layered so every value reads what it reads today:\n"
        "  X1  each source's value (no match → the row keeps its value, like\n"
        "      today's INNER JOIN UPDATE)\n"
        "  X2  ARS_CALC_ST_ART cascade over X1 (LISTING / I_ROD / FOCUS caps)\n"
        "  X3  A / A_MIX I_ROD floor over X2 (LST_IROD_AMIX_FLOOR)\n"
        "  X4  OPT_TYPE (MIX / L / RL / TBC / TBL) from X1's ACS_D, MSA_FNL_Q,\n"
        "      RL_HOLD_QTY\n"
        "then ONE read gives every count the run logs (RL, MIX, TBL, TBC,\n"
        "untagged, MIX before Part 3.7).\n"
        "rule OFF → ten UPDATEs + four count reads (Parts 3.5, 3.5a, 3.5b, 3.5c,\n"
        "3.54, 3.55, 3.6).\n\n"
        "Without the hash hint SQL Server picked nested loops over the MSA / VAR\n"
        "aggregate: 500k rows took 284 s instead of 9.5 s."
    ),
    "LST_LISTING_CX": (
        "Part 2.5 (rule ON, 5000+ rows):\n"
        "  CREATE CLUSTERED INDEX CX_ARS_LISTING_OPTKEY\n"
        "      ON ARS_LISTING (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR)\n"
        "  + IX_WERKS_MJ, IX_GENART (failed clustered build → today's 3 indexes)\n"
        "after Part 3.7:  UPDATE STATISTICS ARS_LISTING\n"
        "rule OFF → heap + IX_WERKS_MJ, IX_GENART, IX_OPTKEY, no stats refresh.\n\n"
        "Example (1M rows, SQL Express): six Part-4a-like grid UPDATEs 18.8 s →\n"
        "11.5 s; the table is ~50 % larger (page splits)."
    ),
    "UPC_TRACKING_ENABLED": (
        "Intended wiring (pending): the /upc-store-track API checks this rule\n"
        "on every call — OFF → endpoints return 'module disabled by admin' and\n"
        "the page shows a disabled banner. Currently NO code reads the rule, so\n"
        "the toggle has no effect yet.\n\n"
        "Module recap: upload ST_CD + proposed/share dates, identity from the\n"
        "store master, live MBQ/stock/SLOC/FR from ARS_GRID_MJ (summed per store),\n"
        "event-based date/remark history.\n\n"
        "Example (once wired): admin turns the rule OFF at 10:00 — a user opening\n"
        "/reports/upc-tracking sees 'Module disabled by admin' and an upload\n"
        "attempt is rejected; existing data stays untouched. Turning it back ON\n"
        "restores the module instantly (max 30s cache delay). Today, because the\n"
        "wiring is pending, both states behave identically — module always works."
    ),
    "SEC_SINGLE_LOGIN": (
        "Every login creates a session row (rbac_user_sessions) keyed by a\n"
        "unique id (jti) carried inside the user's tokens. On every API call\n"
        "the token is honoured only while its session row is active.\n\n"
        "This rule decides what happens at LOGIN time:\n"
        "  ACTIVE   → single-login: the new session deactivates the user's\n"
        "             other sessions; those devices get 'Session terminated'\n"
        "             on their next request and must log in again.\n"
        "  INACTIVE → multi-login (default): all sessions stay live.\n\n"
        "Example: user 'amits' is logged in on PC-1. SEC_SINGLE_LOGIN is ON.\n"
        "amits logs in on PC-2 → PC-1's session is revoked instantly; the next\n"
        "click on PC-1 shows 'signed in on another device'.\n\n"
        "Regardless of this rule, a superadmin can view and revoke any single\n"
        "session via GET /auth/sessions and DELETE /auth/sessions/{id}.\n"
        "Older tokens issued before 2026-07-31 carry no session id and stay\n"
        "valid until they expire (max 8h) — enforcement covers all logins\n"
        "made after the upgrade."
    ),
    "PERF_LISTING_SUMMARY_CACHE": (
        "1. A user opens Listing & Alloc. If this server worked out the summary\n"
        "   for the same data scope less than 15 s ago, that answer is shown.\n"
        "2. Otherwise the server reads a change marker for the summary's tables\n"
        "   (ARS_LISTING, ARS_LISTING_WORKING, ARS_ALLOC_WORKING,\n"
        "   ARS_ALLOC_RDC_SPLIT, ARS_MSA_GEN_ART, Master_ALC_INPUT_ST_MASTER and\n"
        "   the product master): SQL Server's last write time and row count per\n"
        "   table. It takes milliseconds.\n"
        "3. Marker unchanged and answer younger than 10 min → the saved answer.\n"
        "   Changed → the summary is recounted and saved with the new marker.\n"
        "4. Users who ask while it is being recounted wait for that one count.\n\n"
        "Example: 5 planners open the page at 09:00 after last night's approve.\n"
        "The first open counts (~40 s); the other 4 wait for it and get the\n"
        "same answer. Every open after that is instant, until a listing run\n"
        "writes the tables again. Each data scope (RLS stores / MAJ_CATs) has\n"
        "its own saved answer."
    ),
}

_cache: Dict[str, Dict[str, Any]] = {}
_cache_ts: float = 0.0
_CACHE_TTL = 30.0
_lock = threading.Lock()
_tables_ready = False


def ensure_tables(conn) -> None:
    """Create + seed the rules tables (idempotent, self-healing metadata)."""
    conn.execute(text(f"""
        IF OBJECT_ID('{TABLE}') IS NULL
        CREATE TABLE [{TABLE}] (
            id            INT IDENTITY PRIMARY KEY,
            module        NVARCHAR(50)   NOT NULL,
            rule_key      NVARCHAR(64)   NOT NULL UNIQUE,
            rule_name     NVARCHAR(200)  NOT NULL,
            description   NVARCHAR(MAX)  NULL,
            consequence   NVARCHAR(MAX)  NULL,
            value_type    NVARCHAR(20)   NOT NULL DEFAULT 'flag',
            rule_value    NVARCHAR(100)  NULL,
            default_value NVARCHAR(100)  NULL,
            value_min     FLOAT          NULL,
            value_max     FLOAT          NULL,
            choices       NVARCHAR(400)  NULL,
            is_wired      BIT            NOT NULL DEFAULT 0,
            is_active     BIT            NOT NULL DEFAULT 1,
            updated_by    NVARCHAR(128)  NULL,
            updated_at    DATETIME2      NOT NULL DEFAULT SYSDATETIME()
        )
    """))
    conn.execute(text(f"""
        IF OBJECT_ID('{LOG_TABLE}') IS NULL
        CREATE TABLE [{LOG_TABLE}] (
            id         INT IDENTITY PRIMARY KEY,
            rule_key   NVARCHAR(64)  NOT NULL,
            old_value  NVARCHAR(100) NULL,
            new_value  NVARCHAR(100) NULL,
            old_active BIT           NULL,
            new_active BIT           NULL,
            note       NVARCHAR(400) NULL,
            changed_by NVARCHAR(128) NULL,
            changed_at DATETIME2     NOT NULL DEFAULT SYSDATETIME(),
            INDEX IX_BRL_KEY (rule_key, changed_at DESC)
        )
    """))
    # Column migration — algorithm tab text (added 2026-07-31).
    conn.execute(text(f"""
        IF COL_LENGTH('{TABLE}', 'algorithm') IS NULL
            ALTER TABLE [{TABLE}] ADD [algorithm] NVARCHAR(MAX) NULL
    """))
    existing = {
        (r[0] or "").strip().upper()
        for r in conn.execute(text(f"SELECT rule_key FROM [{TABLE}]")).fetchall()
    }
    added = healed = 0
    for (module, key, name, desc, conseq, vtype, dval,
         vmin, vmax, choices, wired, active) in SEED:
        algo = ALGO.get(key)
        if key.upper() in existing:
            # [algorithm] is pure documentation (never user state) — heal it
            # on EVERY row regardless of ownership, so doc updates always land.
            conn.execute(text(f"""
                UPDATE [{TABLE}] SET [algorithm] = :alg
                WHERE rule_key = :k
                  AND ISNULL(CAST([algorithm] AS NVARCHAR(MAX)),'') <> ISNULL(:alg,'')
            """), {"k": key, "alg": algo})
            # Self-heal remaining METADATA on seed-owned rows only. IS_ACTIVE
            # and RULE_VALUE are user state — never touched here.
            res = conn.execute(text(f"""
                UPDATE [{TABLE}]
                SET module = :m, rule_name = :n, description = :d,
                    consequence = :c, value_type = :t, default_value = :dv,
                    value_min = :mn, value_max = :mx, choices = :ch,
                    is_wired = :w
                WHERE rule_key = :k
                  AND ISNULL(updated_by, 'seed') = 'seed'
                  AND (ISNULL(rule_name,'') <> :n OR ISNULL(description,'') <> ISNULL(:d,'')
                    OR ISNULL(consequence,'') <> ISNULL(:c,'') OR is_wired <> :w
                    OR ISNULL(default_value,'') <> ISNULL(:dv,'')
                    OR ISNULL(module,'') <> :m)
            """), {"m": module, "n": name, "d": desc, "c": conseq, "t": vtype,
                   "dv": dval, "mn": vmin, "mx": vmax, "ch": choices,
                   "w": wired, "k": key})
            healed += res.rowcount or 0
            continue
        conn.execute(text(f"""
            INSERT INTO [{TABLE}] (module, rule_key, rule_name, description,
                consequence, value_type, rule_value, default_value,
                value_min, value_max, choices, is_wired, is_active, updated_by,
                [algorithm])
            VALUES (:m, :k, :n, :d, :c, :t, :v, :dv, :mn, :mx, :ch, :w, :a, 'seed',
                    :alg)
        """), {"m": module, "k": key, "n": name, "d": desc, "c": conseq,
               "t": vtype, "v": dval, "dv": dval, "mn": vmin, "mx": vmax,
               "ch": choices, "w": wired, "a": active, "alg": algo})
        added += 1
    if added or healed:
        logger.info(f"[business-rules] seeded {added} new, healed {healed} entries")
    conn.commit()


def _load_all(force: bool = False) -> Dict[str, Dict[str, Any]]:
    """Load all rules into the module-level cache (TTL 30s)."""
    global _cache, _cache_ts, _tables_ready
    now = time.time()
    if not force and _cache and (now - _cache_ts) < _CACHE_TTL:
        return _cache
    with _lock:
        if not force and _cache and (time.time() - _cache_ts) < _CACHE_TTL:
            return _cache
        try:
            de = get_data_engine()
            with de.connect() as conn:
                if not _tables_ready:
                    ensure_tables(conn)
                    _tables_ready = True
                rows = conn.execute(text(f"""
                    SELECT rule_key, module, rule_name, description, consequence,
                           value_type, rule_value, default_value, value_min,
                           value_max, choices, is_wired, is_active,
                           updated_by, CONVERT(NVARCHAR(19), updated_at, 120),
                           [algorithm]
                    FROM [{TABLE}]
                """)).fetchall()
            _cache = {
                str(r[0]).upper(): {
                    "rule_key": r[0], "module": r[1], "rule_name": r[2],
                    "description": r[3], "consequence": r[4],
                    "value_type": r[5], "rule_value": r[6],
                    "default_value": r[7], "value_min": r[8],
                    "value_max": r[9], "choices": r[10],
                    "is_wired": bool(r[11]), "is_active": bool(r[12]),
                    "updated_by": r[13], "updated_at": r[14],
                    "algorithm": r[15],
                } for r in rows
            }
            _cache_ts = time.time()
        except Exception as e:
            # Never let the rules table take a run down — stale cache or
            # empty dict simply means every caller gets its default.
            logger.warning(f"[business-rules] load failed (defaults apply): {e}")
    return _cache


def invalidate_cache() -> None:
    global _cache_ts
    _cache_ts = 0.0


def rule_flag(key: str, default: bool = True) -> bool:
    """Flag-type rule: returns IS_ACTIVE; missing row → default."""
    r = _load_all().get(str(key).upper())
    if r is None:
        return default
    return bool(r["is_active"])


def rule_value(key: str, default: Any = None) -> Any:
    """Value-type rule: returns RULE_VALUE (bounds-clamped float when
    numeric) if the rule is ACTIVE; inactive/missing/blank → default."""
    r = _load_all().get(str(key).upper())
    if r is None or not r["is_active"]:
        return default
    v = r.get("rule_value")
    if v is None or str(v).strip() == "":
        return default
    if r.get("value_type") == "number":
        try:
            f = float(v)
            if r.get("value_min") is not None:
                f = max(f, float(r["value_min"]))
            if r.get("value_max") is not None:
                f = min(f, float(r["value_max"]))
            return f
        except Exception:
            return default
    return v


def list_rules() -> List[Dict[str, Any]]:
    rules = list(_load_all(force=True).values())
    rules.sort(key=lambda r: (r["module"], r["rule_key"]))
    return rules


def update_rule(key: str, *, value: Optional[str] = None,
                is_active: Optional[bool] = None, user: str = "system") -> Dict:
    de = get_data_engine()
    with de.connect() as conn:
        ensure_tables(conn)
        row = conn.execute(text(
            f"SELECT rule_value, is_active, value_type, value_min, value_max, choices "
            f"FROM [{TABLE}] WHERE rule_key = :k"), {"k": key}).fetchone()
        if not row:
            raise ValueError(f"unknown rule '{key}'")
        old_value, old_active = row[0], bool(row[1])
        new_value = old_value if value is None else str(value).strip()
        new_active = old_active if is_active is None else bool(is_active)
        if row[2] == "number" and value is not None:
            f = float(new_value)  # raises on junk → 400 upstream
            if row[3] is not None and f < float(row[3]):
                raise ValueError(f"value below minimum {row[3]}")
            if row[4] is not None and f > float(row[4]):
                raise ValueError(f"value above maximum {row[4]}")
        if row[2] == "choice" and value is not None:
            allowed = [c.strip() for c in (row[5] or "").split(",") if c.strip()]
            if allowed and new_value not in allowed:
                raise ValueError(f"value must be one of {allowed}")
        conn.execute(text(f"""
            UPDATE [{TABLE}]
            SET rule_value = :v, is_active = :a, updated_by = :u,
                updated_at = SYSDATETIME()
            WHERE rule_key = :k
        """), {"v": new_value, "a": new_active, "u": user, "k": key})
        conn.execute(text(f"""
            INSERT INTO [{LOG_TABLE}] (rule_key, old_value, new_value,
                old_active, new_active, changed_by)
            VALUES (:k, :ov, :nv, :oa, :na, :u)
        """), {"k": key, "ov": old_value, "nv": new_value,
               "oa": old_active, "na": new_active, "u": user})
        conn.commit()
    invalidate_cache()
    return {"rule_key": key, "rule_value": new_value, "is_active": new_active}


def rule_history(key: str, limit: int = 50) -> List[Dict]:
    de = get_data_engine()
    with de.connect() as conn:
        ensure_tables(conn)
        rows = conn.execute(text(f"""
            SELECT TOP (:lim) old_value, new_value, old_active, new_active,
                   note, changed_by, CONVERT(NVARCHAR(19), changed_at, 120)
            FROM [{LOG_TABLE}] WHERE rule_key = :k ORDER BY changed_at DESC
        """), {"k": key, "lim": limit}).fetchall()
    return [{"old_value": r[0], "new_value": r[1],
             "old_active": bool(r[2]) if r[2] is not None else None,
             "new_active": bool(r[3]) if r[3] is not None else None,
             "note": r[4], "changed_by": r[5], "changed_at": r[6]} for r in rows]
