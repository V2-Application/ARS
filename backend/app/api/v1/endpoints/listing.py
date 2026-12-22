"""
Listing Module — Build ARS_LISTING master table (Data Preparation)
Combines MSA gen-art data with grid stock data and store-RDC mapping.
Includes BOTH MSA-recommended gen-arts AND existing grid gen-arts.

RDC Modes:
  All       — all stores, all RDC options
  Own RDC   — stores tagged to selected RDC, unique options from that RDC only
  Cross RDC — take options FROM one RDC, send TO stores of another RDC

Endpoints:
  GET  /listing/config       — RDCs (from ST_MASTER), stores, MAJ_CATs, table status
  POST /listing/generate     — Build ARS_LISTING (MSA + grid unique options)
  GET  /listing/preview      — Preview with column filters & pagination
  GET  /listing/summary      — Summary stats
  GET  /listing/export       — Export to Excel
"""
import io
import json
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator
from typing import Any, Dict, Literal, Optional, List
from sqlalchemy import text
from loguru import logger

from app.core.ist_time import utc_iso
from app.database.session import get_data_engine
from app.security.dependencies import get_current_user, get_data_scope, RequireAccess, RequireRoles
from app.services.business_rules import rule_flag, rule_value
from app.services.fingerprint_cache import FingerprintCache, table_fingerprint
from app.services.rls_scope import UNLIMITED, Scope
from app.models.rbac import User
from app.utils.db_helpers import (
    run_sql, table_exists, get_columns, msa_expr, msa_col,
)
from app.services.alloc_pool import (
    NoPoolColumnsError, get_sloc_type_map, typed_sloc_cols,
    pool_stk_expr, pend_agg_sql, hold_agg_sql, fnl_q_eff_expr,
)
from app.services.listing_grid_req import (
    apply_grid_excess_req, grid_prefix, grid_spec,
)
from app.services.listing_growth import column_types, discover_grid_prefixes
from app.services.listing_working_calc import apply_defaults, load_grid_groups, working_select
from app.services.listing_opt_calc import (
    apply_grid_joins, grid_join_spec, opt_calc_alters, plan_opt_calc, run_opt_calc_single_pass,
)
from app.services import one_growth
from app.services import mix_lines, mix_factor
from app.services import listing_passes
from app.services import size_uplift as size_uplift_svc
from app.services import slot_fill as slot_fill_svc
from app.services.listing_mp_lookup import (
    MP_TABLE, MP_VIEW, SEG_TABLE, active_grid_hierarchies, apply_seg_from_lookup,
    build_mp_lookup, finish_mp_lookup, mp_needed_columns, mp_set_parts, preresolve,
    view_column_maps,
)

router = APIRouter(prefix="/listing", tags=["Listing"])

# Access: Listing page actions (app/security/access_pages/listing_alloc.py),
# ticked per role in Settings → Roles. SUPER_ADMIN always passes.
ACC_PAGE    = "PAGE_LISTING"
ACC_RUN     = RequireAccess(ACC_PAGE, "RUN")       # generate, retry, stop / cancel / kill a run
ACC_APPROVE = RequireAccess(ACC_PAGE, "APPROVE")   # approve / reject a parked run
ACC_EDIT    = RequireAccess(ACC_PAGE, "EDIT")      # save run settings without a run
ACC_DELETE  = RequireAccess(ACC_PAGE, "DELETE")    # delete a session, purge parked runs
ACC_EXPORT  = RequireAccess(ACC_PAGE, "EXPORT")    # Excel download


# Data scope (Settings › Row-Level Security): the read views below show only the
# user's stores / MAJ_CATs (`rls = Depends(get_data_scope)`). Engine runs and
# writes (generate, approve, …) work on the whole company and never use it.
def _scope_parts(rls: Optional[Scope], cols, alias: str = "") -> List[str]:
    """WHERE parts ("col IN (…)") limiting a table with these columns to the user's
    data scope: its store column (WERKS, else ST_CD) and MAJ_CAT. [] when unlimited
    or when the table has neither column (e.g. RDC-grain stock)."""
    rls = rls or UNLIMITED
    if rls.unlimited:
        return []
    up = {str(c).upper(): c for c in cols}
    pre = f"{alias}." if alias else ""
    out: List[str] = []
    st = up.get("WERKS") or up.get("ST_CD")
    for kw in ({"store_col": f"{pre}[{st}]"} if st else None,
               {"product_col": f"{pre}[{up['MAJ_CAT']}]"} if "MAJ_CAT" in up else None):
        frag = rls.sql(**kw) if kw else ""
        if frag:
            out.append(frag[len(" AND "):])
    return out


def _scope_and(rls: Optional[Scope], cols, alias: str = "") -> str:
    """_scope_parts as an ' AND …' suffix for an existing WHERE ('' when unlimited)."""
    return "".join(f" AND {p}" for p in _scope_parts(rls, cols, alias))

LISTING_TABLE = "ARS_LISTING"
FINAL_TABLE   = "ARS_LISTING_WORKING"
ALLOC_TABLE   = "ARS_ALLOC_WORKING"

# Columns to KEEP in the final table (identity + calculated outputs).
# Everything else (SLOC stock columns, Part 4 grid-prefix columns) is skipped.
_FINAL_KEEP_COLS = {
    "WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "GEN_ART_DESC",
    "STK_TTL", "IS_NEW", "OPT_TYPE",
    "ACS_D", "ALC_D", "AUTO_GEN_ART_SALE", "AGE",
    # One growth number (LST_ONE_GROWTH): master ACS_D and the GR used
    "ACS_D_BASE", "ACS_GR",
    # MIX factor on MIX lines (option slot plan Phase 2)
    "MIX_F",
    "LISTING", "I_ROD", "CLR_MIN", "CLR_MAX",
    "FOCUS_W_CAP", "FOCUS_WO_CAP",
    "RL_HOLD_QTY", "MSA_FNL_Q", "VAR_COUNT", "VAR_FNL_COUNT",
    # Fresh/GRT hold control (FS-04): UPC flag + segment for the FS-05/FS-06
    # suppression predicate
    "ST_STATUS", "SEG",
    "PER_OPT_SALE", "OPT_MBQ", "OPT_REQ", "OPT_MBQ_WH", "OPT_REQ_WH", "EXCESS_STK",
    # FS-10: I_ROD-aware requirement. Listed explicitly — the _REQ suffix
    # pattern below does NOT match a name ending in _ROD, and without it the
    # column never reaches the working table and both gates read NULL.
    "OPT_REQ_ROD",
    "ST_RANK", "MAX_DAILY_SALE",
    "FINAL_OPT_TYPE", "ALLOC_BATCH_ID", "ALLOC_TYPE",
    "OPT_TYPE_REASON", "FOCUS_FLAG", "CLR_CAP_MODE", "STR_BOOST_PCT",
    # MAJ_CAT-level store aggregates — used by the MBQ cap in Stage C
    "MJ_MBQ", "MJ_STK_TTL",
    # Hierarchy category values (primary-grid keys — needed by rule_engine
    # revalidation to deduct grid REQ at correct grain)
    "M_VND_CD", "RNG_SEG", "MACRO_MVGR", "MICRO_MVGR", "FAB",
}
# Pattern: columns ending with _REQ are always kept (MJ_REQ, RNG_SEG_REQ, etc.)
_FINAL_KEEP_SUFFIX = {"_REQ"}


# ── Models ───────────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    rdc_mode: str = "all"              # "own" | "cross" | "all"
    rdc_values: List[str] = []         # Own RDC: selected RDC(s)
    cross_from: List[str] = []         # Cross RDC: take options FROM these RDCs
    cross_to: List[str] = []           # Cross RDC: send TO stores of these RDCs
    # ── Central RDC Pool — read ONLY when rdc_mode == 'all'. Ignored
    # entirely by Own and Cross runs, which never reach the split pass.
    rdc_split_policy: str = "SINGLE_PREFERRED"   # SPLIT_ALWAYS | SINGLE_PREFERRED | SINGLE_STRICT
    rdc_max_split: int = 2                       # max source RDCs per SHIP line (BR-RDC-09)
    store_codes: List[str] = []        # selected stores (empty = all active)
    maj_cat_values: List[str] = []     # selected MAJ_CATs (empty = all)
    run_mode: str = "listing"          # "listing" | "full" (full = MSA+Grid+Listing)
    # MIX aggregation mode (Part 3.7, app/services/mix_lines.py):
    #   "st_maj_rng" = 1 line per (WERKS, MAJ_CAT, RNG_SEG) — DEFAULT (finer)
    #   "st_maj"     = 1 line per (WERKS, MAJ_CAT)          — coarser, rolls everything together
    #   "each"       = keep each MIX row as-is (only tag, no aggregation)
    # Honoured since 2026-12-04; before, st_maj_rng made the st_maj lines.
    mix_mode: str = "st_maj_rng"
    # MIX factor (MIX_F): pieces a MIX slot holds vs a normal option slot.
    # Default for categories without their own row in ARS_MIX_FACTOR. Stamped
    # on MIX lines; read from the slot counter (Phase 3) — no quantity uses it yet.
    mix_factor: float = mix_factor.DEFAULT
    # Slot counter (option slot plan Phase 3, services/slot_counter*.py). READ ONLY:
    # counts each wall's slots after Part 7 (steps 1-2) and after Part 8.5 (every
    # step + end) into ARS_OPT_SLOT_WALL / ARS_OPT_SLOT_LINE and SLOT_* columns.
    # Nothing it writes is read by allocation or the BDC. Off = today (no tables).
    slot_counter: bool = False
    slot_plan_basis: str = "category"   # category = MJ_OPT_CNT | grids = + Primary / Secondary grid plans
    slot_half_from: float = 0.0         # ½ slot from this share of ACS_D (0 = off; 0.4 suggested)
    slot_live_rule: str = "fill"        # fill = displays its pieces fill | irod = I_ROD slots
    slot_plan_zero: str = "skip"        # grids: a grid value with plan 0 → skip (no limit) | full (blocks)
    slot_option_growth: bool = False    # grids: plan × sec-cap growth matrix band of the value's CONT %
    # Configurable variables (editable from UI):
    stock_threshold_pct: float = 0.6   # OPT_TYPE: RL when STK >= X% of ACS_D (default 60%)
    excess_multiplier: float = 2.0     # EXCESS: STK > X × OPT_MBQ is excess (default 2×)
    hold_days: int = 0                 # OPT_MBQ_WH: extra days added to ALC_D for OPT_TYPE='TBL' only
    age_threshold: int = 15            # Articles with AGE < X use PER_OPT_SALE in OPT_MBQ
    req_weight: float = 0.4            # Store ranking: weight for requirement rank
    fill_weight: float = 0.6           # Store ranking: weight for fill rate rank
    # Secondary-grid dispatch cap (strict mode — only mode after 2026-06-16).
    # When True, the main-pass pre-gate enforces, per grid where
    # ARS_GRID_BUILDER.sec_cap_applicable=1:
    #   budget = max(0, MBQ_ORIG × sec_cap_pct% − STK_TTL); breach = block.
    # Per-grid % comes from ARS_GRID_BUILDER.sec_cap_pct (default 130 when
    # NULL). No high-demand override — strict binary semantics.
    apply_sec_cap_in_normal: bool = True
    default_acs_d: float = 18.0        # Default ACS_D when NULL/0 (used in OPT_TYPE fallback classification)
    min_size_count: int = 3            # Min sizes required for TBL listing (alternative to 60% ratio)
    # R07 size-coverage gate. Skip TBL when VAR_FNL_COUNT / VAR_COUNT < size_threshold
    # AND VAR_FNL_COUNT < min_size_count. Independent of stock_threshold_pct (which
    # only drives OPT_TYPE classification). Defaults 0.6 to preserve prior behavior
    # — until this was split, R07 silently reused stock_threshold_pct.
    size_threshold: float = 0.6
    # Size CONT% cap for TBL (R07_SIZE_CONT_LIVE, 2026-11-04), a share 0–1:
    # skip a new option whose sizes still in the warehouse at its turn cover
    # less than this share of the store's size plan for the MAJ_CAT (its own,
    # else CO); sizes the article lacks count as missing.
    # 0 = off. Independent of size_threshold (the size COUNT check). Starts at
    # 0.4 (user, 2026-11-10, after the A/B on 20261102_161227_345: 40 % cut
    # new-option pieces 15 % in the 18 most affected MAJ_CATs, 50 % cut 20 %).
    size_cont_threshold: float = 0.4
    # TBL size check — ONE at a time (user, 2026-11-10: "use one at a time").
    #   "CONT"  (default) Size CONT % only: size_cont_threshold. The count
    #           checks are off everywhere (listing TBL_SIZE_LT_60, Stage A
    #           R07_VAR_RATIO_TBL, live R07_SIZE_RATIO_LIVE).
    #   "COUNT" the size count checks only, as before the cap (Stock % / Size
    #           Cov % / Min sizes); the cap is off.
    # The other check's numbers stay saved for switching back but are unused.
    tbl_size_check: str = "CONT"
    # FS-10 / BR-16 — I_ROD-aware demand gate. False (default) = legacy
    # single-round test: an option is eligible only when OPT_MBQ_WH − STK_TTL
    # >= 1. True = test the full I_ROD entitlement (OPT_REQ_ROD), so an option
    # stocked for one round but short of its I_ROD rounds still enters the
    # waterfall and receives the later rounds. Drives BOTH gates (listing
    # Part 6.6 NO_DEMAND and engine Stage A R05_REQ_POS) — they must never
    # disagree, or Part 7 silently drops rows on ELIG_FLAG.
    use_irod_eligibility: bool = False
    # PRI_CT% >= 100 gate (R06 + revalidation SKIP_PRI_BROKEN). TBL always enforces.
    # When False, the opt_type is allowed in even if primary grid coverage is < 100%
    # (and the boosted MBQ-cap path is activated instead). Default False — matches
    # the frontend toggle's default state so missing-field requests don't silently
    # flip behavior to strict-gate.
    pri_ct_check_rl: bool = False
    pri_ct_check_tbc: bool = False
    # Per-OPT_TYPE MJ_REQ downward cap. SUM(SHIP_QTY) for each OPT_TYPE per
    # (WERKS, MAJ_CAT) is clamped to cap_pct% × MJ_REQ. 100 = hard ceiling at
    # MAJ_CAT requirement; 0 = cap disabled. Defaults 100/100/100 ensure no
    # over-allocation vs MJ_REQ out of the box. Independent of MBQ caps above —
    # MBQ caps trim against MJ_MBQ, these trim against MJ_REQ (= MJ_MBQ − MJ_STK_TTL).
    rl_mj_req_cap_pct:  float = 100.0
    tbc_mj_req_cap_pct: float = 100.0
    tbl_mj_req_cap_pct: float = 100.0
    # Per-OPT_TYPE MBQ caps (Decision 4-B). Anchored to MJ_MBQ_ORIG, NOT the
    # post-growth MJ_MBQ_REV — so unchecking the "Use Default 100% (MBQ)" box
    # surfaces independent ceilings for RL / TBC / TBL on the *original* budget.
    # Defaults 100 = no cap (engine's _stage_c_apply_mbq_cap treats 0 as
    # disabled and ≥100 as headroom; we use 100 = no over-ship vs original MBQ).
    rl_mbq_cap_pct:  float = 100.0
    tbc_mbq_cap_pct: float = 100.0
    tbl_mbq_cap_pct: float = 100.0
    # Per-OPT_TYPE dispatch mode when an OPT's total_need exceeds its
    # per-WERKS MBQ budget (the live `werks_cap` from _live_mbq_budget).
    #   SCALED   — proportional round-then-shave; OPT ships partial up to
    #              werks_cap. Recovers the units that the legacy floor-per-
    #              size truncation silently lost when scale was just under 1.
    #   COMPLETE — all-or-skip. Skip the entire OPT, leave werks_cap intact
    #              for the next OPT in the band. Cleaner rod-completion at
    #              the cost of possibly stranding budget when every OPT in
    #              band exceeds the remaining cap.
    # Per-OPT engine settings.
    rl_dispatch_mode:  str = "COMPLETE"
    tbc_dispatch_mode: str = "COMPLETE"
    # MAJ_CAT need check (2026-11-12, user: "if option need <= 2x left maj_cat
    # need left than allow else skip"). What the MAJ_CAT need left is compared
    # with in listing R09, store-broken, the MAJ_CAT PRI check and the TBL gate:
    #   "DISPLAY"  (default, as before) half the option's display ACS_D
    #              (TBL gate: half its OPT_MBQ)
    #   "OPT_NEED" half the option's own need for its next shipment
    mj_need_basis: str = "DISPLAY"
    # Size uplift (option slot plan Phase 4, services/size_uplift.py). Off = today.
    # On: ONE pass after allocation's TBL step lifts a design whose sizes cover
    # 40-99 % of the store's size plan to the band's "lift to" share (40→60,
    # 60→80, 80→100 by default; per-category rows in ARS_SIZE_UPLIFT_BAND), in
    # the sizes it has, from warehouse pieces nobody else gets, within the
    # category need left, sec-cap and pack size. Max factor: never more than
    # share × it (1.5: 40 % → 60 %).
    size_uplift: bool = False
    size_uplift_types: str = "TBL"                       # ticks: any of RL, TBC, TBL
    size_uplift_bands: str = size_uplift_svc.DEFAULT_BANDS_TEXT
    size_uplift_max_factor: float = size_uplift_svc.DEFAULT_MAX_FACTOR
    # Open-slot fill (option slot plan point 6, services/slot_fill.py). Off = today.
    # On: allocation is unchanged while the category need is left; when the need
    # is used up but the wall (store × MAJ_CAT) still has OPEN slots (counted with
    # the Slot counter settings above), ONE pass after the TBL step sends one
    # display round per open slot to the next-ranked TBL designs the need stopped
    # (TBL_MJ_REQ_GATE_FAIL / MBQ_CAP_TBL / store-broken), from warehouse pieces
    # nobody else gets. Pieces per design ≤ max × ACS_D (0 = one full round); grid
    # checks (range-segment need + sec-cap, all but the MAJ_CAT grid) on by default.
    slot_fill: bool = False
    slot_fill_max_x: float = slot_fill_svc.DEFAULT_MAX_X
    slot_fill_grid_checks: bool = True

    @field_validator("slot_fill_max_x")
    @classmethod
    def _sf_max(cls, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return slot_fill_svc.DEFAULT_MAX_X
        return 0.0 if v <= 0 else min(max(v, 1.0), 5.0)

    @field_validator("size_uplift_types")
    @classmethod
    def _su_types(cls, v):
        ts = {t.strip().upper() for t in str(v or "").replace(";", ",").split(",")}
        ts = [t for t in size_uplift_svc.TYPES if t in ts]
        return ",".join(ts) or "TBL"

    @field_validator("size_uplift_bands")
    @classmethod
    def _su_bands(cls, v):
        b = size_uplift_svc.parse_bands_text(v)
        if not b:
            raise ValueError("size uplift bands: give rows like 0.4-0.6,0.6-0.8,0.8-1 (from share - lift to)")
        return size_uplift_svc.bands_text(b)

    @field_validator("size_uplift_max_factor")
    @classmethod
    def _su_max(cls, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return size_uplift_svc.DEFAULT_MAX_FACTOR
        return min(max(v, 1.0), 3.0)

    @field_validator("mix_factor")
    @classmethod
    def _valid_mix_factor(cls, v):
        return mix_factor.validate(v)

    @field_validator("slot_plan_basis")
    @classmethod
    def _slot_basis(cls, v):
        v = str(v or "category").strip().lower()
        return v if v in ("category", "grids") else "category"

    @field_validator("slot_live_rule")
    @classmethod
    def _slot_live(cls, v):
        v = str(v or "fill").strip().lower()
        return v if v in ("fill", "irod") else "fill"

    @field_validator("slot_plan_zero")
    @classmethod
    def _slot_zero(cls, v):
        v = str(v or "skip").strip().lower()
        return v if v in ("skip", "full") else "skip"

    @field_validator("slot_half_from")
    @classmethod
    def _slot_half(cls, v):
        try:
            v = float(v or 0)
        except (TypeError, ValueError):
            return 0.0
        return v if 0 < v < 1 else 0.0

    @field_validator("mj_need_basis")
    @classmethod
    def _mj_need_basis(cls, v):
        from app.services.rule_engine_new import mj_need_basis_of
        return mj_need_basis_of(v)

    @field_validator("rl_dispatch_mode", "tbc_dispatch_mode")
    @classmethod
    def _force_complete_dispatch(cls, v):
        # SCALED dispatch is DISABLED (2026-07-17). The round-then-shave path
        # produced a contradictory OVERSHOOT+SCALE double-stamp when it ran as
        # an unguarded fall-through after a COMPLETE-mode overshoot admit (see
        # rule_engine_per_opt.py). COMPLETE is now the ONLY supported RL/TBC
        # dispatch mode. Coerce any incoming value — stale saved setting,
        # direct-API caller, or legacy UI — to COMPLETE so SCALED can never
        # take effect regardless of what the client sends.
        return "COMPLETE"

    @field_validator("rdc_split_policy")
    @classmethod
    def _valid_split_policy(cls, v):
        """Reject an unknown sourcing policy rather than silently defaulting.
        A typo here would otherwise pick a different warehouse for real stock."""
        allowed = {"SPLIT_ALWAYS", "SINGLE_PREFERRED", "SINGLE_STRICT"}
        s = str(v or "").strip().upper()
        if s not in allowed:
            raise ValueError(
                f"rdc_split_policy must be one of {sorted(allowed)}, got {v!r}"
            )
        return s

    @field_validator("rdc_max_split")
    @classmethod
    def _valid_max_split(cls, v):
        """BR-RDC-09. 1 is equivalent to SINGLE_STRICT; the upper bound is a
        sanity fence, not a live-warehouse count (that clamp is UI-side).

        0 is REJECTED rather than coerced: `int(v or 2)` would silently turn
        it into 2, and a caller asking for zero source warehouses deserves an
        error rather than a guess. (A missing field takes the default before
        this runs; an explicit null fails the `int` type first.)"""
        n = int(v)
        if not 1 <= n <= 6:
            raise ValueError(f"rdc_max_split must be between 1 and 6, got {v!r}")
        return n

    # MJ_MBQ growth headroom (Allocation Gate).  100 = strict (waterfall stops
    # at the MAJ_CAT target, current default).  >100 scales MJ_MBQ to a
    # SIBLING column MJ_MBQ_REV — the original MJ_MBQ is preserved untouched —
    # and MJ_REQ_REV is re-derived as MAX(0, MJ_MBQ_REV − MJ_STK_TTL).  When
    # >100, MJ_REQ is then promoted to MJ_REQ_REV so every downstream engine
    # consumer (revalidate, OPT_MJ_REQ gate, store-broken pre-band, post-
    # waterfall MJ_REQ_REM recompute) reads the scaled ceiling with no math
    # change.  Original MJ_REQ value is kept in MJ_REQ_ORIG for audit.
    mj_req_growth_pct: float = 100.0
    # Allocation mode: 'per_opt' is the ONLY supported engine (2026-07-10
    # removal — see docs/REMOVAL_PLAN_PER_OPT_ONLY.md). The field is kept so
    # old scripts/replays fail LOUDLY: /generate hard-400s on any other value
    # instead of silently running a renamed engine. Dispatch goes through
    # rule_engine_pandas.run_listing_and_allocation_pandas (orchestration:
    # worker pool, writer queue, table loads, Stage D, write-back), whose
    # band is hard-pinned to rule_engine_per_opt._run_band_per_opt.
    allocation_mode:  str = "per_opt"
    parallel_workers: int = 8        # worker pool size for the per_opt run
    # Per-run override for the single-writer-queue path. None → use .env default
    # (settings.USE_WRITER_QUEUE). True/False → force on/off for this run only.
    use_writer_queue: Optional[bool] = None
    # Source tables:
    msa_table: str = "ARS_MSA_GEN_ART"
    grid_table: str = "ARS_GRID_MJ_GEN_ART"
    st_master_table: str = "Master_ALC_INPUT_ST_MASTER"
    ssn_values: List[str] = []  # restrict run to MAJ_CATs whose articles belong to selected seasons
    opt_types: List[str] = ["RL", "TBC", "TBL"]  # which OPT_TYPEs the waterfall runs (subset to skip types)
    # Parking mode. False (default) = single-parked: a new run is blocked
    # while a parked session is awaiting approve/reject. True = multi-parked:
    # the pending-parked guard is bypassed so several parked snapshots can
    # coexist and be reviewed independently from the Parked Runs page.
    allow_multi_parked: bool = False
    # CONT fallback for SZ_APPLICABLE='N' MAJ_CATs (see rule_engine_new
    # _stage_b_fill_cont docstring). ALWAYS fills so Σ CONT = 1 per OPT —
    # size-agnostic categories never leave 100% unallocated. Applied after
    # the Site → CO ladder. SZ_APPLICABLE='Y' MAJ_CATs are untouched.
    #   'P4_UNIFORM' — CONT = 1 / COUNT(DISTINCT SZ) per OPT (default)
    #   'P3_FNL_Q'   — CONT = FNL_Q / SUM(FNL_Q) per OPT
    #   'STRICT'     — deprecated (still handled backend-side for API back-
    #                  compat); UI no longer exposes this
    cont_fallback_mode: str = "P4_UNIFORM"
    # ── Fresh/GRT typed pool + selective hold control ────────────────────
    # (FSD_FRESH_GRT_HOLD_CONTROL FS-02/FS-03/FS-05/FS-06)
    # alloc_type is REQUIRED — no default, 422 when missing/invalid (E-02).
    # Every run allocates from exactly one warehouse pool; SLOC → pool
    # membership lives in ARS_SLOC_SETTINGS (FS-01). Stage A/B recomputes
    #   FNL_Q_EFF = max(min(Σ SLOC-cols(type) − PEND_T − HOLD_T, FNL_Q), 0)
    alloc_type: Literal["FRESH", "GRT"]
    # Hold-suppression toggles (per_opt / pandas modes only — IM-3 guard):
    #   skip_hold_upc      — True  = UPC stores get no TBL warehouse hold
    #   apply_hold_seg_app — False = APP options get no TBL warehouse hold
    #   apply_hold_seg_gm  — False = GM options get no TBL warehouse hold
    # Suppressed rows are budgeted like RL/TBC from the start (FS-05):
    # OPT_MBQ_WH = OPT_MBQ, and OPT_REQ_WH follows automatically.
    skip_hold_upc: bool = False
    apply_hold_seg_app: bool = True
    apply_hold_seg_gm: bool = True
    # ── Run dates (information-only, 2026-07-18) ─────────────────────────
    # Pure metadata stamped onto every allocation output row — they do NOT
    # enter any stock/MSA/allocation math. Carried WORKING → PARKED →
    # HISTORY by the column-introspection copy in parked_history.py.
    #   stock_consider_dt — MANDATORY. The business date the stock figures
    #                       reflect (UI defaults it to D-1 / yesterday).
    #   picking_dt        — MANDATORY (2026-07-18). Planned warehouse
    #                       picking/dispatch date. UI leaves it BLANK by
    #                       default so the user must consciously pick a date
    #                       per requirement — there is no sensible default.
    # Both are ISO 'YYYY-MM-DD' strings; neither may be empty.
    stock_consider_dt: str
    picking_dt: str

    @field_validator("stock_consider_dt", "picking_dt")
    @classmethod
    def _require_run_date(cls, v, info):
        from datetime import date as _date
        field = info.field_name
        s = (str(v).strip() if v is not None else "")
        if not s:
            raise ValueError(f"{field} is required (YYYY-MM-DD)")
        try:
            _date.fromisoformat(s)
        except ValueError:
            raise ValueError(
                f"{field} must be a valid YYYY-MM-DD date, got {v!r}"
            )
        return s


# ── Helpers — delegating to shared db_helpers ───────────────────────────────

_run = run_sql
_table_exists = table_exists
_get_columns = get_columns
_msa_expr = msa_expr
_msa_col = msa_col


def _safe_order(cols, table):
    """
    Build ORDER BY that only references columns that exist in the table.

    For working / alloc: ST_RANK -> MAJ_CAT -> OPT_TYPE (RL→TBC→TBL) ->
    OPT_PRIORITY_RANK -> WERKS. ST_RANK is the per-MAJ_CAT priority rank
    of the store, so leading with it surfaces the top-priority stores
    first across categories. WERKS is a late tie-breaker.
    """
    cu = {c.upper() for c in cols}
    if table in ("working", "alloc"):
        parts = []
        if "ST_RANK" in cu:
            parts.append("ISNULL([ST_RANK], 999999) ASC")
        if "MAJ_CAT" in cu:
            parts.append("[MAJ_CAT]")
        if "OPT_TYPE" in cu:
            parts.append(
                "CASE [OPT_TYPE] WHEN 'RL' THEN 1 WHEN 'TBC' THEN 2 "
                "WHEN 'TBL' THEN 3 ELSE 4 END"
            )
        if "OPT_PRIORITY_RANK" in cu:
            parts.append("ISNULL([OPT_PRIORITY_RANK], 999999) ASC")
        for c in ["WERKS", "GEN_ART_NUMBER", "CLR"]:
            if c in cu:
                parts.append(f"[{c}]")
        if table == "alloc" and "SZ" in cu:
            parts.append("[SZ]")
        return ", ".join(parts) if parts else "1"
    else:
        parts = []
        for c in ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]:
            if c in cu:
                parts.append(f"[{c}]")
        return ", ".join(parts) if parts else "1"


def _build_filter_where(filters_json, valid_cols, existing_where_parts=None):
    """Parse column filters JSON and build WHERE clauses."""
    where = list(existing_where_parts or [])
    params = {}
    if not filters_json:
        return where, params
    try:
        filters = json.loads(filters_json)
    except Exception:
        return where, params
    for col, val in filters.items():
        if col in valid_cols and val:
            safe_key = col.replace(" ", "_").replace("-", "_")
            where.append(f"CAST([{col}] AS NVARCHAR(MAX)) LIKE :f_{safe_key}")
            params[f"f_{safe_key}"] = f"%{val}%"
    return where, params


# ── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/config")
def get_config(current_user: User = Depends(get_current_user)):
    """Return available RDCs (from ST_MASTER), stores, MAJ_CATs, and table status."""
    de = get_data_engine()
    result = {"rdcs": [], "stores": [], "maj_cats": [], "store_count": 0,
              "msa_gen_art_rows": 0, "grid_gen_art_rows": 0,
              "listing_rows": 0, "listing_exists": False}

    with de.connect() as conn:
        if _table_exists(conn, "Master_ALC_INPUT_ST_MASTER"):
            st_cols = _get_columns(conn, "Master_ALC_INPUT_ST_MASTER")
            st_rdc_col = None
            for candidate in ["RDC", "WAREHOUSE", "HUB", "WH_CD"]:
                if candidate in st_cols:
                    st_rdc_col = candidate
                    break

            has_listing_col = "LISTING" in st_cols
            listing_filter = ""
            if has_listing_col:
                listing_filter = " WHERE ISNULL(CAST([LISTING] AS NVARCHAR(10)), '1') NOT IN ('0', 'N', 'n')"

            if st_rdc_col:
                rdcs = conn.execute(text(
                    f"SELECT DISTINCT [{st_rdc_col}] FROM [Master_ALC_INPUT_ST_MASTER] "
                    f"WHERE [{st_rdc_col}] IS NOT NULL ORDER BY [{st_rdc_col}]"
                )).fetchall()
                result["rdcs"] = [str(r[0]).strip() for r in rdcs if r[0]]

            result["store_count"] = conn.execute(text(
                f"SELECT COUNT(DISTINCT [ST_CD]) FROM [Master_ALC_INPUT_ST_MASTER]{listing_filter}"
            )).scalar()

            stores = conn.execute(text(
                f"SELECT DISTINCT [ST_CD] FROM [Master_ALC_INPUT_ST_MASTER]{listing_filter} ORDER BY [ST_CD]"
            )).fetchall()
            result["stores"] = [str(r[0]).strip() for r in stores if r[0]]

            # Store code → name map so the UI can show "HB05 — GUWAHATI"
            if "ST_NM" in st_cols:
                name_rows = conn.execute(text(
                    f"SELECT DISTINCT [ST_CD], [ST_NM] FROM [Master_ALC_INPUT_ST_MASTER]{listing_filter}"
                )).fetchall()
                result["store_name_map"] = {
                    str(r[0]).strip(): str(r[1]).strip() for r in name_rows if r[0] and r[1]
                }

            # Store code → HUB map so the UI can search/bulk-select by hub
            # (store_rdc_map below covers the same for RDC)
            if "HUB" in st_cols:
                hub_rows = conn.execute(text(
                    f"SELECT DISTINCT [ST_CD], [HUB] FROM [Master_ALC_INPUT_ST_MASTER]{listing_filter}"
                )).fetchall()
                result["store_hub_map"] = {
                    str(r[0]).strip(): str(r[1]).strip() for r in hub_rows if r[0] and r[1]
                }

            # Store → RDC mapping (for auto RDC detection in frontend)
            if st_rdc_col:
                store_rdc_rows = conn.execute(text(
                    f"SELECT DISTINCT [ST_CD], [{st_rdc_col}] FROM [Master_ALC_INPUT_ST_MASTER]{listing_filter}"
                )).fetchall()
                result["store_rdc_map"] = {str(r[0]).strip(): str(r[1]).strip() for r in store_rdc_rows if r[0] and r[1]}

        if _table_exists(conn, "ARS_MSA_GEN_ART"):
            result["msa_gen_art_rows"] = conn.execute(text(
                "SELECT COUNT(*) FROM [ARS_MSA_GEN_ART]"
            )).scalar()
            maj_cats = conn.execute(text(
                "SELECT DISTINCT [MAJ_CAT] FROM [ARS_MSA_GEN_ART] "
                "WHERE [MAJ_CAT] IS NOT NULL ORDER BY [MAJ_CAT]"
            )).fetchall()
            result["maj_cats"] = [str(r[0]).strip() for r in maj_cats if r[0]]

            # MAJ_CAT → SEG/DIV/SUB_DIV/SSN map so the UI can search and
            # bulk-select MAJ_CATs by hierarchy level (all four are
            # single-valued per MAJ_CAT in ARS_MSA_GEN_ART; MAX() collapses
            # the group cleanly).
            attr_rows = conn.execute(text(
                "SELECT [MAJ_CAT], MAX([SEG]), MAX([DIV]), MAX([SUB_DIV]), MAX([SSN]) "
                "FROM [ARS_MSA_GEN_ART] WHERE [MAJ_CAT] IS NOT NULL GROUP BY [MAJ_CAT]"
            )).fetchall()
            result["maj_cat_attr_map"] = {
                str(r[0]).strip(): {
                    "seg":     str(r[1]).strip() if r[1] else None,
                    "div":     str(r[2]).strip() if r[2] else None,
                    "sub_div": str(r[3]).strip() if r[3] else None,
                    "ssn":     str(r[4]).strip() if r[4] else None,
                }
                for r in attr_rows if r[0]
            }

        if _table_exists(conn, "ARS_GRID_MJ_GEN_ART"):
            result["grid_gen_art_rows"] = conn.execute(text(
                "SELECT COUNT(*) FROM [ARS_GRID_MJ_GEN_ART]"
            )).scalar()

        if _table_exists(conn, LISTING_TABLE):
            result["listing_exists"] = True
            result["listing_rows"] = conn.execute(text(
                f"SELECT COUNT(*) FROM [{LISTING_TABLE}]"
            )).scalar()

        # Load saved listing variables from AppSettings
        result["settings"] = _load_listing_settings(conn)

        # ── Parking mode: the business rule is authoritative ─────────────
        # ALC_MULTI_PARKED became the source of truth on 2026-07-31, and
        # /generate reads it (rule_flag at ~line 677) with the AppSettings
        # key only as a fallback when the rules table is unreachable. But
        # the cockpit kept reading the AppSettings copy, and the two write
        # paths do not both maintain it: PUT /listing/parking-mode mirrors
        # into AppSettings, while Settings -> Business Rules calls
        # business_rules.update_rule, which does not.
        #
        # Toggling the rule ON therefore left `listing.allow_multi_parked`
        # stale at 'false', and ListingPage computed
        #     parkedBlocks = parkedRuns.length > 0 && !allowMultiParked
        # disabling Generate for a run the SERVER would have accepted
        # (observed 2026-10-05: rule active, key 'false', button greyed).
        #
        # Overriding here rather than at the UI keeps one source of truth
        # for every consumer of /listing/config, and leaves the AppSettings
        # key readable for the legacy Settings -> Application toggle.
        try:
            result["settings"]["allow_multi_parked"] = (
                "true" if rule_flag(
                    'ALC_MULTI_PARKED',
                    str(result["settings"].get("allow_multi_parked", "false")
                        ).strip().lower() in ("true", "1", "yes"),
                ) else "false"
            )
        except Exception as _e:
            # Rules table unreachable — keep the AppSettings value, which is
            # exactly the fallback /generate uses.
            logger.warning(f"[config] parking-mode rule read failed: {_e}")

        # Distinct seasons for SSN filter
        try:
            ssn_rows = conn.execute(text(
                "SELECT DISTINCT [SSN] FROM [vw_master_product] WITH (NOLOCK) "
                "WHERE [SSN] IS NOT NULL ORDER BY [SSN]"
            )).scalars().all()
            result["ssns"] = [str(r).strip() for r in ssn_rows if r]
        except Exception:
            result["ssns"] = []

        # ── Central RDC Pool — what the cockpit needs to render honestly ──
        # The UI must be able to say, BEFORE Generate, whether `All RDCs`
        # will club or behave as today. Without this the screen would show a
        # sourcing panel for a feature that is switched off (§B8.3).
        try:
            _untagged = conn.execute(text(
                "SELECT COUNT(DISTINCT [ST_CD]) FROM [Master_ALC_INPUT_ST_MASTER] "
                "WHERE [RDC] IS NULL OR LTRIM(RTRIM([RDC])) IN ('', 'ALL')"
            )).scalar() or 0
        except Exception:
            _untagged = 0
        result["rdc_pool"] = {
            "split_policy": rule_value('ALC_RDC_SPLIT_POLICY', 'SINGLE_PREFERRED'),
            "priority": rule_value('ALC_RDC_PRIORITY', None),
            "max_split": int(float(rule_value('ALC_RDC_MAX_SPLIT', 2) or 2)),
            "hold_split_allowed": bool(rule_flag('ALC_RDC_HOLD_SPLIT', False)),
            "untagged_store_count": int(_untagged),
        }

    return {"success": True, "data": result}


# ── Listing Settings (persisted in AppSettings table) ──────────────────────

_SETTING_DEFAULTS = {
    "stock_threshold_pct": "0.6",
    "excess_multiplier": "2.0",
    "hold_days": "0",
    "age_threshold": "15",
    "mix_mode": "st_maj_rng",
    "mix_factor": str(mix_factor.DEFAULT),
    "slot_counter": "false",
    "slot_plan_basis": "category",
    "slot_half_from": "0",
    "slot_live_rule": "fill",
    "slot_plan_zero": "skip",
    "slot_option_growth": "false",
    "rdc_mode": "all",
    "run_mode": "listing",
    "req_weight": "0.4",
    "fill_weight": "0.6",
    "apply_sec_cap_in_normal": "true",
    "default_acs_d": "18",
    "min_size_count": "3",
    "size_threshold": "0.6",
    "size_cont_threshold": "0.4",
    "tbl_size_check": "CONT",
    "pri_ct_check_rl": "false",
    "pri_ct_check_tbc": "false",
    "rl_mj_req_cap_pct": "100.0",
    "tbc_mj_req_cap_pct": "100.0",
    "tbl_mj_req_cap_pct": "100.0",
    "rl_mbq_cap_pct": "100.0",
    "tbc_mbq_cap_pct": "100.0",
    "tbl_mbq_cap_pct": "100.0",
    "rl_dispatch_mode":  "COMPLETE",
    "tbc_dispatch_mode": "COMPLETE",
    "mj_need_basis": "DISPLAY",
    "size_uplift": "false",
    "size_uplift_types": "TBL",
    "size_uplift_bands": size_uplift_svc.DEFAULT_BANDS_TEXT,
    "size_uplift_max_factor": str(size_uplift_svc.DEFAULT_MAX_FACTOR),
    "slot_fill": "false",
    "slot_fill_max_x": str(slot_fill_svc.DEFAULT_MAX_X),
    "slot_fill_grid_checks": "true",
    "mj_req_growth_pct": "100.0",
    "allow_multi_parked": "false",
    "cont_fallback_mode": "P4_UNIFORM",  # P4_UNIFORM (default) | P3_FNL_Q
    # Fresh/GRT hold control (FS-03). alloc_type persists the last-used pool
    # for display only — the UI still forces an explicit choice per run.
    "alloc_type": "",
    "skip_hold_upc": "false",
    "apply_hold_seg_app": "true",
    "apply_hold_seg_gm": "true",
}
_SETTING_PREFIX = "listing."


def _size_cont_share(v) -> float:
    """Size CONT% cap as the engine's share 0–1: blank / bad → 0 (off); a value
    above 1 is read as a percent (50 → 0.5); clamped to 0–1."""
    try:
        x = float(v or 0)
    except (TypeError, ValueError):
        return 0.0
    if x != x or x <= 0:          # NaN or off
        return 0.0
    if x > 1:
        x = x / 100.0
    return min(x, 1.0)


SIZE_CHECK_MODES = ("CONT", "COUNT")


def _size_check_mode(v, default: str = "CONT") -> str:
    """'CONT' or 'COUNT'; blank / unknown → default."""
    m = str(v or "").strip().upper()
    return m if m in SIZE_CHECK_MODES else default


def _size_checks(mode, size_threshold, min_size_count, size_cont_threshold) -> dict:
    """The run's TBL size check — one at a time (user, 2026-11-10).

    CONT  → only the Size CONT % check: size_threshold / min_size_count 0 (the
            engine's count checks off) and no listing TBL_SIZE_LT_60 gate.
    COUNT → only the size count checks, as before the cap; cap 0 (off).
    Returns size_threshold, min_size_count, size_cont_threshold (engine
    values), listing_gate (Part 6.6 TBL_SIZE_LT_60 on/off) and mode.
    """
    if _size_check_mode(mode) == "CONT":
        return {"mode": "CONT", "size_threshold": 0.0, "min_size_count": 0,
                "size_cont_threshold": _size_cont_share(size_cont_threshold), "listing_gate": False}
    try:
        thr = max(float(size_threshold or 0), 0.0)
    except (TypeError, ValueError):
        thr = 0.0
    try:
        mn = max(int(float(min_size_count or 0)), 0)
    except (TypeError, ValueError):
        mn = 0
    return {"mode": "COUNT", "size_threshold": thr, "min_size_count": mn,
            "size_cont_threshold": 0.0, "listing_gate": True}


def _req_size_checks(req) -> dict:
    return _size_checks(getattr(req, "tbl_size_check", "CONT"), req.size_threshold,
                        req.min_size_count, req.size_cont_threshold)


def _load_listing_settings(conn) -> dict:
    """Load listing_* keys from AppSettings, return as dict with defaults."""
    settings = dict(_SETTING_DEFAULTS)
    if not table_exists(conn, "AppSettings"):
        return settings
    rows = conn.execute(text(
        "SELECT setting_key, setting_value FROM AppSettings WHERE setting_key LIKE :pfx"
    ), {"pfx": f"{_SETTING_PREFIX}%"}).fetchall()
    for key, val in rows:
        short = key.replace(_SETTING_PREFIX, "", 1)
        if short in settings:
            settings[short] = val
    return settings


def _save_listing_settings(conn, settings: dict):
    """Upsert listing_* keys into AppSettings."""
    if not table_exists(conn, "AppSettings"):
        return
    for key, val in settings.items():
        if key not in _SETTING_DEFAULTS:
            continue
        full_key = f"{_SETTING_PREFIX}{key}"
        existing = conn.execute(text(
            "SELECT COUNT(*) FROM AppSettings WHERE setting_key = :k"
        ), {"k": full_key}).scalar()
        if existing:
            conn.execute(text(
                "UPDATE AppSettings SET setting_value = :v, updated_at = GETDATE() WHERE setting_key = :k"
            ), {"k": full_key, "v": str(val)})
        else:
            conn.execute(text(
                "INSERT INTO AppSettings (setting_key, setting_value, updated_at) VALUES (:k, :v, GETDATE())"
            ), {"k": full_key, "v": str(val)})
    conn.commit()


@router.post("/settings")
def save_listing_settings(body: dict, current_user: User = Depends(ACC_EDIT)):
    """Save listing variables to AppSettings for persistence."""
    de = get_data_engine()
    with de.connect() as conn:
        _save_listing_settings(conn, body)
    return {"success": True, "data": body}


# ── MIX factor per category (option slot plan Phase 2) ───────────────────────
# The page's MIX factor (run setting listing.mix_factor, default 1.2) is used
# for every MAJ_CAT without its own row here. Stamped on MIX lines as MIX_F;
# read from the slot counter (Phase 3) — no quantity uses it yet.

class MixFactorRow(BaseModel):
    MAJ_CAT: str
    MIX_FACTOR: float
    REMARKS: Optional[str] = None


def _mix_factor_categories(conn) -> List[str]:
    if not table_exists(conn, "ARS_CALC_ST_MAJ_CAT"):
        return []
    return [str(r[0]).strip() for r in conn.execute(text(
        "SELECT DISTINCT LTRIM(RTRIM([MAJ_CAT])) FROM [ARS_CALC_ST_MAJ_CAT] WITH (NOLOCK) "
        "WHERE [MAJ_CAT] IS NOT NULL AND LTRIM(RTRIM([MAJ_CAT])) <> '' ORDER BY 1"
    )).fetchall()]


@router.get("/mix-factor")
def get_mix_factor(current_user: User = Depends(get_current_user)):
    """Page default + the categories with their own MIX factor."""
    de = get_data_engine()
    with de.connect() as conn:
        default = _load_listing_settings(conn).get("mix_factor", str(mix_factor.DEFAULT))
        try:
            default = mix_factor.validate(default)
        except ValueError:
            default = mix_factor.DEFAULT
        return {"success": True, "data": {
            "default": default, "min": mix_factor.MIN, "max": mix_factor.MAX,
            "rows": mix_factor.rows(conn),
            "categories": _mix_factor_categories(conn),
        }}


@router.put("/mix-factor")
def put_mix_factor(body: MixFactorRow, current_user: User = Depends(ACC_EDIT)):
    """Add or change one category's MIX factor (logged in ARS_MIX_FACTOR_LOG)."""
    de = get_data_engine()
    with de.connect() as conn:
        try:
            cat = mix_factor.clean_cat(body.MAJ_CAT)
            cats = _mix_factor_categories(conn)
            if cats and cat not in cats:
                raise ValueError(f"{cat} is not a MAJ_CAT in ARS_CALC_ST_MAJ_CAT")
            res = mix_factor.upsert(conn, cat, body.MIX_FACTOR, current_user.username, body.REMARKS)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"[mix-factor] {current_user.username} {res['action']} {cat}: {res['old']} → {res['new']}")
    return {"success": True, "data": {"MAJ_CAT": cat, **res}}


@router.delete("/mix-factor/{maj_cat}")
def delete_mix_factor(maj_cat: str, current_user: User = Depends(ACC_EDIT)):
    """Remove a category's own value — it then uses the page MIX factor."""
    de = get_data_engine()
    with de.connect() as conn:
        try:
            old = mix_factor.delete(conn, maj_cat, current_user.username)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if old is None:
        raise HTTPException(status_code=404, detail=f"{maj_cat} has no own MIX factor")
    logger.info(f"[mix-factor] {current_user.username} DELETE {maj_cat} (was {old})")
    return {"success": True, "data": {"MAJ_CAT": maj_cat.strip(), "old": old}}


@router.get("/mix-factor/log")
def get_mix_factor_log(maj_cat: Optional[str] = None, limit: int = 500,
                       current_user: User = Depends(get_current_user)):
    """Change history of the category MIX factors, newest first (times IST)."""
    de = get_data_engine()
    with de.connect() as conn:
        return {"success": True, "data": mix_factor.log_rows(conn, maj_cat, limit)}


# ── Size uplift bands per category (option slot plan Phase 4) ────────────────
# The page's bands (run setting listing.size_uplift_bands, default 40→60,
# 60→80, 80→100) are used for every MAJ_CAT without its own rows here.

class SizeUpliftCatRow(BaseModel):
    MAJ_CAT: str
    BANDS: str                       # '0.4-0.6,0.6-0.8,0.8-1' or '40-60,60-80,80-100'
    REMARKS: Optional[str] = None


@router.get("/size-uplift")
def get_size_uplift(current_user: User = Depends(get_current_user)):
    """Page settings + the categories with their own band rows."""
    de = get_data_engine()
    with de.connect() as conn:
        s = _load_listing_settings(conn)
        return {"success": True, "data": {
            "on": str(s.get("size_uplift", "false")).lower() == "true",
            "types": s.get("size_uplift_types", "TBL"),
            "bands": size_uplift_svc.bands_text(
                size_uplift_svc.parse_bands_text(s.get("size_uplift_bands"))
                or size_uplift_svc.DEFAULT_BANDS),
            "max_factor": s.get("size_uplift_max_factor", str(size_uplift_svc.DEFAULT_MAX_FACTOR)),
            "rows": size_uplift_svc.cat_rows(conn),
            "categories": _mix_factor_categories(conn),
        }}


@router.put("/size-uplift")
def put_size_uplift(body: SizeUpliftCatRow, current_user: User = Depends(ACC_EDIT)):
    """Add or replace one category's band rows (logged in ARS_SIZE_UPLIFT_BAND_LOG)."""
    de = get_data_engine()
    with de.connect() as conn:
        try:
            cat = size_uplift_svc.clean_cat(body.MAJ_CAT)
            cats = _mix_factor_categories(conn)
            if cats and cat not in cats:
                raise ValueError(f"{cat} is not a MAJ_CAT in ARS_CALC_ST_MAJ_CAT")
            res = size_uplift_svc.upsert_cat(conn, cat, body.BANDS, current_user.username, body.REMARKS)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"[size-uplift] {current_user.username} {res['action']} {cat}: {res['old']} → {res['new']}")
    return {"success": True, "data": {"MAJ_CAT": cat, **res}}


@router.delete("/size-uplift/{maj_cat}")
def delete_size_uplift(maj_cat: str, current_user: User = Depends(ACC_EDIT)):
    """Remove a category's own band rows — it then uses the page bands."""
    de = get_data_engine()
    with de.connect() as conn:
        try:
            old = size_uplift_svc.delete_cat(conn, maj_cat, current_user.username)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if old is None:
        raise HTTPException(status_code=404, detail=f"{maj_cat} has no own size uplift bands")
    logger.info(f"[size-uplift] {current_user.username} DELETE {maj_cat} (was {old})")
    return {"success": True, "data": {"MAJ_CAT": maj_cat.strip(), "old": old}}


@router.get("/size-uplift/log")
def get_size_uplift_log(maj_cat: Optional[str] = None, limit: int = 500,
                        current_user: User = Depends(get_current_user)):
    """Change history of the category bands, newest first (times IST)."""
    de = get_data_engine()
    with de.connect() as conn:
        return {"success": True, "data": size_uplift_svc.log_rows(conn, maj_cat, limit)}


# ── Parking mode (admin-only) ────────────────────────────────────────────────
# The Single/Multiple parking toggle was moved out of ListingPage into the
# Settings page (Application tab).  Only SUPER_ADMIN / ADMIN can flip it;
# regular users see the effective value in /listing/config but can't change
# it.  Persisted under the same AppSettings key (`listing.allow_multi_parked`)
# so the existing /generate guard at line ~405 keeps working unchanged — it
# now reads the persisted setting rather than the request payload field.

@router.get("/parking-mode")
def get_parking_mode(current_user: User = Depends(get_current_user)):
    """Return the active parking-mode setting.  Any authenticated user can read.
    `allow_multi_parked = True` → multi-parked (new runs stack alongside
    pending parked sessions).  False → single-parked (block new runs while a
    session is awaiting review).
    Source of truth since 2026-07-31 = business rule ALC_MULTI_PARKED
    (Settings → Business Rules); this endpoint reflects it so the legacy
    Settings → Application toggle stays in sync."""
    return {"success": True,
            "data": {"allow_multi_parked": rule_flag('ALC_MULTI_PARKED', False)}}


@router.put("/parking-mode")
def set_parking_mode(
    body: dict,
    current_user: User = Depends(RequireRoles(["ADMIN", "SUPER_ADMIN"])),
):
    """Admin-only: set the parking-mode setting.  Body: `{"allow_multi_parked": bool}`.
    Writes the business rule ALC_MULTI_PARKED (single source of truth) and
    mirrors into the legacy AppSettings key for back-compat readers."""
    raw = body.get("allow_multi_parked")
    if raw is None:
        raise HTTPException(status_code=400, detail="allow_multi_parked required")
    val = bool(raw) if isinstance(raw, bool) else \
          str(raw).lower() in ("true", "1", "yes", "on")
    from app.services.business_rules import update_rule as _br_update
    _br_update('ALC_MULTI_PARKED', is_active=val,
               user=getattr(current_user, "username", None) or "admin")
    de = get_data_engine()
    with de.connect() as conn:
        _save_listing_settings(conn, {"allow_multi_parked": str(val).lower()})
    logger.info(
        f"[parking-mode] changed by {current_user.username} → "
        f"allow_multi_parked={val} (business rule ALC_MULTI_PARKED)"
    )
    return {"success": True, "data": {"allow_multi_parked": val}}


@router.post("/generate")
def generate_listing(req: GenerateRequest, current_user: User = Depends(ACC_RUN)):
    """Build ARS_LISTING = Grid data + MSA missing options.

    run_mode: "listing" = generate listing only, "full" = MSA calc → Grid build → Listing

    Runs ASYNCHRONOUSLY: a background thread does the actual work; this
    endpoint returns within milliseconds so reverse proxies (Cloudflare's
    100s edge timeout in particular) never see a hung connection. The UI
    follows progress via:
      - GET /listing/sessions/{session_id}      (overall status)
      - GET /listing/alloc-progress?batch_id=…  (per-MAJ_CAT, parallel modes)
    """
    import threading

    from app.services.listing_sessions import (
        make_session_id, start_session,
    )
    from app.services import parked_history

    # Refuse a second concurrent run — listing tables (ARS_ALLOC_WORKING in
    # particular) are dropped+recreated each run, so two overlapping calls
    # can race on DDL and corrupt each other's snapshot.
    if parked_history.has_running_session():
        raise HTTPException(
            409,
            "Another listing run is already in progress. Wait for it to finish "
            "or kill it from the Sessions page before starting a new one."
        )

    # Enforce one-parked-at-a-time: block new runs while a session is
    # awaiting approve/reject. Running a new listing would overwrite
    # ARS_ALLOC_WORKING and ARS_LISTING_WORKING, making the parked
    # snapshot unrecoverable.
    # allow_multi_parked=True opts out of this guard so users can stack
    # several parked snapshots for side-by-side review.
    #
    # Source of truth = AppSettings (`listing.allow_multi_parked`), managed
    # by admins from Settings → Application.  The request-payload field is
    # kept for backwards compatibility but ignored here — non-admins can't
    # smuggle in `allow_multi_parked=true` via a hand-crafted call.
    de = get_data_engine()
    # Grid Hierarchy dated changes due today (start / old value back) land
    # before this run reads ARS_GRID_HIERARCHY — the 5-minute job may not
    # have ticked since midnight. Best effort; never blocks the run.
    try:
        from app.services.grid_hierarchy_report import run_due_periods
        run_due_periods(de)
    except Exception as _gh_e:
        logger.warning(f"[generate] Grid Hierarchy periods not applied first: {_gh_e}")
    try:                                            # CONT% Plan dated changes due today, same reason
        from app.services.cont_plan import run_due_periods as _cont_due
        _cont_due(de)
    except Exception as _cp_e:
        logger.warning(f"[generate] CONT% plan periods not applied first: {_cp_e}")
    try:
        with de.connect() as _pc:
            _persisted = _load_listing_settings(_pc).get("allow_multi_parked", "false")
        _legacy_mp = str(_persisted).lower() in ("true", "1", "yes")
    except Exception as _e:
        logger.warning(f"[generate] failed to read persisted parking mode: {_e}")
        _legacy_mp = False
    # Business rule ALC_MULTI_PARKED is the source of truth (2026-07-31);
    # the legacy AppSettings value only serves as the fallback default if
    # the rules table is unreachable / the row is missing.
    _allow_mp = rule_flag('ALC_MULTI_PARKED', _legacy_mp)
    # ── R10 — central pooling removes the isolation multi-parking relied on ─
    # Stock is only reserved at Approve. Under `Own` two simultaneous parked
    # runs draw from DIFFERENT warehouse pools, so they cannot promise the
    # same pieces — the isolation is accidental but real. Clubbing destroys
    # it: both runs see one pool and both can allocate the same stock.
    # Refuse the combination rather than allow a silent over-allocation.
    if _allow_mp and str(req.rdc_mode).strip().lower() == 'all':
        _allow_mp = False
        req.allow_multi_parked = False
        logger.warning(
            "[generate] ALC_MULTI_PARKED suppressed — an All RDCs run clubs the "
            "warehouses, so two parked runs would draw the same stock (R10)"
        )
    # Reflect the persisted value back onto the request so downstream
    # consumers (audit log, persisted-settings rewrite at line ~585) see
    # the authoritative value.
    req.allow_multi_parked = _allow_mp
    # Admin bypass: ADMIN / SUPER_ADMIN can already flip Parking Mode in
    # Settings → Application, so the "ask an admin" 409 message is hostile
    # when an admin hits the guard themselves.  Skip the guard for them and
    # log the bypass so the audit trail records who overrode it.
    _user_roles = set(getattr(current_user, "role_codes", []) or [])
    _is_admin_bypass = bool(_user_roles.intersection({"ADMIN", "SUPER_ADMIN"}))
    if not _allow_mp and parked_history.has_pending_parked():
        if _is_admin_bypass:
            logger.warning(
                f"[generate] parked-session guard bypassed by admin "
                f"{getattr(current_user, 'username', None)} "
                f"(role_codes={sorted(_user_roles)}) — a parked session is "
                f"awaiting review but the run was admitted anyway."
            )
        else:
            raise HTTPException(
                409,
                "A parked session is awaiting review. Please approve or reject it "
                "from the Parked Runs page before generating a new one. If you "
                "need to stack multiple parked snapshots, ask an admin to switch "
                "Parking Mode to 'Multiple' under Settings → Application."
            )

    # ── Engine guard — per_opt is the only allocation engine ────────────
    # pandas/sequential were removed 2026-07-10 (identical inputs produced
    # divergent allocations — see docs/REMOVAL_PLAN_PER_OPT_ONLY.md). Reject
    # loudly instead of accept-and-ignore so old scripts/replays fail fast.
    # This also subsumes the former IM-3 guard: the hold-suppression toggles
    # (skip_hold_upc / apply_hold_seg_app / apply_hold_seg_gm) are fully
    # supported by per_opt, so no per-mode toggle rejection is needed.
    _req_mode = (req.allocation_mode or "").strip().lower()
    if _req_mode != "per_opt":
        raise HTTPException(
            400,
            f"allocation_mode '{req.allocation_mode}' was removed 2026-07-10 "
            f"— only 'per_opt' is supported"
        )
    # E-01: the MSA must expose at least one SLOC pivot column of the
    # requested pool type — otherwise the run would allocate from an empty
    # pool. Missing MSA table is left to the impl's own 400.
    try:
        with de.connect() as _pool_conn:
            if table_exists(_pool_conn, req.msa_table):
                typed_sloc_cols(
                    _pool_conn, req.msa_table, req.alloc_type,
                    get_sloc_type_map(_pool_conn),
                )
    except NoPoolColumnsError:
        raise HTTPException(
            400,
            f"MSA contains no {req.alloc_type} SLOC columns. Regenerate MSA "
            f"including {req.alloc_type} SLOCs (see ARS_SLOC_SETTINGS)."
        )
    except HTTPException:
        raise
    except Exception as _pool_err:
        logger.warning(f"[generate] E-01 pool-column pre-check failed: {_pool_err}")

    session_id = make_session_id()
    user_name  = getattr(current_user, "username", None)
    req_dict   = req.dict() if hasattr(req, "dict") else dict(req.__dict__)
    mode       = "per_opt"  # only engine — guarded above with a hard 400
    # batch_id == session_id so the UI can poll /alloc-progress with the
    # same id it gets back here, and the queue table rows line up with the
    # session row.
    alloc_batch_id = session_id

    # Insert the RUNNING row + attach the per-session loguru sink BEFORE
    # the thread starts so the very first log line ('=== SESSION START …')
    # lands in the file and the UI can show the session immediately.
    start_session(session_id, user_name, req_dict)

    # Fire the actual work in a daemon thread. SQLAlchemy connections are
    # thread-safe (each thread checks out its own from the pool), so this
    # is safe. The thread terminates naturally when the work finishes.
    threading.Thread(
        target=_run_generate_in_thread,
        args=(req_dict, user_name, session_id, alloc_batch_id),
        daemon=True,
        name=f"listing-gen-{session_id}",
    ).start()

    # Return immediately — UI takes over via polling.
    return {
        "success": True,
        "message": (f"Listing generation started in background "
                    f"(mode={mode}, session={session_id}). "
                    f"Watch the progress panel below."),
        "data": {
            "session_id":      session_id,
            "alloc_batch_id":  alloc_batch_id,
            "allocation_mode": mode,
            "parallel_workers": req_dict.get("parallel_workers"),
            "status":          "RUNNING",
        },
    }


def _run_generate_in_thread(req_dict: dict, user_name, session_id: str,
                              alloc_batch_id: Optional[str]):
    """
    Background-thread entry point. Reconstructs GenerateRequest from the
    dict (FastAPI request objects can't cross thread boundaries safely)
    and runs the existing _generate_listing_impl, then closes the session.
    """
    from app.services.listing_sessions import end_session
    summary: dict = {}
    try:
        with logger.contextualize(session_id=session_id):
            try:
                # Rebuild the Pydantic model from the dict snapshot so the
                # impl sees req.* the same way as before.
                req = GenerateRequest(**req_dict)
                _generate_listing_impl(
                    req,
                    current_user=None,           # not used inside the impl
                    session_id=session_id,
                    summary=summary,
                    preset_batch_id=alloc_batch_id,
                )
            except Exception as e:
                summary["error"] = str(e)
                logger.exception(f"[generate] background thread failed: {e}")
    finally:
        # If the run errored out and we'd reserved a batch_id, mark any
        # PENDING/IN_PROGRESS rows for it as FAILED. Otherwise the queue
        # leaks an orphan and /listing/active-job keeps reporting it as
        # running forever.
        if summary.get("error") and alloc_batch_id:
            try:
                from app.services.alloc_queue import QUEUE_TABLE
                de = get_data_engine()
                with de.connect() as conn:
                    conn.execute(text(f"""
                        UPDATE {QUEUE_TABLE}
                           SET STATUS       = 'FAILED',
                               COMPLETED_AT = GETDATE(),
                               ERROR_MSG    = LEFT(ISNULL(ERROR_MSG, '') +
                                                   ' [generate-thread aborted]', 2000)
                         WHERE BATCH_ID = :b
                           AND STATUS IN ('PENDING','IN_PROGRESS')
                    """), {"b": alloc_batch_id})
                    conn.commit()
            except Exception:
                logger.warning("[generate] cleanup of orphan queue rows failed",
                               exc_info=True)
        try:
            end_session(
                session_id,
                "FAILED" if summary.get("error") else "SUCCESS",
                summary,
            )
        except Exception:
            pass
        # Reports › MSA vs Alloc review is built when the run is approved
        # (approve_parked_run); a parked run is generated from that page.
        # Drop any cancel-event / SPID registry entries we accumulated.
        try:
            from app.services import alloc_cancellation as ac
            ac.cleanup(alloc_batch_id or session_id)
        except Exception:
            pass


def _generate_listing_impl(req: GenerateRequest, current_user, session_id: str,
                            summary: dict, preset_batch_id: Optional[str] = None):
    """Original /generate body — unchanged behaviour, just hoisted into a
    helper so the public endpoint can wrap it with session capture.

    preset_batch_id: if set, parallel orchestrators reuse this id (so it
    matches the session_id returned to the UI). Sequential mode ignores it.
    """
    from app.services import parked_history

    start = time.time()
    de = get_data_engine()

    # ── RDC Scope decides, and nothing else ───────────────────────────────
    # `All RDCs` means club the warehouses. `Own` and `Cross` mean per-RDC
    # pools. One control, one meaning — the cockpit's RDC Scope selection IS
    # the switch. There is deliberately no second, hidden toggle: a planner
    # who picks All RDCs must get All RDCs.
    #
    # Resolved ONCE here and passed down as an argument rather than re-read
    # per site, so every Part of the run sees the same answer.
    _CENTRAL_POOL = str(req.rdc_mode).strip().lower() == "all"
    logger.info(
        f"[rdc] scope={req.rdc_mode} -> "
        + (f"CLUBBED across all RDCs; split policy={req.rdc_split_policy}, "
           f"max_split={req.rdc_max_split}" if _CENTRAL_POOL
           else "per-RDC pools")
    )

    # Snapshot which tracked tables existed before the run started, so the
    # post-run sweep can label each one CREATED vs. RECREATED/TRUNCATED.
    pre_existence = parked_history.capture_pre_existence()

    # Cancel-check helper. Stage A/B can run for many minutes; without these
    # checkpoints the thread keeps grinding even after kill_session sets the
    # cancel event. We probe between heavy stages so the worst case is one
    # in-flight statement (which kill_session will KILL on the SPID anyway).
    # NOTE: do NOT alias this module to `ac` — several `with de.connect() as ac:`
    # blocks later in this function would shadow it and break _check_cancel.
    from app.services import alloc_cancellation as _cancel_svc
    _cancel_key = preset_batch_id or session_id

    def _check_cancel(stage: str = "") -> None:
        # Robust check: in-memory event OR DB session STATUS='CANCELLED'.
        # The DB fallback survives cleanup() of the in-memory event and
        # works for ProcessPool subprocesses that can't see the parent's
        # _CANCEL_EVENTS dict at all.
        cancelled = _cancel_svc.is_cancelled_anywhere(_cancel_key) \
            if _cancel_key else False
        # Always also probe the session row directly (covers the case
        # where the cancel arrived via /sessions/{sid}/kill before any
        # batch_id was minted).
        if not cancelled and session_id:
            cancelled = _cancel_svc.is_session_cancelled(session_id)
        if cancelled:
            logger.warning(f"[generate] cancel detected at stage={stage} — aborting")
            raise InterruptedError(f"cancelled by user (stage={stage})")

    # Auto-save current variables to DB for next session.
    # Was previously wrapped in `except: pass` — that swallowed save failures
    # and made toggle changes appear to "not stick" between sessions. Now logs
    # the error so the failure is visible in API logs.
    try:
        with de.connect() as sc:
            _save_listing_settings(sc, {
                "stock_threshold_pct": str(req.stock_threshold_pct),
                "excess_multiplier": str(req.excess_multiplier),
                "hold_days": str(req.hold_days),
                "age_threshold": str(req.age_threshold),
                "mix_mode": req.mix_mode,
                "mix_factor": str(req.mix_factor),
                "slot_counter": str(req.slot_counter).lower(),
                "slot_plan_basis": str(req.slot_plan_basis),
                "slot_half_from": str(req.slot_half_from),
                "slot_live_rule": str(req.slot_live_rule),
                "slot_plan_zero": str(req.slot_plan_zero),
                "slot_option_growth": str(req.slot_option_growth).lower(),
                "rdc_mode": req.rdc_mode,
                "run_mode": req.run_mode,
                "req_weight": str(req.req_weight),
                "fill_weight": str(req.fill_weight),
                "apply_sec_cap_in_normal": str(req.apply_sec_cap_in_normal).lower(),
                "default_acs_d": str(req.default_acs_d),
                "min_size_count": str(req.min_size_count),
                "size_threshold": str(req.size_threshold),
                "size_cont_threshold": str(req.size_cont_threshold),
                "tbl_size_check": _size_check_mode(req.tbl_size_check),
                "pri_ct_check_rl": str(req.pri_ct_check_rl).lower(),
                "pri_ct_check_tbc": str(req.pri_ct_check_tbc).lower(),
                "rl_mj_req_cap_pct": str(req.rl_mj_req_cap_pct),
                "tbc_mj_req_cap_pct": str(req.tbc_mj_req_cap_pct),
                "tbl_mj_req_cap_pct": str(req.tbl_mj_req_cap_pct),
                "rl_mbq_cap_pct":  str(req.rl_mbq_cap_pct),
                "tbc_mbq_cap_pct": str(req.tbc_mbq_cap_pct),
                "tbl_mbq_cap_pct": str(req.tbl_mbq_cap_pct),
                "rl_dispatch_mode":  str(req.rl_dispatch_mode),
                "tbc_dispatch_mode": str(req.tbc_dispatch_mode),
                "mj_need_basis": str(req.mj_need_basis),
                "size_uplift": str(req.size_uplift).lower(),
                "size_uplift_types": str(req.size_uplift_types),
                "size_uplift_bands": str(req.size_uplift_bands),
                "size_uplift_max_factor": str(req.size_uplift_max_factor),
                "slot_fill": str(req.slot_fill).lower(),
                "slot_fill_max_x": str(req.slot_fill_max_x),
                "slot_fill_grid_checks": str(req.slot_fill_grid_checks).lower(),
                "mj_req_growth_pct": str(req.mj_req_growth_pct),
                "allow_multi_parked": str(req.allow_multi_parked).lower(),
                "cont_fallback_mode": str(req.cont_fallback_mode).upper(),
                "alloc_type": str(req.alloc_type),
                "skip_hold_upc": str(req.skip_hold_upc).lower(),
                "apply_hold_seg_app": str(req.apply_hold_seg_app).lower(),
                "apply_hold_seg_gm": str(req.apply_hold_seg_gm).lower(),
            })
    except Exception as e:
        logger.error(f"[generate] failed to persist listing settings: {e}")

    # One growth number (business rule LST_ONE_GROWTH, default OFF = today):
    # read ONCE per run so Part 3.5, Part 3.7, Part 4b and the audit row all
    # use the same value even if the rule is switched while the run is going.
    _one_growth = one_growth.is_on()
    logger.info(f"[generate] one growth number (LST_ONE_GROWTH): {'ON' if _one_growth else 'off'}")

    # Listing speed Part F (2026-12-14, app/services/listing_passes.py), read
    # ONCE per run so every Part sees the same answer. Both seeded inactive:
    # OFF runs today's SQL, statement for statement.
    #   LST_FEWER_PASSES  Parts 3.5 – 3.6 in one UPDATE + one count read
    #   LST_LISTING_CX    option key as the CLUSTERED index of ARS_LISTING
    #                     (Part 2.5) + UPDATE STATISTICS before Part 4
    _fewer_passes = rule_flag(listing_passes.RULE_FEWER_PASSES, False)
    _listing_cx = rule_flag(listing_passes.RULE_LISTING_CX, False)
    logger.info(f"[generate] listing speed: {listing_passes.RULE_FEWER_PASSES}="
                f"{'ON' if _fewer_passes else 'off'}, {listing_passes.RULE_LISTING_CX}="
                f"{'ON' if _listing_cx else 'off'}")

    # MIX factor (option slot plan Phase 2): category values read ONCE, so
    # the audit rows and the Part 3.7 MIX_F stamp agree. Read-only.
    try:
        with de.connect() as _mfc:
            _mix_f_cats = mix_factor.load(_mfc)
    except Exception as _mfe:
        _mix_f_cats = {}
        logger.warning(f"[generate] {mix_factor.TABLE} unreadable ({str(_mfe)[:150]}) — page MIX factor only")
    logger.info(f"[generate] MIX factor {req.mix_factor} (+{len(_mix_f_cats)} category values)")

    # Size uplift (option slot plan Phase 4): settings + category bands read
    # ONCE, so the audit rows and the engine pass agree. Off → None (no pass).
    _su_cfg = None
    _su_cat_bands: dict = {}
    if req.size_uplift:
        try:
            with de.connect() as _suc:
                _su_cat_bands = size_uplift_svc.load_cat_bands(_suc)
        except Exception as _sue:
            logger.warning(f"[generate] {size_uplift_svc.TABLE} unreadable ({str(_sue)[:150]}) — page bands only")
        _su_cfg = size_uplift_svc.norm_settings(
            True, req.size_uplift_types, size_uplift_svc.parse_bands_text(req.size_uplift_bands),
            _su_cat_bands, req.size_uplift_max_factor)
    logger.info(f"[generate] size uplift: "
                + (size_uplift_svc.settings_json(_su_cfg) if _su_cfg else "off"))

    # Open-slot fill (option slot plan point 6): built ONCE with the Slot counter
    # settings, so the engine counts walls exactly as the board. Off → None.
    _sf_cfg = None
    if req.slot_fill:
        from app.services import slot_counter_run as _scr
        _sf_cfg = slot_fill_svc.norm_settings(
            True, req.slot_fill_max_x, req.slot_fill_grid_checks,
            _scr.settings_from(req, req.mix_factor).__dict__,
            mix_lines.normalise_mode(req.mix_mode)[0], _mix_f_cats)
    logger.info(f"[generate] open-slot fill: "
                + (slot_fill_svc.settings_json(_sf_cfg) if _sf_cfg else "off"))

    # ── Audit log: per-run snapshot of every input parameter ───────────
    # ARS_RUN_PARAMS_AUDIT — one row per param per run.  Lets reviewers
    # answer "what % / I_ROD / hold-days / cap did we use last week?" in
    # a single query, and trace param drift across days without grep'ing
    # logs.  Idempotent: CREATE IF NOT EXISTS + bulk insert.
    try:
        _run_uid = session_id or preset_batch_id or f"run-{int(time.time()*1000)}"
        # Sec-cap growth matrix — snapshot BEFORE the run so the audit row
        # reflects exactly the matrix each engine will see. Best-effort:
        # audit never blocks the run, so any load failure stamps '{}'.
        try:
            from app.services.sec_cap_growth_matrix import (
                load_matrix as _load_growth_matrix,
                snapshot_matrix as _snapshot_growth_matrix,
            )
            _gm_enabled, _gm_bands = _load_growth_matrix(de)
            _growth_matrix_snapshot = json.dumps(
                _snapshot_growth_matrix(_gm_enabled, _gm_bands)
            )
        except Exception as _gm_err:
            logger.warning(f"[audit] growth matrix snapshot skipped: {_gm_err}")
            _growth_matrix_snapshot = "{}"
            _gm_enabled = False  # so the sec_cap_mode row below never NameErrors
            _gm_bands = []

        # ── Grid config + matrix snapshot (extra audit rows) ───────────────
        # Capture the grid configuration that was in force during this run
        # (ARS_GRID_BUILDER) so reviewers can diff grid state across runs and
        # trend grid metrics. One readable, diffable row per grid + numeric
        # summary rows. Best-effort — never blocks a run.
        _extra_rows: List[tuple] = []
        try:
            with de.connect() as _gc:
                _grid_rows_db = _gc.execute(text(
                    "SELECT grid_name, status, grid_group, sec_cap_applicable, "
                    "sec_cap_pct, weightage, use_for_opt_sale "
                    "FROM [ARS_GRID_BUILDER] ORDER BY seq, grid_name"
                )).fetchall()
            _n_active = 0
            _capping_names: List[str] = []
            for _gname, _gstatus, _ggroup, _gseccap, _gcap_pct, _gwt, _gopt in _grid_rows_db:
                _gname = str(_gname)
                _is_active  = str(_gstatus or "").strip().lower() == "active"
                _is_capping = bool(_gseccap)
                if _is_active:
                    _n_active += 1
                if _is_capping:
                    _capping_names.append(_gname)
                _parts = [str(_gstatus or "—"), str(_ggroup or "—"),
                          f"capping {'ON' if _is_capping else 'off'}"]
                if _is_capping and _gcap_pct is not None:
                    _parts.append(f"cap {float(_gcap_pct):g}%")
                if _gwt is not None:
                    _parts.append(f"wt {float(_gwt):g}")
                if _gopt:
                    _parts.append("opt_sale")
                _extra_rows.append(("GRIDS", _gname, " · ".join(_parts)))
                if _is_capping and _gcap_pct is not None:
                    # numeric per-capping-grid cap% — trendable
                    _extra_rows.append(("GRIDS", f"cap_pct::{_gname}", f"{float(_gcap_pct):g}"))
            _extra_rows.append(("GRIDS", "active_grid_count",  str(_n_active)))
            _extra_rows.append(("GRIDS", "capping_grid_count", str(len(_capping_names))))
            _extra_rows.append(("GRIDS", "capping_grids",      ",".join(_capping_names)))
        except Exception as _grid_err:
            logger.warning(f"[audit] grid config snapshot skipped: {_grid_err}")
        # Matrix band values as a readable row (the full JSON is stamped below).
        try:
            if _gm_bands:
                _band_strs = []
                for _lo, _hi, _g in _gm_bands:
                    _rng = (f"{float(_lo):g}-{float(_hi):g}" if _hi is not None
                            else f"{float(_lo):g}+")
                    _band_strs.append(f"{_rng}→{float(_g):g}%")
                _extra_rows.append(("SEC_CAP", "matrix_bands", "; ".join(_band_strs)))
        except Exception as _mb_err:
            logger.warning(f"[audit] matrix band rows skipped: {_mb_err}")

        _audit_rows = [
            # LISTING params
            ("LISTING",    "stock_threshold_pct",   str(req.stock_threshold_pct)),
            ("LISTING",    "excess_multiplier",     str(req.excess_multiplier)),
            ("LISTING",    "hold_days",             str(req.hold_days)),
            ("LISTING",    "age_threshold",         str(req.age_threshold)),
            ("LISTING",    "default_acs_d",         str(req.default_acs_d)),
            ("LISTING",    "min_size_count",        str(req.min_size_count)),
            ("LISTING",    "size_threshold",        str(req.size_threshold)),
            ("LISTING",    "size_cont_threshold",   str(req.size_cont_threshold)),
            ("LISTING",    "tbl_size_check",        _size_check_mode(req.tbl_size_check)),
            ("LISTING",    "mix_mode",              str(req.mix_mode)),
            ("LISTING",    "mix_factor",            str(req.mix_factor)),
            # Slot counter (option slot plan Phase 3) — report only
            ("SLOTS",      "slot_counter",          "on" if req.slot_counter else "off"),
            ("SLOTS",      "slot_plan_basis",       str(req.slot_plan_basis)),
            ("SLOTS",      "slot_half_from",        str(req.slot_half_from)),
            ("SLOTS",      "slot_live_rule",        str(req.slot_live_rule)),
            ("SLOTS",      "slot_plan_zero",        str(req.slot_plan_zero)),
            ("SLOTS",      "slot_option_growth",    str(req.slot_option_growth).lower()),
            ("LISTING",    "rdc_mode",              str(req.rdc_mode)),
            # Central RDC Pool (spec v1.5 §B1.4). Stamped so every run records
            # WHICH engine produced it — a run's output can never be
            # misattributed later, and the parallel-run comparison in Step 6
            # can filter on it.
            ("LISTING",    "central_pool_active",   str(_CENTRAL_POOL).lower()),
            ("LISTING",    "rdc_split_policy",
             str(req.rdc_split_policy) if _CENTRAL_POOL else "n/a"),
            ("LISTING",    "rdc_max_split",
             str(req.rdc_max_split) if _CENTRAL_POOL else "n/a"),
            ("LISTING",    "run_mode",              str(req.run_mode)),
            ("LISTING",    "ssn_values",            json.dumps(req.ssn_values)),
            # Run dates (information-only, 2026-07-18)
            ("LISTING",    "stock_consider_dt",     str(req.stock_consider_dt)),
            ("LISTING",    "picking_dt",            str(req.picking_dt)),
            # One growth number (option slot plan Phase 1, rule LST_ONE_GROWTH)
            ("LISTING",    "one_growth",            "on" if _one_growth else "off"),
            # RANKING
            ("RANKING",    "req_weight",            str(req.req_weight)),
            ("RANKING",    "fill_weight",           str(req.fill_weight)),
            # ALLOCATION gates
            ("ALLOCATION", "pri_ct_check_rl",       str(req.pri_ct_check_rl).lower()),
            ("ALLOCATION", "pri_ct_check_tbc",      str(req.pri_ct_check_tbc).lower()),
            ("ALLOCATION", "rl_mj_req_cap_pct",     str(req.rl_mj_req_cap_pct)),
            ("ALLOCATION", "tbc_mj_req_cap_pct",    str(req.tbc_mj_req_cap_pct)),
            ("ALLOCATION", "tbl_mj_req_cap_pct",    str(req.tbl_mj_req_cap_pct)),
            ("ALLOCATION", "rl_mbq_cap_pct",        str(req.rl_mbq_cap_pct)),
            ("ALLOCATION", "tbc_mbq_cap_pct",       str(req.tbc_mbq_cap_pct)),
            ("ALLOCATION", "tbl_mbq_cap_pct",       str(req.tbl_mbq_cap_pct)),
            ("ALLOCATION", "rl_dispatch_mode",      str(req.rl_dispatch_mode)),
            ("ALLOCATION", "tbc_dispatch_mode",     str(req.tbc_dispatch_mode)),
            ("ALLOCATION", "mj_need_basis",         str(req.mj_need_basis)),
            # Size uplift (option slot plan Phase 4)
            ("SIZE_UPLIFT", "size_uplift",          "on" if req.size_uplift else "off"),
            ("SIZE_UPLIFT", "size_uplift_types",    str(req.size_uplift_types)),
            ("SIZE_UPLIFT", "size_uplift_bands",    str(req.size_uplift_bands)),
            ("SIZE_UPLIFT", "size_uplift_max_factor", str(req.size_uplift_max_factor)),
            # Open-slot fill (option slot plan point 6)
            ("SLOT_FILL",  "slot_fill",             "on" if req.slot_fill else "off"),
            ("SLOT_FILL",  "slot_fill_max_x",       str(req.slot_fill_max_x)),
            ("SLOT_FILL",  "slot_fill_grid_checks", str(req.slot_fill_grid_checks).lower()),
            ("ALLOCATION", "mj_req_growth_pct",     str(req.mj_req_growth_pct)),
            ("ALLOCATION", "opt_types",             json.dumps(req.opt_types)),
            ("ALLOCATION", "cont_fallback_mode",    str(req.cont_fallback_mode).upper()),
            # Fresh/GRT typed pool + hold suppression (FS-03)
            ("ALLOCATION", "alloc_type",            str(req.alloc_type)),
            ("ALLOCATION", "skip_hold_upc",         str(req.skip_hold_upc).lower()),
            ("ALLOCATION", "apply_hold_seg_app",    str(req.apply_hold_seg_app).lower()),
            ("ALLOCATION", "apply_hold_seg_gm",     str(req.apply_hold_seg_gm).lower()),
            # SEC_CAP
            ("SEC_CAP",    "apply_sec_cap_in_normal", str(req.apply_sec_cap_in_normal).lower()),
            # SEC_CAP fallback condition as a flat, reviewable flag (2026-07-18):
            # STANDARD = flat per-grid cap%; MATRIX = cont%→growth% band lookup.
            # Derived from the matrix `enabled` flag loaded above. The full
            # `growth_matrix` JSON row below still carries the bands; this row
            # exists so the "which sec-cap fallback did this run use?" question
            # is answerable without parsing JSON.
            ("SEC_CAP",    "sec_cap_mode",          ("MATRIX" if _gm_enabled else "STANDARD")),
            # SEC_CAP growth matrix snapshot (spec 2026-07-08). Loaded above
            # into _growth_matrix_snapshot; a single JSON row so historic
            # runs can be traced to the matrix active at the time (matches
            # cont_fallback_mode pattern).
            ("SEC_CAP",    "growth_matrix",         _growth_matrix_snapshot),
            # FLAGS
            ("FLAGS",      "allocation_mode",       str(req.allocation_mode)),
            ("FLAGS",      "parallel_workers",      str(req.parallel_workers)),
            ("FLAGS",      "use_writer_queue",      str(req.use_writer_queue)),
            ("FLAGS",      "allow_multi_parked",    str(req.allow_multi_parked).lower()),
        ]
        # Grid config + matrix band rows (built above) — one row per grid,
        # grid summary/numeric metrics, and the readable matrix bands.
        _audit_rows.extend(_extra_rows)
        # MIX factor per category (ARS_MIX_FACTOR) — one row per category.
        _audit_rows.extend(("MIX_FACTOR", _c, str(_v)) for _c, _v in sorted(_mix_f_cats.items()))
        # Size uplift bands per category (ARS_SIZE_UPLIFT_BAND) — only when on.
        _audit_rows.extend(("SIZE_UPLIFT_CAT", _c, size_uplift_svc.bands_text(_v))
                           for _c, _v in sorted(_su_cat_bands.items()))
        with de.connect() as ac:
            _run(ac, """
                IF OBJECT_ID('ARS_RUN_PARAMS_AUDIT', 'U') IS NULL
                CREATE TABLE [ARS_RUN_PARAMS_AUDIT] (
                    AUDIT_ID     BIGINT IDENTITY(1,1) PRIMARY KEY,
                    RUN_ID       NVARCHAR(128)  NOT NULL,
                    SESSION_ID   NVARCHAR(128)  NULL,
                    USER_ID      NVARCHAR(128)  NULL,
                    RUN_TS       DATETIME2      NOT NULL DEFAULT SYSUTCDATETIME(),
                    PARAM_GROUP  NVARCHAR(32)   NOT NULL,
                    PARAM_NAME   NVARCHAR(64)   NOT NULL,
                    PARAM_VALUE  NVARCHAR(512)  NULL,
                    SOURCE       NVARCHAR(16)   NOT NULL DEFAULT 'UI',
                    INDEX IX_RUN_PARAMS_RUN     (RUN_ID),
                    INDEX IX_RUN_PARAMS_SESSION (SESSION_ID, RUN_TS DESC)
                )
            """)
            ac.execute(text("""
                INSERT INTO [ARS_RUN_PARAMS_AUDIT]
                    (RUN_ID, SESSION_ID, USER_ID, PARAM_GROUP, PARAM_NAME,
                     PARAM_VALUE, SOURCE)
                VALUES
                    (:run_id, :session_id, :user_id, :grp, :name, :val, :src)
            """), [
                {"run_id": _run_uid, "session_id": session_id,
                 "user_id": (current_user.username if current_user else None),
                 "grp": grp, "name": pname, "val": pval, "src": "UI"}
                for grp, pname, pval in _audit_rows
            ])
            # CRITICAL: commit the INSERT. `_run` (run_sql) auto-commits the
            # CREATE above, but this executemany goes through ac.execute()
            # directly — without this commit SQLAlchemy rolls it back when the
            # `with de.connect()` block closes, so the table was created but
            # stayed EMPTY on every run (bug found 2026-07-18).
            ac.commit()
        logger.info(f"[audit] ARS_RUN_PARAMS_AUDIT: {len(_audit_rows)} rows for run={_run_uid}")
    except Exception as e:
        # Audit failure must never abort the run.
        logger.warning(f"[audit] ARS_RUN_PARAMS_AUDIT insert failed: {e}")

    # ── Full pipeline: MSA calc → Grid build → Listing ──────────────
    pipeline_msg = ""
    if req.run_mode == "full":
        try:
            from app.services.grid_calculations import calculate_per_day_sale
            from app.api.v1.endpoints.grid_builder import _build_and_run_grid
            from concurrent.futures import ThreadPoolExecutor

            # Step A: Pre-grid calculations
            with de.connect() as pc:
                calc_result = calculate_per_day_sale(pc)
                logger.info(f"Full pipeline: pre-grid calc done")

            # Step B: Run all active grids in parallel
            with de.connect() as gc:
                if _table_exists(gc, "ARS_GRID_BUILDER"):
                    grids = gc.execute(text(
                        "SELECT * FROM [ARS_GRID_BUILDER] WHERE UPPER(status)='ACTIVE' ORDER BY seq"
                    )).fetchall()
                    grid_cols_meta = [d[0] for d in gc.execute(text(
                        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='ARS_GRID_BUILDER' ORDER BY ORDINAL_POSITION"
                    )).fetchall()]
                    grid_dicts = [dict(zip(grid_cols_meta, g)) for g in grids]

                    def run_grid(g):
                        return _build_and_run_grid(de, g)

                    with ThreadPoolExecutor(max_workers=4) as pool:
                        results = list(pool.map(run_grid, grid_dicts))
                    logger.info(f"Full pipeline: {len(results)} grids completed")
                    pipeline_msg = f"Full pipeline: calc + {len(results)} grids | "
        except Exception as e:
            logger.error(f"Full pipeline error: {e}")
            pipeline_msg = f"Pipeline partial (error: {str(e)[:80]}) | "

    # Step timing collector — also probes the cancel flag at every step
    # boundary so a Stage A/B run aborts at the next gap when the user
    # clicks Stop, even before any in-flight statement is KILL'd.
    step_timings = []
    def _time_step(label, t0):
        dt = round(time.time() - t0, 1)
        step_timings.append({"step": label, "seconds": dt})
        logger.info(f"⏱ {label}: {dt}s")
        _check_cancel(label)
        return time.time()

    with de.connect() as conn:
        # Register this long-lived connection's SPID with the cancel registry
        # so kill_session(session_id) issues KILL on the in-flight statement
        # (Stage A/B INSERTs can run for minutes — without this, KILL has no
        # SPID to target and the Python thread keeps grinding). The SPID
        # becomes invalid when the connection closes at the end of this
        # with-block; cleanup(batch_id) at the end of the run scrubs it.
        _stage_ab_spid = _cancel_svc.get_current_spid(conn)
        if _cancel_key and _stage_ab_spid:
            _cancel_svc.register_spid(_cancel_key, _stage_ab_spid)
            logger.info(f"[generate] Stage A/B spid={_stage_ab_spid} registered for cancel")
        _check_cancel("stage_ab_start")

        for tbl in [req.msa_table, req.grid_table, req.st_master_table]:
            if not _table_exists(conn, tbl):
                raise HTTPException(400, f"Table '{tbl}' not found")

        msa_cols = _get_columns(conn, req.msa_table)
        grid_cols = _get_columns(conn, req.grid_table)
        st_cols = _get_columns(conn, req.st_master_table)

        msa_rdc_col = "RDC" if "RDC" in msa_cols else "ST_CD"
        if not all(c in msa_cols for c in ["MAJ_CAT", "GEN_ART_NUMBER", "CLR"]):
            raise HTTPException(400, "MSA table missing MAJ_CAT, GEN_ART_NUMBER, CLR")
        if not all(c in grid_cols for c in ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]):
            raise HTTPException(400, "Grid table missing WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR")

        # SLOC columns = pivot data only (exclude system/calc cols + sale cols)
        # Sale columns (L-7 DAYS SALE-Q etc.) are NOT stock — must not be summed into STK_TTL.
        skip_cols = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "STK_TTL", "STR", "IS_NEW",
                     "CONT", "MBQ", "OPT_CNT", "LISTING",
                     "ACS_D", "ALC_D", "DPN", "SAL_D", "SAL_PD", "DISP_Q", "DISP_GR_DGR",
                     "LW_ACT_SL_GR_DGR", "BGT_SL_GR_DGR", "MANUAL_DENSITY"}
        stock_cols = [c for c in grid_cols if c not in skip_cols]
        # Separate sale columns (contain "SALE" or "L-7" in name) — carried but NOT summed
        sale_cols = [c for c in stock_cols if "SALE" in c.upper() or "L-7" in c.upper() or "L_7" in c.upper()]
        # STK_TTL columns = stock_cols minus sale columns
        stk_sum_cols = [c for c in stock_cols if c not in sale_cols]

        # ST_MASTER RDC column
        st_rdc_col = None
        for c in ["RDC", "WAREHOUSE", "HUB", "WH_CD"]:
            if c in st_cols:
                st_rdc_col = c
                break
        if not st_rdc_col:
            raise HTTPException(400, "ST_MASTER missing RDC column")

        # FS-04(a): ST_STATUS from the store master — feeds the skip_hold_upc
        # suppression (FS-05). Missing column → '' (a row is never suppressed
        # on an unknown status).
        _has_st_status = "ST_STATUS" in st_cols
        if not _has_st_status:
            logger.warning(
                f"FS-04: [{req.st_master_table}] has no ST_STATUS column — "
                f"skip_hold_upc cannot match UPC stores"
            )

        # ── Filters ─────────────────────────────────────────────────────
        # When SSN is selected but no explicit MAJ_CAT, resolve SSN→MAJ_CATs
        # once here so every downstream query benefits (grid, MSA, var, etc.).
        _effective_majcats: List[str] = list(req.maj_cat_values or [])
        if not _effective_majcats and req.ssn_values:
            try:
                _ssn_safe = ', '.join(
                    chr(39) + v.replace(chr(39), chr(39)*2) + chr(39)
                    for v in req.ssn_values
                )
                _effective_majcats = [
                    str(r[0]) for r in conn.execute(text(
                        f"SELECT DISTINCT [MAJ_CAT] FROM [vw_master_product] WITH (NOLOCK) "
                        f"WHERE [SSN] IN ({_ssn_safe}) AND [MAJ_CAT] IS NOT NULL "
                        f"ORDER BY [MAJ_CAT]"
                    )) if r[0]
                ]
                if _effective_majcats:
                    logger.info(
                        f"SSN filter {req.ssn_values} → {len(_effective_majcats)} MAJ_CATs: "
                        f"{_effective_majcats[:5]}{'...' if len(_effective_majcats) > 5 else ''}"
                    )
            except Exception as _ssn_err:
                logger.warning(f"SSN→MAJ_CAT resolution failed: {_ssn_err}")

        mc_where = ""
        if _effective_majcats:
            mc_list = ", ".join(f"'{v}'" for v in _effective_majcats)
            mc_where = f" AND [MAJ_CAT] IN ({mc_list})"

        # SSN filter — keep subquery fallback for grid/MSA alias forms
        if req.ssn_values:
            _ssn_list = ', '.join(
                chr(39) + v.replace(chr(39), chr(39)*2) + chr(39)
                for v in req.ssn_values
            )
            _mp_subq = (
                f"SELECT DISTINCT [MAJ_CAT] FROM [vw_master_product] WITH (NOLOCK) "
                f"WHERE [SSN] IN ({_ssn_list})"
            )
            mp_majcat_filter   = f" AND [MAJ_CAT] IN ({_mp_subq})"
            mp_majcat_filter_g = f" AND G.[MAJ_CAT] IN ({_mp_subq})"
            logger.info(f"SSN filter active: {req.ssn_values}")
        else:
            mp_majcat_filter   = ""
            mp_majcat_filter_g = ""

        # Active stores
        has_listing = "LISTING" in st_cols
        st_parts = []
        if has_listing:
            st_parts.append("ISNULL(CAST([LISTING] AS NVARCHAR(10)), '1') NOT IN ('0', 'N', 'n')")
        if req.store_codes:
            st_parts.append(f"[ST_CD] IN ({', '.join(f'{chr(39)}{v}{chr(39)}' for v in req.store_codes)})")

        # ── Stores SQL based on RDC mode ────────────────────────────────
        def _stores_sql(rdc_filter_list=None):
            parts = list(st_parts)
            if rdc_filter_list:
                rl = ", ".join(f"'{v}'" for v in rdc_filter_list)
                parts.append(f"[{st_rdc_col}] IN ({rl})")
            w = (" WHERE " + " AND ".join(parts)) if parts else ""
            # FS-04(a): carry ST_STATUS through the store pool ('' when the
            # master lacks the column so downstream SELECTs stay uniform).
            st_status_sel = (
                ", ISNULL([ST_STATUS], '') AS ST_STATUS" if _has_st_status
                else ", CAST('' AS NVARCHAR(50)) AS ST_STATUS"
            )
            return (f"SELECT DISTINCT [ST_CD], [{st_rdc_col}] AS RDC"
                    f"{st_status_sel} FROM [{req.st_master_table}]{w}")

        # ── MSA option filter based on RDC mode ─────────────────────────
        # MSA stores all columns as VARCHAR(MAX) — must TRIM RDC for matching
        if req.rdc_mode == "own" and req.rdc_values:
            stores_sql = _stores_sql(req.rdc_values)
            rl = ", ".join(f"'{v}'" for v in req.rdc_values)
            msa_rdc_filter = f" AND LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(100)))) IN ({rl})"
        elif req.rdc_mode == "cross" and req.cross_from:
            stores_sql = _stores_sql(req.cross_to if req.cross_to else None)
            fl = ", ".join(f"'{v}'" for v in req.cross_from)
            msa_rdc_filter = f" AND LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(100)))) IN ({fl})"
        else:
            stores_sql = _stores_sql()
            msa_rdc_filter = ""

        # ── FS-LPP-01 — pool pre-filter on the DISTINCT option set ────────
        # Part 2 fans every distinct MSA option across every active store as
        # IS_NEW=1. An option with no stock in the chosen pool can never ship
        # a piece, so fanning it, merging attributes onto it and classifying
        # it is pure waste: 101,383 -> 3,343 distinct options on the live MSA
        # (−96.7%), and a 2026-10-09 run hung 5h in the Part 3.5a merge over
        # 38.8M rows produced this way.
        #
        # The gate must stay a strict SUBSET of what the existing stock gates
        # admit, or this stops being a no-op. Those gates are NOT a plain
        # FNL_Q > 0 — both keep an option that has zero pool stock but a live
        # prior-run warehouse hold:
        #     Part 6.6  gate_stock  = MSA_FNL_Q > 0 OR RL_HOLD_QTY > 0
        #     Stage A   R04         = block only when BOTH are 0
        # RL_HOLD_QTY is not populated until Part 3.54, two steps after this
        # filter runs, so the hold has to be looked up directly here. The
        # EXISTS below mirrors Part 3.54's own aggregate predicate exactly
        # (same IS_CLOSED / HOLD_REM / ALLOC_TYPE rules, same join shape), so
        # an option rescued here is precisely one that would later receive
        # RL_HOLD_QTY > 0. Without it a held TBL option for a store carrying
        # none would vanish — Part 1 cannot rescue it, since Part 1 only
        # emits stores that already hold grid stock.
        #
        # Column-presence guards keep a legacy MSA (no ALLOC_TYPE / FNL_Q)
        # byte-identical to before.
        _msa_cols_pool = (_get_columns(conn, req.msa_table)
                          if _table_exists(conn, req.msa_table) else [])
        _msa_cols_pool = {c.upper() for c in _msa_cols_pool}
        _msa_pool_filter = ""
        _msa_pool_params: dict = {}
        if "ALLOC_TYPE" in _msa_cols_pool:
            _msa_pool_filter += " AND ISNULL([ALLOC_TYPE],'FRESH') = :pool_alloc_type"
            _msa_pool_params["pool_alloc_type"] = req.alloc_type
        if "FNL_Q" in _msa_cols_pool:
            _hold_rescue = ""
            if _table_exists(conn, "ARS_NL_TBL_HOLD_TRACKING"):
                # Mirrors Part 3.54: a hold of the OTHER pool is invisible;
                # legacy NULL/'' typed rows match any run type.
                _hr_type = ""
                if "ALLOC_TYPE" in {c.upper() for c in
                                    _get_columns(conn, "ARS_NL_TBL_HOLD_TRACKING")}:
                    _hr_type = ("\n                            AND (H.[ALLOC_TYPE] = :pool_alloc_type"
                                " OR ISNULL(H.[ALLOC_TYPE],'') = '')")
                    _msa_pool_params["pool_alloc_type"] = req.alloc_type
                # The outer MSA columns MUST be table-qualified: H carries
                # MAJ_CAT / GEN_ART_NUMBER / CLR too, so an unqualified
                # reference inside the EXISTS would bind to H and the
                # correlation would silently collapse to a self-match.
                _hold_rescue = f"""
                        OR EXISTS (
                            SELECT 1 FROM [ARS_NL_TBL_HOLD_TRACKING] H
                            WHERE ISNULL(H.[IS_CLOSED], 0) = 0
                              AND ISNULL(H.[HOLD_REM],  0) > 0{_hr_type}
                              AND H.[MAJ_CAT] = LTRIM(RTRIM(CAST([{req.msa_table}].[MAJ_CAT] AS NVARCHAR(200))))
                              AND H.[GEN_ART_NUMBER] = TRY_CAST(TRY_CAST([{req.msa_table}].[GEN_ART_NUMBER] AS FLOAT) AS BIGINT)
                              AND ISNULL(H.[CLR],'') = ISNULL(LTRIM(RTRIM(CAST([{req.msa_table}].[CLR] AS NVARCHAR(200)))),'')
                        )"""
            _msa_pool_filter += (
                f" AND (TRY_CAST([FNL_Q] AS FLOAT) > 0{_hold_rescue}\n                    )"
            )

        # ── MSA unique options (proper types + RDC filtered) ──────────────
        msa_sql = f"""
            SELECT DISTINCT {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
            FROM [{req.msa_table}]
            WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{mp_majcat_filter}{msa_rdc_filter}{_msa_pool_filter}
        """

        # ── Create listing table ────────────────────────────────────────
        _run(conn, f"IF OBJECT_ID('{LISTING_TABLE}','U') IS NOT NULL DROP TABLE [{LISTING_TABLE}]")

        stk_defs = ", ".join(f"[{c}] FLOAT NULL DEFAULT 0" for c in stock_cols)
        stk_defs_str = f", {stk_defs}" if stk_defs else ""
        _run(conn, f"""
            CREATE TABLE [{LISTING_TABLE}] (
                [WERKS] NVARCHAR(50),
                [RDC] NVARCHAR(50),
                [MAJ_CAT] NVARCHAR(100),
                [GEN_ART_NUMBER] BIGINT NULL,
                [CLR] NVARCHAR(100)
                {stk_defs_str},
                [STK_TTL] FLOAT NULL DEFAULT 0,
                [STR] FLOAT NULL DEFAULT 0,
                [IS_NEW] BIT NOT NULL DEFAULT 0,
                [OPT_TYPE] NVARCHAR(10) NULL,
                [ST_STATUS] NVARCHAR(50) NULL
            )
        """)

        # ── SQL fragments ───────────────────────────────────────────────
        # All SLOC + sale columns are carried (SELECT + INSERT)
        stk_sel = ", ".join(f"ISNULL(G.[{c}], 0) AS [{c}]" for c in stock_cols)
        stk_sel_str = f", {stk_sel}" if stk_sel else ""
        # STK_TTL = sum of STOCK columns only (excludes sale columns like L-7 DAYS SALE-Q).
        # Negative totals (SLOC adjustments) are clamped to 0 — treated as "no stock",
        # never as a negative requirement offset that would inflate OPT_REQ/SZ_REQ.
        _stk_raw = " + ".join(f"ISNULL(G.[{c}], 0)" for c in stk_sum_cols) if stk_sum_cols else "0"
        stk_ttl  = f"CASE WHEN ({_stk_raw}) < 0 THEN 0 ELSE ({_stk_raw}) END"
        str_ttl  = " + ".join(f"ISNULL(G.[{c}], 0)" for c in sale_cols) if sale_cols else "0"
        stk_ins = ", ".join(f"[{c}]" for c in stock_cols)
        stk_ins_str = f", {stk_ins}" if stk_ins else ""
        stk_zeros = ", ".join("0" for _ in stock_cols)
        stk_zeros_str = f", {stk_zeros}" if stk_zeros else ""

        all_cols = f"[WERKS], [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR]{stk_ins_str}, [STK_TTL], [STR], [IS_NEW], [OPT_TYPE], [ST_STATUS]"

        if sale_cols:
            logger.info(f"Sale columns excluded from STK_TTL sum: {sale_cols}")

        # ── Diagnostic: source counts ───────────────────────────────────
        diag_stores = conn.execute(text(f"SELECT COUNT(*) FROM ({stores_sql}) X")).scalar()
        grid_mc = f"AND [MAJ_CAT] IN ({', '.join(f'{chr(39)}{v}{chr(39)}' for v in _effective_majcats)})" if _effective_majcats else ""
        diag_grid = conn.execute(text(
            f"SELECT COUNT(*) FROM [{req.grid_table}] WITH (NOLOCK) "
            f"WHERE [WERKS] IN (SELECT [ST_CD] FROM ({stores_sql}) X) {grid_mc}"
        )).scalar()
        # FS-LPP-02 — the suffix appears only when the filter is actually
        # active, so a grep over historical logs still matches the old line.
        diag_msa = conn.execute(
            text(f"SELECT COUNT(*) FROM ({msa_sql}) X"), _msa_pool_params
        ).scalar()
        logger.info(
            f"Diagnostic: stores={diag_stores}, grid_rows={diag_grid}, msa_options={diag_msa}"
            f"{f' (pool={req.alloc_type}, FNL_Q>0 or held)' if _msa_pool_filter else ''}"
        )

        # ── PART 1: Grid data (existing stock) → IS_NEW = 0 ────────────
        t0 = time.time()
        grid_mc_g = f"AND G.[MAJ_CAT] IN ({', '.join(f'{chr(39)}{v}{chr(39)}' for v in _effective_majcats)})" if _effective_majcats else ""

        _run(conn, f"""
            INSERT INTO [{LISTING_TABLE}] ({all_cols})
            SELECT
                G.[WERKS], S.[RDC],
                LTRIM(RTRIM(G.[MAJ_CAT])),
                TRY_CAST(G.[GEN_ART_NUMBER] AS BIGINT),
                LTRIM(RTRIM(G.[CLR]))
                {stk_sel_str}, {stk_ttl} AS STK_TTL, {str_ttl} AS STR, 0 AS IS_NEW, NULL AS OPT_TYPE, S.[ST_STATUS]
            FROM [{req.grid_table}] G WITH (NOLOCK)
            INNER JOIN ({stores_sql}) S ON G.[WERKS] = S.[ST_CD]
            WHERE 1=1 {grid_mc_g}{mp_majcat_filter_g}
        """)
        grid_count = conn.execute(text(f"SELECT COUNT(*) FROM [{LISTING_TABLE}]")).scalar()
        logger.info(f"Part 1 (Grid data): {grid_count} rows")
        t0 = _time_step("Part 1 (Grid data INSERT)", t0)

        # ── PART 2: MSA missing options → IS_NEW = 1 ───────────────────
        # FS-RDC-01 / correction M2 — the SELECT and the JOIN move together.
        #
        # The sub-query is DISTINCT per (RDC, option), so it emits one row per
        # warehouse holding the option. `own` pins M.RDC = S.RDC and each store
        # matches exactly one of them. Every other mode joins ON 1=1, so an
        # option held at BOTH warehouses matches a store TWICE and the store is
        # listed for it twice — identical rows, since RDC on the listing row
        # comes from the store, not from M. Measured on the 455-store run:
        # 971,488 rows in `own` vs 1,998,610 in `all`, 3,117 phantom pieces.
        #
        # Clubbing means dropping the RDC dimension from the SELECT as well as
        # the join, exactly as Part 3.55 does below: one row per option, so the
        # ON 1=1 join can no longer fan out. Keeping RDC in the SELECT and only
        # blanking the join does NOT fix it — the duplicate rows survive.
        #
        # NOT fixed here: `cross` has the same fan-out (it also joins ON 1=1
        # with RDC in the SELECT). It is left byte-for-byte as today because no
        # Cross baseline exists to validate a change against — see BR-RDC-14.
        msa_rdc_join = ""
        if req.rdc_mode == "own":
            msa_rdc_join = f"AND M.[RDC] = S.[RDC]"
        _p2_rdc_select = "" if _CENTRAL_POOL else (
            f"LTRIM(RTRIM(CAST([{msa_rdc_col}] AS NVARCHAR(50)))) AS RDC,")
        # MSA base (RDC column preserved for joining, except when clubbing).
        # FS-LPP-03 — the same pool pre-filter as the diagnostic above, from
        # the one `_msa_pool_filter` variable so the two can never disagree.
        # This is where the fan-out saving lands: every option dropped here
        # is one that would otherwise be written once per active store.
        msa_with_rdc = f"""
            SELECT DISTINCT
                {_p2_rdc_select}
                {_msa_col('MAJ_CAT')}, {_msa_col('GEN_ART_NUMBER')}, {_msa_col('CLR')}
            FROM [{req.msa_table}]
            WHERE [MAJ_CAT] IS NOT NULL AND [GEN_ART_NUMBER] IS NOT NULL{mc_where}{mp_majcat_filter}{msa_rdc_filter}{_msa_pool_filter}
        """
        _run(conn, f"""
            INSERT INTO [{LISTING_TABLE}] ({all_cols})
            SELECT
                S.[ST_CD] AS WERKS, S.[RDC],
                M.[MAJ_CAT], M.[GEN_ART_NUMBER], M.[CLR]
                {stk_zeros_str}, 0 AS STK_TTL, 0 AS STR, 1 AS IS_NEW, NULL AS OPT_TYPE, S.[ST_STATUS]
            FROM ({msa_with_rdc}) M
            INNER JOIN ({stores_sql}) S ON 1=1 {msa_rdc_join}
            WHERE NOT EXISTS (
                SELECT 1 FROM [{LISTING_TABLE}] E
                WHERE E.[WERKS] = S.[ST_CD]
                  AND E.[MAJ_CAT] = M.[MAJ_CAT]
                  AND E.[GEN_ART_NUMBER] = M.[GEN_ART_NUMBER]
                  AND E.[CLR] = M.[CLR]
            )
        """, _msa_pool_params or None)
        total = conn.execute(text(f"SELECT COUNT(*) FROM [{LISTING_TABLE}]")).scalar()
        new_count = total - grid_count
        logger.info(f"Part 2 (MSA missing): {new_count} rows")
        t0 = _time_step("Part 2 (MSA missing INSERT)", t0)

        # ── PART 2.5: Create indexes on listing BEFORE Part 4 (skip for tiny listings) ──
        # Index creation has significant fixed overhead (~1-2s); only worth it
        # when the listing has enough rows that Part 4 scans become expensive.
        if total >= 5000 and _listing_cx:
            # LST_LISTING_CX: (WERKS, MAJ_CAT, GEN_ART_NUMBER, CLR) as the
            # CLUSTERED index — rows kept in option-key order instead of a
            # heap whose rows move (forwarded records) as Parts 3.5 – 4 add
            # columns — then IX_WERKS_MJ and IX_GENART. IX_OPTKEY would
            # repeat the clustered key, so it is not made.
            _cx_mode = listing_passes.create_listing_indexes_cx(conn, _run, LISTING_TABLE)
            t0 = _time_step(f"Part 2.5 (Indexes before Part 4, option key {_cx_mode})", t0)
        elif total >= 5000:
            try:
                _run(conn, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_WERKS_MJ ON [{LISTING_TABLE}]([WERKS], [MAJ_CAT]) INCLUDE ([GEN_ART_NUMBER], [CLR], [STK_TTL])")
            except Exception:
                pass
            try:
                _run(conn, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_GENART ON [{LISTING_TABLE}]([GEN_ART_NUMBER]) INCLUDE ([WERKS], [MAJ_CAT], [CLR])")
            except Exception:
                pass
            # Covers 4-col equi-joins in Part 3.5a Step 2 (ARS_CALC_ST_ART),
            # 3.5b (MASTER_GEN_ART_SALE), 3.5c (MASTER_GEN_ART_AGE), 3.54 (NL_TBL_HOLD).
            # Without this, those UPDATEs fall back to hash joins over millions of rows.
            try:
                _run(conn, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_OPTKEY ON [{LISTING_TABLE}]([WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR])")
            except Exception:
                pass
            t0 = _time_step("Part 2.5 (Indexes before Part 4)", t0)
        else:
            logger.info(f"Part 2.5: skipped indexes (listing has only {total} rows, < 5000 threshold)")
            t0 = _time_step("Part 2.5 (skipped — small listing)", t0)

        # ── PART 3: OPT_TYPE tagging — REMOVED (new logic will be added later)
        # OPT_TYPE column remains in the table (populated as NULL) for
        # backward compatibility with preview/summary endpoints.
        rl_count = 0
        nl_count = 0
        mixl_count = 0
        tbl_count = 0
        toc_count = 0
        untagged = total

        # ── PART 3.5: Populate ACS_D + ALC_D from ARS_CALC_ST_MAJ_CAT, then
        # 3.5a – 3.55: LISTING / I_ROD / CLR_MIN / CLR_MAX / FOCUS,
        # AUTO_GEN_ART_SALE, AGE, RL_HOLD_QTY, MSA_FNL_Q, VAR_COUNT ─────────
        # One UPDATE per step: listing_passes.legacy_part35_to_355 (moved
        # unchanged from here 2026-12-14). LST_FEWER_PASSES ON: the same values
        # plus the Part 3.6 OPT_TYPE in ONE UPDATE (run_fewer_passes); Cross
        # RDC mode or a failure → the per-step updates, same table.
        _fp_counts = None
        if _fewer_passes:
            _fp_counts = listing_passes.run_fewer_passes(
                conn, _run, LISTING_TABLE, req=req, one_growth_on=_one_growth,
                central_pool=_CENTRAL_POOL, msa_rdc_col=msa_rdc_col,
                msa_rdc_filter=msa_rdc_filter, mc_where=mc_where,
                table_exists=_table_exists, get_columns=_get_columns,
                column_types=column_types, total=total)
            if _fp_counts is not None:
                t0 = _time_step("Part 3.5–3.6 (one pass: ACS_D … VAR_COUNT + OPT_TYPE)", t0)
        if _fp_counts is None:
            t0 = listing_passes.legacy_part35_to_355(
                conn, _run, LISTING_TABLE, req, _one_growth, _CENTRAL_POOL,
                msa_rdc_col, msa_rdc_filter, mc_where,
                _table_exists, _get_columns, _time_step, t0)

        # ── PART 3.6: Populate GEN_ART_DESC + tag OPT_TYPE (4-way classification) ──
        # Rules (applies to ALL rows — both IS_NEW=0 and IS_NEW=1):
        #   MIX: low stock + no MSA + no NL hold (nothing to send) OR final ELSE
        #   RL: adequate stock   TBC: low stock + MSA   TBL: zero stock + MSA
        #   (MIX(b) poor-color-fill rule removed 2026-07-30 — see _classify_opt_type)
        try:
            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [GEN_ART_DESC] NVARCHAR(500) NULL")
        except Exception:
            pass
        # FS-LAR-20 (rule LST_MP_ONCE, default off): read vw_master_product
        # ONCE into #lst_mp for the listing's articles; GEN_ART_DESC is then
        # written by the Part 4 pre-resolve pass, after 3.7 has deleted the
        # MIX rows, instead of a full pass over 13.4M rows here. Read once
        # per run so 3.6, 4 and 4c agree even if the rule is toggled mid-run.
        _mp_once = rule_flag("LST_MP_ONCE", False)
        mp_lookup = None
        if _mp_once and _table_exists(conn, MP_VIEW):
            try:
                _mpl_types, _mpl_actual = view_column_maps(conn)
                _mpl_needed = mp_needed_columns(active_grid_hierarchies(conn), set(_mpl_types))
                mp_lookup = build_mp_lookup(conn, _run, LISTING_TABLE, _mpl_needed, _mpl_actual)
            except Exception as e:
                logger.warning(f"Part 3.6: #lst_mp setup failed ({str(e)[:150]}) — view path kept")
                mp_lookup = None
        if mp_lookup is not None:
            logger.info(
                f"Part 3.6: vw_master_product read once → {MP_TABLE} "
                f"({mp_lookup['articles']} articles, {mp_lookup['duplicates']} with duplicate rows); "
                f"GEN_ART_DESC deferred to Part 4 pre-resolve"
            )
        elif _table_exists(conn, "vw_master_product"):
            try:
                _run(conn, f"""
                    UPDATE L SET L.[GEN_ART_DESC] = MP.[GEN_ART_DESC]
                    FROM [{LISTING_TABLE}] L
                    INNER JOIN [vw_master_product] MP WITH (NOLOCK)
                        ON L.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    WHERE MP.[GEN_ART_DESC] IS NOT NULL
                """)
                logger.info("Part 3.6: GEN_ART_DESC populated from vw_master_product")
            except Exception as e:
                logger.warning(f"Part 3.6: GEN_ART_DESC population failed: {str(e)[:150]}")

        # OPT_TYPE classification (MIX / L / RL / TBC / TBL, first match wins):
        # listing_passes.legacy_part36_classify (moved unchanged 2026-12-14).
        if _fp_counts is None:
            rl_count, mixl_count, tbl_count, toc_count, untagged, t0 = \
                listing_passes.legacy_part36_classify(
                    conn, _run, LISTING_TABLE, req, total, _time_step, t0,
                    rl_count, mixl_count, tbl_count, toc_count, untagged)
        else:
            # LST_FEWER_PASSES: OPT_TYPE was set in the one pass; counts from its read
            rl_count, mixl_count = _fp_counts["RL"], _fp_counts["MIX"]
            tbl_count, toc_count = _fp_counts["TBL"], _fp_counts["TBC"]
            untagged = _fp_counts["untagged"]
            t0 = _time_step("Part 3.6 (GEN_ART_DESC)", t0)

        # ── PART 3.7: MIX handling ─────────────────────────────────────────
        # The page's MIX-LINE AGGREGATION (mix_mode) picks the MIX line grain
        # (app/services/mix_lines.py, option slot plan Phase 2, 2026-12-04):
        #   "st_maj_rng" (DEFAULT) 1 MIX line per (WERKS, MAJ_CAT, RNG_SEG)
        #   "st_maj"               1 MIX line per (WERKS, MAJ_CAT) — the old lines
        #   "each"                 no merge, every MIX row stays as is
        # Legacy: "aggregate" → "st_maj"; "mark" → "each". Until 2026-12-04
        # st_maj_rng made the st_maj lines. ALL MIX-tagged rows are aggregated
        # (both IS_NEW=0 and IS_NEW=1). MIX lines are never allocated
        # (R02_NOT_MIX), so the grain changes no shipped quantity.
        if _fp_counts is not None:
            mix_before = _fp_counts["mix_before"]  # LST_FEWER_PASSES: counted in the one read
        else:
            mix_before = conn.execute(text(
                f"SELECT COUNT(*) FROM [{LISTING_TABLE}] WHERE [OPT_TYPE] = 'MIX'"
            )).scalar() or 0

        mix_mode, _mix_unknown = mix_lines.normalise_mode(req.mix_mode)
        if _mix_unknown:
            logger.warning(f"Part 3.7: unknown mix_mode={req.mix_mode!r}, defaulting to 'st_maj_rng'")
        # True once MIX lines per range segment are written — Part 4
        # pre-resolve then keeps their RNG_SEG (mp_set_parts keep_on_mix).
        _mix_by_seg = False

        if mix_mode == "each":
            logger.info(f"Part 3.7: mix_mode=each — keeping all {mix_before} MIX rows as individual lines")
        elif mix_before > 0:
            try:
                all_cols_rows = conn.execute(text("""
                    SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_NAME = :t
                    ORDER BY ORDINAL_POSITION
                """), {"t": LISTING_TABLE}).fetchall()

                numeric_types = {'float','real','int','bigint','smallint','tinyint','decimal','numeric','money','smallmoney'}
                preserve_cols = {"WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR",
                                 "GEN_ART_DESC", "IS_NEW", "OPT_TYPE",
                                 "ACS_D", "ALC_D", "RNG_SEG",
                                 "ACS_D_BASE", "ACS_GR"}  # store-majcat/rng attrs (not summed)
                sum_cols = []
                for cname, ctype in all_cols_rows:
                    if cname.upper() in {c.upper() for c in preserve_cols}:
                        continue
                    if ctype.lower() in numeric_types:
                        sum_cols.append(cname)

                sum_select = ", ".join(f"SUM(ISNULL([L].[{c}], 0)) AS [{c}]" for c in sum_cols)
                sum_select_clause = f", {sum_select}" if sum_cols else ""

                has_calc = _table_exists(conn, "ARS_CALC_ST_MAJ_CAT")
                if has_calc:
                    calc_cols = _get_columns(conn, "ARS_CALC_ST_MAJ_CAT")
                    # Support both new (ACS_D/ALC_D) and legacy (DPN/SAL_D) column names
                    _acs = "ACS_D" if "ACS_D" in calc_cols else ("DPN" if "DPN" in calc_cols else None)
                    _alc = "ALC_D" if "ALC_D" in calc_cols else ("SAL_D" if "SAL_D" in calc_cols else None)
                    # One growth number: the MIX line takes the same grown ACS_D
                    # as Part 3.5 (OFF → today's MAX(ACS_D)).
                    _mix_acs = one_growth.mix_acs_exprs(_acs, calc_cols, _one_growth)
                    dpn_expr  = _mix_acs["ACS_D"]
                    sald_expr = f"MAX(TRY_CAST(C.[{_alc}] AS FLOAT))" if _alc else "NULL"
                    calc_join = """
                        LEFT JOIN [ARS_CALC_ST_MAJ_CAT] C WITH (NOLOCK)
                            ON L.[WERKS] = C.[ST_CD] AND L.[MAJ_CAT] = C.[MAJ_CAT]
                    """
                else:
                    dpn_expr = "NULL"; sald_expr = "NULL"; calc_join = ""
                    _mix_acs = one_growth.mix_acs_exprs(None, [], False)
                _mix_growth_cols = [c for c in ("ACS_D_BASE", "ACS_GR")
                                    if c.upper() in {x[0].upper() for x in all_cols_rows}]
                _mix_growth_select = "".join(
                    f"CAST({_mix_acs[c]} AS FLOAT) AS [{c}], "
                    for c in _mix_growth_cols)

                # MAJ + RNG: each MIX row's RNG_SEG from the product master
                # (#lst_mp, else the view) → #mix_seg; one line per segment.
                # MAJ only (or the lookup failing): one line per store × MAJ_CAT.
                _seg_src = None
                if mix_lines.by_segment(mix_mode):
                    _seg_src = mix_lines.build_seg_lookup(conn, _run, LISTING_TABLE, mp_lookup)
                    if _seg_src is None:
                        logger.warning("Part 3.7: RNG_SEG lookup failed — MIX lines per "
                                       "(WERKS, MAJ_CAT) this run (as MAJ only)")
                _mix_sql = mix_lines.staging_parts(_seg_src is not None)
                mode_label = _mix_sql["label"] + (f", RNG_SEG from {_seg_src}" if _seg_src else "")

                staging = "#mix_agg"
                _run(conn, f"IF OBJECT_ID('tempdb..{staging}') IS NOT NULL DROP TABLE {staging}")
                # Aggregate ALL MIX-tagged rows (both IS_NEW=0 and IS_NEW=1)
                _run(conn, mix_lines.staging_select_sql(
                    LISTING_TABLE, staging, dpn_expr, sald_expr, _mix_growth_select,
                    _mix_sql, sum_select_clause, calc_join))
                agg_rows = conn.execute(text(f"SELECT COUNT(*) FROM {staging}")).scalar() or 0

                # Delete ALL MIX rows (both IS_NEW=0 and IS_NEW=1) — replaced by aggregated
                _run(conn, f"DELETE FROM [{LISTING_TABLE}] WHERE [OPT_TYPE] = 'MIX'")

                # Build INSERT columns
                ins_cols = ["WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR",
                            "GEN_ART_DESC", "IS_NEW", "OPT_TYPE", "ACS_D", "ALC_D"]
                ins_cols += _mix_growth_cols
                if _seg_src:
                    # RNG_SEG normally arrives at Part 4 pre-resolve (same type);
                    # MIX lines by segment need it now.
                    try:
                        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [RNG_SEG] NVARCHAR(200) NULL")
                    except Exception:
                        pass  # column exists
                # Include RNG_SEG (NULL on MAJ only lines) if column exists on listing
                listing_cols_upper = {c.upper() for c in _get_columns(conn, LISTING_TABLE)}
                if "RNG_SEG" in listing_cols_upper:
                    ins_cols.append("RNG_SEG")
                ins_cols += sum_cols
                ins_cols_sql = ", ".join(f"[{c}]" for c in ins_cols)
                _run(conn, f"""
                    INSERT INTO [{LISTING_TABLE}] ({ins_cols_sql})
                    SELECT {ins_cols_sql} FROM {staging}
                """)
                _run(conn, f"DROP TABLE {staging}")
                if _seg_src:
                    mix_lines.drop_seg_lookup(conn, _run)
                    _mix_by_seg = "RNG_SEG" in listing_cols_upper

                # Verify: max 1 MIX row per (WERKS, MAJ_CAT[, RNG_SEG])
                mix_dupes = conn.execute(text(
                    mix_lines.dupes_sql(LISTING_TABLE, _mix_by_seg)
                )).scalar() or 0

                logger.info(f"Part 3.7: aggregated {mix_before} MIX rows → {agg_rows} MIX lines "
                            f"[{mode_label}], summed {len(sum_cols)} numeric cols "
                            f"(ACS_D/ALC_D fetched from ARS_CALC_ST_MAJ_CAT, not summed)"
                            f"{f' | WARNING: {mix_dupes} groups with >1 MIX' if mix_dupes else ''}")
            except Exception as e:
                logger.warning(f"Part 3.7 MIX aggregation failed: {str(e)[:200]}")
        else:
            logger.info("Part 3.7: no MIX rows to aggregate")

        # MIX factor on every MIX line (category value, else the page value).
        # Nothing reads MIX_F yet — the slot counter (Phase 3) will.
        try:
            _mix_f_n = mix_factor.stamp(conn, _run, LISTING_TABLE, req.mix_factor, _mix_f_cats)
            logger.info(f"Part 3.7: MIX_F stamped on {_mix_f_n} MIX lines "
                        f"(default {req.mix_factor}, {len(_mix_f_cats)} category values)")
        except Exception as e:
            logger.warning(f"Part 3.7: MIX_F stamp failed: {str(e)[:200]}")
        t0 = _time_step(f"Part 3.7 (MIX handling, mode={mix_mode})", t0)

        if _listing_cx:
            # LST_LISTING_CX: Part 3.7 deleted the MIX rows and inserted the MIX
            # lines, Parts 3.5 – 3.6 added ~20 columns — fresh statistics so
            # Part 4's UPDATEs plan on the true row count (12-Dec run: 1.9 M
            # estimated, 7.65 M done, row-by-row plan).
            listing_passes.refresh_stats(conn, _run, LISTING_TABLE)
            t0 = _time_step("Part 3.8 (UPDATE STATISTICS before Part 4)", t0)

        # ── PART 4: Add CONT, MBQ, OPT_CNT, DISP_Q from ALL grid tables ─────
        # Each grid adds prefixed columns: MJ_CONT, CLR_CONT, RNG_SEG_MBQ, etc.
        # DISP_Q is stored as DISP_Q * CONT (pre-computed in grid_builder).
        # Skip pivot_only grids (GEN_ART, VAR_ART — no CONT/MBQ/OPT_CNT/DISP_Q).
        # Also adds: {prefix}_GRID_GROUP, {prefix}_WEIGHTAGE, {prefix}_PER_OPT_SALE
        src_cols = ["STK_TTL", "STR", "CONT", "MBQ", "OPT_CNT", "DISP_Q"]

        if _table_exists(conn, "ARS_GRID_BUILDER"):
            grid_rows = conn.execute(text("""
                SELECT grid_name, output_table, hierarchy_columns
                FROM [ARS_GRID_BUILDER]
                WHERE UPPER(status) = 'ACTIVE'
                  AND ISNULL(pivot_only, 0) = 0
                ORDER BY seq ASC
            """)).fetchall()
        else:
            grid_rows = []

        listing_direct_cols = {"WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"}
        # Get vw_master_product columns for resolving hierarchy via GEN_ART_NUMBER
        mp_cols_set = set()
        if _table_exists(conn, "vw_master_product"):
            mp_cols_set = {r[0].upper() for r in conn.execute(text(
                "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='vw_master_product'"
            )).fetchall()}

        # ── OPTIMIZATION: Pre-resolve MP attributes ONCE onto listing ─────
        # Previously each grid using MP cols (MACRO_MVGR, MICRO_MVGR, FAB,
        # M_VND_CD, RNG_SEG, etc.) re-joined vw_master_product for 5M rows.
        # Now we add those columns to listing + populate ONCE. Then every
        # Part 4 grid becomes a DIRECT join → saves N × (5M-row MP join).
        mp_needed_cols = set()
        for grow in grid_rows:
            try:
                _h = json.loads(grow[2]) if isinstance(grow[2], str) else grow[2]
                for hc in (_h or []):
                    hcu = hc.upper()
                    if hcu not in listing_direct_cols and hcu in mp_cols_set:
                        mp_needed_cols.add(hcu)
            except Exception:
                pass

        if mp_needed_cols and _table_exists(conn, "vw_master_product"):
            # Add columns to listing (NVARCHAR as default, BIGINT for known numeric)
            from app.utils.db_helpers import get_columns as _gc
            mp_type_rows = conn.execute(text(
                "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME='vw_master_product'"
            )).fetchall()
            mp_type_map = {r[0].upper(): r[1].lower() for r in mp_type_rows}
            mp_actual_map = {r[0].upper(): r[0] for r in mp_type_rows}
            _NUM = {'bigint','int','smallint','tinyint','float','real','decimal','numeric','money','smallmoney'}

            existing_listing_cols = {c.upper() for c in _gc(conn, LISTING_TABLE)}
            set_parts = []
            for mc in mp_needed_cols:
                if mc in existing_listing_cols:
                    continue
                is_num = mp_type_map.get(mc, '') in _NUM
                dtype = "BIGINT NULL" if is_num else "NVARCHAR(200) NULL"
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{mc}] {dtype}")
                except Exception:
                    pass
            # Build single UPDATE that populates all MP cols at once
            set_parts = mp_set_parts(mp_needed_cols, mp_type_map, mp_actual_map,
                                     keep_on_mix=(("RNG_SEG",) if _mix_by_seg else ()))
            # FS-LAR-20: from #lst_mp (+ the deferred GEN_ART_DESC) when built,
            # else / on failure the pre-change view join.
            _pre_src = preresolve(conn, _run, LISTING_TABLE, set_parts, mp_needed_cols, mp_lookup)
            if _pre_src:
                logger.info(
                    f"Part 4 pre-resolve: populated {len(mp_needed_cols)} MP cols on listing"
                    f"{f' from {_pre_src}' if _pre_src == MP_TABLE else ''}: {sorted(mp_needed_cols)}"
                    f"{' + GEN_ART_DESC' if mp_lookup and mp_lookup['desc_done'] else ''}"
                )
            # Now treat all MP cols as "direct" — no more MP join needed
            listing_direct_cols = listing_direct_cols | mp_needed_cols

        # FS-LAR-20: GEN_ART_DESC deferred from Part 3.6 — written here if the
        # pass above did not (only rows still NULL: MIX lines keep 'MIX').
        _desc_src = finish_mp_lookup(conn, _run, LISTING_TABLE, mp_lookup)
        if _desc_src:
            logger.info(f"Part 4 pre-resolve: GEN_ART_DESC populated from {_desc_src}")
        t0 = _time_step("Part 4 pre-resolve (MP → listing cols)", t0)

        mapped_grids = []
        grid_join_specs = []
        for grow in grid_rows:
            gname, gtable = grow[0], grow[1]
            try:
                ghier = json.loads(grow[2]) if isinstance(grow[2], str) else grow[2]
            except Exception:
                continue
            if not _table_exists(conn, gtable):
                continue

            gcols = _get_columns(conn, gtable)
            available = [c for c in src_cols if c in gcols]
            if not available:
                continue

            # Build join: hierarchy cols from listing directly (MP cols now
            # pre-populated onto listing in pre-resolve step, so always direct)
            join_parts = []
            can_join = True
            for hc in ghier:
                hcu = hc.upper()
                if hcu in listing_direct_cols:
                    # Both sides are BIGINT → no TRY_CAST needed (preserves index seek)
                    join_parts.append(f"L.[{hcu}] = G.[{hc}]")
                else:
                    can_join = False
                    break

            if not can_join:
                logger.info(f"Part 4: {gname} skipped — {ghier} not resolvable")
                continue

            # Prefix: MJ_RNG_SEG→RNG_SEG, MJ_CLR→CLR, MJ→MJ
            prefix = gname.upper()
            if prefix.startswith("MJ_"):
                prefix = prefix[3:]

            for c in available:
                new_col = f"{prefix}_{c}"
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{new_col}] FLOAT NULL")
                except Exception:
                    pass
            grid_join_specs.append(grid_join_spec(gname, gtable, ghier, available))

        # FS-LAR-22 (rule LST_GRID_JOIN_SINGLE_PASS, default off): one UPDATE
        # with a LEFT JOIN per grid, each column written only where its grid
        # matched; else the per-grid INNER JOIN UPDATE as before.
        mapped_grids, _gj_mode, _gj_times = apply_grid_joins(
            conn, _run, LISTING_TABLE, grid_join_specs,
            single_pass=rule_flag("LST_GRID_JOIN_SINGLE_PASS", False),
        )
        _gj_by_name = {s["grid"]: s for s in grid_join_specs}
        for _label, _dt, _ok in _gj_times:
            _s = _gj_by_name.get(_label)
            if _s is None:
                logger.info(
                    f"Part 4: {_label} → {[nc for s in grid_join_specs for nc, _ in s['cols']]} — {_dt}s")
                step_timings.append({"step": f"Part 4 [{_label}]", "seconds": _dt})
            elif _ok:
                logger.info(f"Part 4: {_label} → {[nc for nc, _ in _s['cols']]} [direct, join on {_s['hier']}] — {_dt}s")
                step_timings.append({"step": f"Part 4 [{_label}]", "seconds": _dt})
            else:
                step_timings.append({"step": f"Part 4 [{_label}] FAILED", "seconds": _dt})

        t0 = _time_step("Part 4a (Grid column joins)", t0)

        # ── Parts 4b–4d in one pass — FS-LAR-23, rule LST_OPT_CALC_SINGLE_PASS
        # (default off). Same ALTERs in the same order, then ONE UPDATE whose
        # CROSS APPLY layers reproduce today's statement order (PER_OPT_SALE
        # from the pre-override ACS_D; OPT_MBQ from the overridden one; the
        # hold suppression on the freshly merged SEG). Any refusal or failure
        # → the per-step code below, unchanged.
        _opt_single_done = False
        if rule_flag("LST_OPT_CALC_SINGLE_PASS", False):
            try:
                _oc_ctx, _oc_block = plan_opt_calc(
                    conn, LISTING_TABLE, table_exists=_table_exists, get_columns=_get_columns,
                    age_threshold=req.age_threshold, hold_days=req.hold_days,
                    excess_multiplier=req.excess_multiplier, skip_hold_upc=req.skip_hold_upc,
                    apply_hold_seg_app=req.apply_hold_seg_app, apply_hold_seg_gm=req.apply_hold_seg_gm,
                    one_growth=_one_growth,
                )
            except Exception as _oc_err:
                _oc_ctx, _oc_block = None, f"planning failed: {str(_oc_err)[:150]}"
            if _oc_block:
                logger.warning(f"Part 4b–4d: single pass not possible ({_oc_block}) — per-step updates")
            else:
                for _oc_sql in opt_calc_alters(_oc_ctx, _get_columns(conn, LISTING_TABLE), LISTING_TABLE):
                    try:
                        _run(conn, _oc_sql)
                    except Exception:
                        pass  # column exists
                try:
                    _oc = run_opt_calc_single_pass(conn, _run, LISTING_TABLE, _oc_ctx)
                    _opt_single_done = True
                except Exception as _oc_err:
                    logger.warning(f"Part 4b–4d: single pass failed ({str(_oc_err)[:200]}) — per-step updates")
                    try:
                        conn.rollback()
                    except Exception:
                        pass
            if _opt_single_done:
                if _oc_ctx["opt"]:
                    logger.info(f"Part 4b: PER_OPT_SALE from {_oc_ctx['opt']['grid']} [single pass]")
                if _oc_ctx["md"]:
                    logger.info(f"Part 4c: ACS_D overridden by {_oc_ctx['md']['table']}.{_oc_ctx['md']['col']} "
                                f"for {_oc.get('md_rows', 0)} rows [single pass]")
                if "suppressed" in _oc:
                    if _oc_ctx["seg_src"]:
                        logger.info(f"Part 4c (FS-05): SEG merged from {_oc_ctx['seg_src']} via {SEG_TABLE} "
                                    f"(MAJ_CAT grain) [single pass]")
                    else:
                        logger.warning(
                            "Part 4c (FS-05): no MAJ_CAT→SEG source found "
                            "(vw_master_product / VW_ET_MSA_STK_WITH_MASTER) — "
                            "SEG toggles cannot suppress")
                    logger.info(
                        f"Part 4c (FS-05): hold suppressed on {_oc['suppressed']} rows "
                        f"(skip_hold_upc={req.skip_hold_upc}, "
                        f"apply_hold_seg_app={req.apply_hold_seg_app}, "
                        f"apply_hold_seg_gm={req.apply_hold_seg_gm}); "
                        f"E-04 unsuppressable: ST_STATUS blank={_oc['st_blank']}, "
                        f"SEG blank={_oc['seg_blank']}"
                    )
                logger.info(f"Part 4c: OPT_MBQ(ACS_D+ALC_D) + OPT_REQ + OPT_MBQ_WH(hold={int(req.hold_days or 0)}d) "
                            f"+ OPT_REQ_WH + OPT_REQ_ROD(I_ROD-aware) + MAX_DAILY_SALE [single pass]")
                logger.info(f"Part 4d: ART_EXCESS calculated (total excess={_oc['exc_sum']:.0f}, "
                            f"MIX rows skipped) [single pass]")
                t0 = _time_step("Part 4b–4d (PER_OPT_SALE … ART_EXCESS, single pass)", t0)

        if not _opt_single_done:
            # ── Part 4b: PER_OPT_SALE from the grid flagged use_for_opt_sale ──
            listing_cols = _get_columns(conn, LISTING_TABLE)
            has_dpn  = "ACS_D"  in listing_cols
            has_sald = "ALC_D" in listing_cols
            opt_grid_row = conn.execute(text("""
                SELECT TOP 1 grid_name FROM [ARS_GRID_BUILDER]
                WHERE ISNULL(use_for_opt_sale, 0) = 1 AND UPPER(status) = 'ACTIVE'
                ORDER BY seq ASC
            """)).fetchone()
            if opt_grid_row and has_dpn and has_sald:
                opt_prefix = opt_grid_row[0].upper()
                if opt_prefix.startswith("MJ_"):
                    opt_prefix = opt_prefix[3:]
                opt_mbq  = f"{opt_prefix}_MBQ"
                opt_disp = f"{opt_prefix}_DISP_Q"
                if opt_mbq in listing_cols and opt_disp in listing_cols:
                    if "PER_OPT_SALE" not in listing_cols:
                        try:
                            _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [PER_OPT_SALE] FLOAT NULL")
                        except Exception:
                            pass
                    if _one_growth and {"ACS_D_BASE", "ACS_GR"} <= {c.upper() for c in listing_cols}:
                        # One growth number ON: options counted with ACS_D_BASE and
                        # the display growth taken out of the grid MBQ (the grown
                        # ACS_D already carries it) — same value as OFF where GR = 1.
                        _pos_sql = one_growth.per_opt_sale_growth_expr(
                            "[" + opt_mbq + "]", "[" + opt_disp + "]", "[ALC_D]",
                            "ISNULL([ACS_D_BASE], [ACS_D])", "[ACS_GR]")
                        _run(conn, f"UPDATE [{LISTING_TABLE}] SET [PER_OPT_SALE] = {_pos_sql}")
                        logger.info(f"Part 4b: PER_OPT_SALE from {opt_grid_row[0]} (one growth number: ACS_D_BASE, MBQ − DISP × GR)")
                    else:
                        _run(conn, f"""
                            UPDATE [{LISTING_TABLE}] SET [PER_OPT_SALE] = ROUND(CASE
                                WHEN ISNULL([{opt_disp}],0) = 0 OR ISNULL([ALC_D],0) = 0 THEN 0
                                ELSE ((ISNULL([{opt_mbq}],0) - ISNULL([{opt_disp}],0))
                                       / NULLIF([{opt_disp}],0) * ISNULL([ACS_D],0)) / NULLIF([ALC_D],0)
                            END, 2)
                        """)
                        logger.info(f"Part 4b: PER_OPT_SALE from {opt_grid_row[0]}")

            t0 = _time_step("Part 4b (PER_OPT_SALE)", t0)

            # ── Part 4c: OPT_MBQ + OPT_REQ (moved here from Part 5 — needed for excess calc) ──
            listing_cols = _get_columns(conn, LISTING_TABLE)
            sale_col = None
            for c in listing_cols:
                if ("L-7" in c.upper() or "L_7" in c.upper()) and "SALE" in c.upper() and "7" in c:
                    sale_col = c
                    break
            if not sale_col:
                for c in listing_cols:
                    if c.upper().startswith("L-7") or c.upper().startswith("L_7"):
                        sale_col = c
                        break

            for col in ["OPT_MBQ", "OPT_REQ", "EXCESS_STK"]:
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
                except Exception:
                    pass

            # ── Part 4c pre: ACS_D override from MANUAL_DENSITY (article-level) ──
            # If MANUAL_DENSITY > 0 at OPT grain, override ACS_D for that OPT.
            # Try ARS_CALC_ST_ART first (rebuilt in full mode), then fall back
            # to Master_ALC_INPUT_ST_ART directly (works even in listing-only mode).
            # Also handles legacy column name MANUAL_MBQ (before migration).
            _dpn_override_done = False
            for _src_tbl in ["ARS_CALC_ST_ART", "Master_ALC_INPUT_ST_ART"]:
                if _dpn_override_done or not _table_exists(conn, _src_tbl):
                    continue
                _src_cols = _get_columns(conn, _src_tbl)
                # Find the column: MANUAL_DENSITY (new) or MANUAL_MBQ (legacy)
                _md_col = "MANUAL_DENSITY" if "MANUAL_DENSITY" in _src_cols else (
                          "MANUAL_MBQ" if "MANUAL_MBQ" in _src_cols else None)
                if not _md_col:
                    continue
                # Build join: WERKS=ST_CD + MAJ_CAT [+ GEN_ART_NUMBER] [+ CLR]
                _art_join = "L.[WERKS] = A.[ST_CD] AND L.[MAJ_CAT] = A.[MAJ_CAT]"
                # Article key: GEN_ART_NUMBER or 10_DIGIT or ART_NUMBER
                _art_key = next((c for c in ["GEN_ART_NUMBER", "10_DIGIT", "ART_NUMBER", "ARTICLE_NUMBER"] if c in _src_cols), None)
                if _art_key:
                    if _art_key == "GEN_ART_NUMBER":
                        _art_join += f" AND L.[GEN_ART_NUMBER] = A.[{_art_key}]"
                    else:
                        _art_join += f" AND L.[GEN_ART_NUMBER] = TRY_CAST(TRY_CAST(A.[{_art_key}] AS FLOAT) AS BIGINT)"
                if "CLR" in _src_cols:
                    _art_join += " AND L.[CLR] = A.[CLR]"
                try:
                    _run(conn, f"""
                        UPDATE L SET L.[ACS_D] = TRY_CAST(A.[{_md_col}] AS FLOAT)
                        FROM [{LISTING_TABLE}] L
                        INNER JOIN [{_src_tbl}] A WITH (NOLOCK) ON {_art_join}
                        WHERE ISNULL(TRY_CAST(A.[{_md_col}] AS FLOAT), 0) > 0
                    """)
                    _cnt = conn.execute(text(
                        f"SELECT COUNT(*) FROM [{LISTING_TABLE}] L "
                        f"INNER JOIN [{_src_tbl}] A WITH (NOLOCK) ON {_art_join} "
                        f"WHERE ISNULL(TRY_CAST(A.[{_md_col}] AS FLOAT), 0) > 0"
                    )).scalar() or 0
                    logger.info(f"Part 4c: ACS_D overridden by {_src_tbl}.{_md_col} for {_cnt} rows")
                    _dpn_override_done = True
                except Exception as e:
                    logger.warning(f"Part 4c: {_src_tbl}.{_md_col} → ACS_D override failed: {str(e)[:150]}")

            listing_cols = _get_columns(conn, LISTING_TABLE)
            has_auto    = "AUTO_GEN_ART_SALE" in listing_cols
            has_age     = "AGE" in listing_cols
            has_per_opt = "PER_OPT_SALE" in listing_cols
            if sale_col and "ACS_D" in listing_cols:
                l7_daily   = f"(ISNULL(TRY_CAST([{sale_col}] AS FLOAT), 0) / 7.0)"
                auto_daily = "ISNULL([AUTO_GEN_ART_SALE], 0)" if has_auto else "0"
                per_opt    = "ISNULL([PER_OPT_SALE], 0)"    if has_per_opt else "0"

                def _sql_max(*exprs):
                    values = ", ".join(f"({e})" for e in exprs)
                    return f"(SELECT MAX(v) FROM (VALUES {values}) T(v))"

                default_rate = _sql_max(l7_daily, auto_daily) if has_auto else l7_daily
                new_rate = _sql_max(per_opt, l7_daily, auto_daily)

                # Use "new article" rate (includes PER_OPT_SALE) when:
                #   AGE < threshold  OR  AGE is NULL/blank/0 (unknown = treat as new)
                # Effective AGE = 0 (treat as new) when STK_TTL<=0 AND L-7 sale<=0
                # (no stock + no recent sale → fresh / about-to-dispatch OPT).
                if has_age:
                    eff_age = (
                        "CASE "
                        f"WHEN ISNULL([STK_TTL], 0) <= 0 AND ISNULL(TRY_CAST([{sale_col}] AS FLOAT), 0) <= 0 THEN 0 "
                        "ELSE ISNULL([AGE], 0) "
                        "END"
                    )
                    rate_expr = (
                        f"CASE WHEN ({eff_age}) < {int(req.age_threshold)} "
                        f"THEN {new_rate} ELSE {default_rate} END"
                    )
                else:
                    rate_expr = new_rate
                    eff_age = None  # used by MAX_DAILY_SALE branching below

                # OPT_MBQ = ACS_D + rate × ALC_D
                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [OPT_MBQ] = ROUND(ISNULL([ACS_D], 0) + ({rate_expr}) * ISNULL([ALC_D], 0), 0)
                """)
                # OPT_REQ = MAX(0, OPT_MBQ - STK_TTL)
                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [OPT_REQ] = CASE
                        WHEN ISNULL([OPT_MBQ], 0) - ISNULL([STK_TTL], 0) > 0
                        THEN ROUND(ISNULL([OPT_MBQ], 0) - ISNULL([STK_TTL], 0), 0)
                        ELSE 0 END
                """)

                # OPT_MBQ_WH = ACS_D + rate × (ALC_D + HOLD_DAYS) — "With Hold"
                # OPT_REQ_WH = MAX(0, OPT_MBQ_WH - STK_TTL)
                for col in ["OPT_MBQ_WH", "OPT_REQ_WH"]:
                    try:
                        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{col}] FLOAT NULL")
                    except Exception:
                        pass
                # HOLD_DAYS applies ONLY to OPT_TYPE='TBL' (zero-stock + MSA available —
                # the dispatch warrants a one-shot warehouse buffer alongside the display
                # set, regardless of whether the article is new or an existing one that
                # depleted to zero).  For RL/TBC/MIX rows, OPT_MBQ_WH = OPT_MBQ (no hold).
                hold = int(req.hold_days or 0)
                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [OPT_MBQ_WH] = ROUND(ISNULL([ACS_D], 0) + ({rate_expr})
                        * (ISNULL([ALC_D], 0) + CASE WHEN ISNULL([OPT_TYPE], '') = 'TBL' THEN {hold} ELSE 0 END), 0)
                """)

                # ── FS-05: hold-suppression source layer ────────────────────
                # suppress(row) = (skip_hold_upc AND ST_STATUS='UPC')
                #              OR (NOT apply_hold_seg_app AND SEG='APP')
                #              OR (NOT apply_hold_seg_gm  AND SEG='GM')
                # Suppressed rows never receive the TBL hold-days uplift:
                # OPT_MBQ_WH = OPT_MBQ, so the OPT_REQ_WH computed below mirrors
                # OPT_REQ automatically — the option is budgeted like RL/TBC
                # from the start (BR-10). NULL ST_STATUS/SEG never suppresses
                # (E-04). Runs between the OPT_MBQ_WH and OPT_REQ_WH updates by
                # design.
                _suppress_parts = []
                if req.skip_hold_upc:
                    _suppress_parts.append(
                        "UPPER(LTRIM(RTRIM(CAST(ISNULL([ST_STATUS],'') "
                        "AS NVARCHAR(50))))) = 'UPC'")
                if not req.apply_hold_seg_app:
                    _suppress_parts.append(
                        "UPPER(LTRIM(RTRIM(CAST(ISNULL([SEG],'') "
                        "AS NVARCHAR(50))))) = 'APP'")
                if not req.apply_hold_seg_gm:
                    _suppress_parts.append(
                        "UPPER(LTRIM(RTRIM(CAST(ISNULL([SEG],'') "
                        "AS NVARCHAR(50))))) = 'GM'")
                if _suppress_parts:
                    # SEG lookup at MAJ_CAT grain — vw_master_product first,
                    # MSA source view as fallback. Deliberately NOT the MSA SEG
                    # column (pre-filtered to APP/GM at MSA Step 4 and not
                    # projected by Stage B) — FS-04(2).
                    try:
                        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [SEG] NVARCHAR(50) NULL")
                    except Exception:
                        pass  # column may already exist
                    _seg_src = next(
                        (t for t in ("vw_master_product", "VW_ET_MSA_STK_WITH_MASTER")
                         if _table_exists(conn, t)
                         and {"MAJ_CAT", "SEG"} <= {c.upper() for c in _get_columns(conn, t)}),
                        None,
                    )
                    if _seg_src and _mp_once and apply_seg_from_lookup(conn, _run, LISTING_TABLE, _seg_src):
                        # FS-LAR-20: same aggregate and join, from #lst_seg.
                        logger.info(f"Part 4c (FS-05): SEG merged from {_seg_src} via {SEG_TABLE} (MAJ_CAT grain)")
                    elif _seg_src:
                        _run(conn, f"""
                            UPDATE L SET L.[SEG] = S.[SEG]
                            FROM [{LISTING_TABLE}] L
                            INNER JOIN (
                                SELECT [MAJ_CAT],
                                       MAX(LTRIM(RTRIM(CAST([SEG] AS NVARCHAR(50))))) AS SEG
                                FROM [{_seg_src}] WITH (NOLOCK)
                                WHERE [MAJ_CAT] IS NOT NULL AND [SEG] IS NOT NULL
                                GROUP BY [MAJ_CAT]
                            ) S ON LTRIM(RTRIM(CAST(L.[MAJ_CAT] AS NVARCHAR(200))))
                                 = LTRIM(RTRIM(CAST(S.[MAJ_CAT] AS NVARCHAR(200))))
                        """)
                        logger.info(f"Part 4c (FS-05): SEG merged from {_seg_src} (MAJ_CAT grain)")
                    else:
                        logger.warning(
                            "Part 4c (FS-05): no MAJ_CAT→SEG source found "
                            "(vw_master_product / VW_ET_MSA_STK_WITH_MASTER) — "
                            "SEG toggles cannot suppress")
                    _supp_res = conn.execute(text(f"""
                        UPDATE [{LISTING_TABLE}]
                        SET [OPT_MBQ_WH] = [OPT_MBQ]
                        WHERE ({' OR '.join(_suppress_parts)})
                    """))
                    conn.commit()
                    # E-04: rows with NULL/blank attributes are never suppressed —
                    # log the counts so a silent mismatch is visible per run.
                    try:
                        _null_status = conn.execute(text(
                            f"SELECT COUNT(*) FROM [{LISTING_TABLE}] "
                            f"WHERE LTRIM(RTRIM(CAST(ISNULL([ST_STATUS],'') AS NVARCHAR(50)))) = ''"
                        )).scalar() or 0
                        _null_seg = conn.execute(text(
                            f"SELECT COUNT(*) FROM [{LISTING_TABLE}] "
                            f"WHERE LTRIM(RTRIM(CAST(ISNULL([SEG],'') AS NVARCHAR(50)))) = ''"
                        )).scalar() or 0
                        logger.info(
                            f"Part 4c (FS-05): hold suppressed on "
                            f"{_supp_res.rowcount} rows "
                            f"(skip_hold_upc={req.skip_hold_upc}, "
                            f"apply_hold_seg_app={req.apply_hold_seg_app}, "
                            f"apply_hold_seg_gm={req.apply_hold_seg_gm}); "
                            f"E-04 unsuppressable: ST_STATUS blank={_null_status}, "
                            f"SEG blank={_null_seg}"
                        )
                    except Exception:
                        pass

                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [OPT_REQ_WH] = CASE
                        WHEN ISNULL([OPT_MBQ_WH], 0) - ISNULL([STK_TTL], 0) > 0
                        THEN ROUND(ISNULL([OPT_MBQ_WH], 0) - ISNULL([STK_TTL], 0), 0)
                        ELSE 0 END
                """)

                # ── FS-10 / BR-16: OPT_REQ_ROD — I_ROD-aware requirement ────
                # OPT_REQ / OPT_REQ_WH are single-round figures. I_ROD says how
                # many rounds the store is entitled to, and the engine's per-round
                # need already honours it at size grain
                # (rule_engine_per_opt.py:835-841). This column is the OPT-level
                # mirror of that same target at r = I_ROD, so the eligibility gate
                # admits exactly the options the waterfall can still ship to.
                #
                #   TBL   → OPT_MBQ_WH + (I_ROD − 1) × OPT_MBQ − STK_TTL
                #   other → I_ROD × OPT_MBQ − STK_TTL
                #
                # TBL counts the hold-days buffer ONCE (mirrors per_opt:837) —
                # I_ROD × OPT_MBQ_WH would multiply hold_days by the round count
                # and inflate every TBL option. NULLIF(I_ROD,0) treats a missing/
                # zero I_ROD as one round instead of a negative entitlement.
                # Safe here: OPT_MBQ/OPT_MBQ_WH are set just above, OPT_TYPE in
                # Part 3.6 and I_ROD in Part 3.5a.
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [OPT_REQ_ROD] FLOAT NULL")
                except Exception:
                    pass
                _rod_target = (
                    "CASE WHEN ISNULL([OPT_TYPE], '') = 'TBL' "
                    "     THEN ISNULL([OPT_MBQ_WH], 0) "
                    "          + (ISNULL(NULLIF([I_ROD], 0), 1) - 1) * ISNULL([OPT_MBQ], 0) "
                    "     ELSE ISNULL(NULLIF([I_ROD], 0), 1) * ISNULL([OPT_MBQ], 0) "
                    "END - ISNULL([STK_TTL], 0)"
                )
                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [OPT_REQ_ROD] = CASE
                        WHEN ({_rod_target}) > 0 THEN ROUND(({_rod_target}), 0)
                        ELSE 0 END
                """)
                # MAX_DAILY_SALE — same eff_age branching as the OPT_MBQ rate:
                #   eff_age < threshold → MAX(PER_OPT_SALE, L-7/7, AUTO_GEN_ART_SALE)
                #   else                → MAX(L-7/7, AUTO_GEN_ART_SALE)
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [MAX_DAILY_SALE] FLOAT NULL")
                except Exception:
                    pass
                auto_expr = "ISNULL([AUTO_GEN_ART_SALE], 0)" if has_auto else "0"
                new_mds     = _sql_max(per_opt, l7_daily, auto_expr) if has_auto else _sql_max(per_opt, l7_daily)
                default_mds = _sql_max(l7_daily, auto_expr)          if has_auto else l7_daily
                if has_age and eff_age is not None:
                    mds_expr = (
                        f"CASE WHEN ({eff_age}) < {int(req.age_threshold)} "
                        f"THEN {new_mds} ELSE {default_mds} END"
                    )
                else:
                    mds_expr = new_mds
                _run(conn, f"""
                    UPDATE [{LISTING_TABLE}]
                    SET [MAX_DAILY_SALE] = ROUND({mds_expr}, 3)
                """)

                logger.info(f"Part 4c: OPT_MBQ(ACS_D+ALC_D) + OPT_REQ + OPT_MBQ_WH(hold={hold}d) "
                            f"+ OPT_REQ_WH + OPT_REQ_ROD(I_ROD-aware) + MAX_DAILY_SALE")

            t0 = _time_step("Part 4c (OPT_MBQ + OPT_REQ + OPT_MBQ_WH + MAX_DAILY_SALE)", t0)

            # ── Part 4d: ART_EXCESS = MAX(0, STK_TTL - eff_mult × OPT_MBQ), skip MIX ──
            # eff_mult = MAX(I_ROD, excess_multiplier). An OPT already configured with N
            # replen rounds carries N × OPT_MBQ of planned stock — only stock above that
            # threshold is true "excess" available for redistribution.
            try:
                _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [ART_EXCESS] FLOAT NULL")
            except Exception:
                pass
            eff_mult = (
                f"CASE WHEN ISNULL(TRY_CAST([I_ROD] AS FLOAT), 0) > {req.excess_multiplier} "
                f"THEN TRY_CAST([I_ROD] AS FLOAT) "
                f"ELSE {req.excess_multiplier} END"
            )
            _run(conn, f"""
                UPDATE [{LISTING_TABLE}]
                SET [ART_EXCESS] = CASE
                    WHEN ISNULL([OPT_TYPE],'') = 'MIX' THEN 0
                    WHEN ISNULL([STK_TTL],0) - ({eff_mult}) * ISNULL([OPT_MBQ],0) > 0
                    THEN ROUND(ISNULL([STK_TTL],0) - ({eff_mult}) * ISNULL([OPT_MBQ],0), 0)
                    ELSE 0 END
            """)
            # Also set overall EXCESS_STK (same formula, visible in output)
            _run(conn, f"""
                UPDATE [{LISTING_TABLE}]
                SET [EXCESS_STK] = [ART_EXCESS]
            """)
            art_excess_sum = conn.execute(text(f"SELECT SUM([ART_EXCESS]) FROM [{LISTING_TABLE}]")).scalar() or 0
            logger.info(f"Part 4d: ART_EXCESS calculated (total excess={art_excess_sum:.0f}, MIX rows skipped)")

            t0 = _time_step("Part 4d (ART_EXCESS + EXCESS_STK)", t0)

        # ── Part 4e: Per-grid stock deduction + REQ calc ────────────────
        # Sec-grids (FAB, MACRO_MVGR, …):
        #   1. Aggregate ART_EXCESS by that grid's hierarchy keys.
        #   2. Deduct from {prefix}_STK_TTL (clamped to 0).
        #   3. REQ = MAX(0, {prefix}_MBQ - deducted_{prefix}_STK_TTL).
        # MJ only (conservative cap, since MJ_REQ is the binding budget downstream):
        #   1. Snapshot raw stock to MJ_STK_TTL_ORIG (used later by the growth-lift block).
        #   2. MJ_REQ_WITH_EXC = MAX(0, MJ_MBQ - raw_STK_TTL)        (excess treated as in-stock)
        #   3. MJ_REQ_NO_EXC   = MAX(0, MJ_MBQ - deducted_STK_TTL)   (excess stripped from stock)
        #   4. MJ_REQ = MAX(0, MIN(WITH_EXC, NO_EXC)).
        # Part 4 rewrites STK_TTL fresh on every rebuild, so deduction is idempotent.
        #
        # The grid list stays dynamic (mapped_grids + ARS_GRID_BUILDER keys).
        # The SQL lives in listing_grid_req: one pass over only the excess rows
        # plus one UPDATE for every grid (rule LST_GRID_REQ_SINGLE_PASS, default
        # OFF until the real-data A/B passes), or the legacy two-full-passes-
        # per-grid statement — same
        # expressions either way, and any single-pass failure falls back to
        # legacy for the grids not yet written.
        listing_cols = _get_columns(conn, LISTING_TABLE)
        grid_req_specs = []
        for gname in mapped_grids:
            prefix = grid_prefix(gname)
            mbq_col = f"{prefix}_MBQ"
            stk_col = f"{prefix}_STK_TTL"
            req_col = f"{prefix}_REQ"

            if mbq_col not in listing_cols or stk_col not in listing_cols:
                continue
            if req_col not in listing_cols:
                try:
                    _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{req_col}] FLOAT NULL")
                except Exception:
                    pass

            # Determine hierarchy columns for this grid (for GROUP BY)
            grid_row = conn.execute(text("""
                SELECT hierarchy_columns FROM [ARS_GRID_BUILDER]
                WHERE grid_name = :gn
            """), {"gn": gname}).fetchone()
            if not grid_row:
                continue
            try:
                ghier = json.loads(grid_row[0]) if isinstance(grid_row[0], str) else grid_row[0]
            except Exception:
                continue

            if prefix == "MJ":
                # Ensure audit columns exist (idempotent across rebuilds).
                for _col in ("MJ_STK_TTL_ORIG", "MJ_REQ_WITH_EXC", "MJ_REQ_NO_EXC"):
                    try:
                        _run(conn, f"ALTER TABLE [{LISTING_TABLE}] ADD [{_col}] FLOAT NULL")
                    except Exception:
                        pass

            grid_req_specs.append(grid_spec(gname, ghier, listing_cols))

        req_log, grid_req_mode = apply_grid_excess_req(
            conn, _run, LISTING_TABLE, grid_req_specs,
            single_pass=rule_flag("LST_GRID_REQ_SINGLE_PASS", False),
        )
        if req_log:
            logger.info(f"Part 4e: REQ with excess deduction: {req_log} [mode={grid_req_mode}]")

        # ART_EXCESS retained on listing for audit/UI — drives the deduction above
        # and remains queryable via the public EXCESS_STK alias.

        logger.info(f"Part 4 complete: {len(mapped_grids)} grids: {', '.join(mapped_grids)}")
        t0 = _time_step("Part 4e (Per-grid REQ with excess deduction)", t0)

        # ── PART 5: All moved earlier ──────────────────────────────────
        # OPT_MBQ/OPT_REQ/EXCESS_STK → Part 4c/4d
        # MSA_FNL_Q + VAR_COUNT + VAR_FNL_COUNT → Part 3.55

        # Additional indexes (WERKS-only, RDC)
        try:
            _run(conn, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_RDC ON [{LISTING_TABLE}]([RDC])")
        except Exception:
            pass
        t0 = _time_step("Part 5 (Final indexes)", t0)

    # ── Auto-create ARS_STORE_RANKING (before working table) ──────────
    RANK_TABLE = "ARS_STORE_RANKING"
    rank_rows = 0
    rw = float(req.req_weight or 0.4)
    fw = float(req.fill_weight or 0.6)

    # ── Manual store priority override ────────────────────────────────
    # MANUAL_ST_PRIORITY on the store master (Master_ALC_INPUT_ST_MASTER,
    # keyed by ST_CD = WERKS) lets ops pin a store's ST_RANK. A positive
    # integer P pins that store to ST_RANK = P inside every MAJ_CAT it is
    # listed in; NULL/0/blank/negative means "rank me by score as usual".
    # Non-manual stores keep their score order but shift into the smallest
    # rank numbers NOT occupied by a pinned store (literal + skip-used-slots).
    # Self-heal the column so it survives store-master re-uploads.
    ST_MASTER_TBL = "Master_ALC_INPUT_ST_MASTER"
    has_manual = False
    try:
        with de.connect() as mc:
            if _table_exists(mc, ST_MASTER_TBL):
                st_cols_up = {c.upper() for c in _get_columns(mc, ST_MASTER_TBL)}
                if "MANUAL_ST_PRIORITY" not in st_cols_up:
                    _run(mc, f"ALTER TABLE [{ST_MASTER_TBL}] ADD [MANUAL_ST_PRIORITY] INT NULL")
                    logger.info(f"Added MANUAL_ST_PRIORITY column to {ST_MASTER_TBL}")
                has_manual = True
    except Exception as e:
        logger.warning(f"MANUAL_ST_PRIORITY ensure on {ST_MASTER_TBL} failed: {e}")

    if has_manual:
        manual_join = f"LEFT JOIN [{ST_MASTER_TBL}] SM WITH (NOLOCK) ON SM.[ST_CD] = L.[WERKS]"
        # Only positive integers count as a manual pin; anything else → NULL (auto).
        manual_expr = ("CASE WHEN MAX(ISNULL(SM.[MANUAL_ST_PRIORITY],0)) > 0 "
                       "THEN MAX(ISNULL(SM.[MANUAL_ST_PRIORITY],0)) ELSE NULL END")
    else:
        manual_join = ""
        manual_expr = "CAST(NULL AS INT)"

    try:
        with de.connect() as rc:
            _run(rc, f"IF OBJECT_ID('{RANK_TABLE}','U') IS NOT NULL DROP TABLE [{RANK_TABLE}]")
            _run(rc, f"""
                ;WITH StoreAgg AS (
                    SELECT
                        L.[MAJ_CAT], L.[WERKS], MAX(L.[RDC]) AS RDC,
                        MAX(ISNULL(L.[MJ_REQ], 0))      AS MJ_REQ,
                        MAX(ISNULL(L.[MJ_MBQ], 0))      AS MJ_MBQ,
                        MAX(ISNULL(L.[MJ_STK_TTL], 0))  AS MJ_STK,
                        MAX(ISNULL(L.[ACS_D], 0))       AS ACS_D,
                        CASE WHEN MAX(ISNULL(L.[MJ_MBQ],0)) = 0 THEN 0
                             ELSE ROUND(MAX(ISNULL(L.[MJ_STK_TTL],0)) / NULLIF(MAX(L.[MJ_MBQ]),0), 4)
                        END AS FILL_RATE,
                        {manual_expr} AS MANUAL_PRI
                    FROM [{LISTING_TABLE}] L
                    {manual_join}
                    WHERE ISNULL(L.[OPT_TYPE],'') NOT IN ('MIX','L')
                    GROUP BY L.[MAJ_CAT], L.[WERKS]
                ),
                Ranked AS (
                    SELECT *,
                        DENSE_RANK() OVER (PARTITION BY MAJ_CAT ORDER BY MJ_REQ ASC)     AS REQ_RANK,
                        DENSE_RANK() OVER (PARTITION BY MAJ_CAT ORDER BY FILL_RATE DESC)  AS FILL_RANK
                    FROM StoreAgg
                ),
                Scored AS (
                    SELECT *, ROUND(REQ_RANK * {rw} + FILL_RANK * {fw}, 2) AS W_SCORE
                    FROM Ranked
                ),
                Tagged AS (
                    -- Winning manual row per (MAJ_CAT, MANUAL_PRI): best W_SCORE keeps
                    -- the pinned slot. Duplicate manual values and non-manual rows get
                    -- IS_MANUAL=0 and are placed by score into the free slots below.
                    SELECT *,
                        CASE WHEN MANUAL_PRI IS NOT NULL
                                  AND ROW_NUMBER() OVER (PARTITION BY MAJ_CAT, MANUAL_PRI
                                                         ORDER BY W_SCORE DESC, WERKS ASC) = 1
                             THEN 1 ELSE 0 END AS IS_MANUAL,
                        -- Score-only rank (ignores manual pins). Audit column so ops
                        -- can compare the final ST_RANK against what pure W_SCORE gives.
                        ROW_NUMBER() OVER (PARTITION BY MAJ_CAT
                            ORDER BY W_SCORE DESC, WERKS ASC) AS AUTO_ST_RANK
                    FROM Scored
                ),
                AutoRows AS (
                    SELECT *,
                        ROW_NUMBER() OVER (PARTITION BY MAJ_CAT ORDER BY W_SCORE DESC, WERKS ASC) AS auto_seq
                    FROM Tagged
                    WHERE IS_MANUAL = 0
                ),
                Counts AS (
                    SELECT MAJ_CAT, COUNT(*) AS n_rows FROM Tagged GROUP BY MAJ_CAT
                ),
                Nums AS (
                    SELECT TOP (5000) ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS n
                    FROM sys.all_objects a CROSS JOIN sys.all_objects b
                ),
                FreeSlots AS (
                    -- Rank numbers 1..n_rows not taken by a pinned store, numbered
                    -- ascending. The k-th free slot receives the k-th best non-manual
                    -- store. n_rows is always enough: pins within 1..n_rows are exactly
                    -- the numbers removed here; any pin > n_rows just leaves extra slots.
                    SELECT c.MAJ_CAT, nums.n,
                           ROW_NUMBER() OVER (PARTITION BY c.MAJ_CAT ORDER BY nums.n) AS free_seq
                    FROM Counts c
                    JOIN Nums nums ON nums.n <= c.n_rows
                    WHERE NOT EXISTS (
                        SELECT 1 FROM Tagged t
                        WHERE t.MAJ_CAT = c.MAJ_CAT AND t.IS_MANUAL = 1 AND t.MANUAL_PRI = nums.n
                    )
                )
                SELECT MAJ_CAT, WERKS, RDC, MJ_REQ, MJ_MBQ, MJ_STK, ACS_D, FILL_RATE,
                       REQ_RANK, FILL_RANK, W_SCORE, MANUAL_PRI, ST_RANK, MANUAL,
                       AUTO_ST_RANK, RANK_DELTA
                INTO [{RANK_TABLE}]
                FROM (
                    SELECT MAJ_CAT, WERKS, RDC, MJ_REQ, MJ_MBQ, MJ_STK, ACS_D, FILL_RATE,
                           REQ_RANK, FILL_RANK, W_SCORE, MANUAL_PRI,
                           MANUAL_PRI AS ST_RANK, CAST(1 AS BIT) AS MANUAL,
                           AUTO_ST_RANK, (AUTO_ST_RANK - MANUAL_PRI) AS RANK_DELTA
                    FROM Tagged WHERE IS_MANUAL = 1
                    UNION ALL
                    SELECT a.MAJ_CAT, a.WERKS, a.RDC, a.MJ_REQ, a.MJ_MBQ, a.MJ_STK, a.ACS_D, a.FILL_RATE,
                           a.REQ_RANK, a.FILL_RANK, a.W_SCORE, a.MANUAL_PRI,
                           fs.n AS ST_RANK, CAST(0 AS BIT) AS MANUAL,
                           a.AUTO_ST_RANK, (a.AUTO_ST_RANK - fs.n) AS RANK_DELTA
                    FROM AutoRows a
                    JOIN FreeSlots fs ON fs.MAJ_CAT = a.MAJ_CAT AND fs.free_seq = a.auto_seq
                ) X
            """)
            rank_rows = rc.execute(text(f"SELECT COUNT(*) FROM [{RANK_TABLE}]")).scalar()
            manual_cnt = rc.execute(text(f"SELECT COUNT(*) FROM [{RANK_TABLE}] WHERE [MANUAL] = 1")).scalar()
            logger.info(f"{RANK_TABLE}: {rank_rows} rows (req_wt={rw}, fill_wt={fw}); "
                        f"manual priority pinned {manual_cnt} store-MAJ_CAT slot(s)")
            # Validation: two stores set to the SAME priority P inside one MAJ_CAT.
            # Both are kept (best W_SCORE holds slot P, the other shifts to the next
            # free slot); surface a warning so the master data can be corrected.
            if has_manual:
                dups = rc.execute(text(f"""
                    SELECT MAJ_CAT, MANUAL_PRI, COUNT(*) AS c
                    FROM [{RANK_TABLE}]
                    WHERE MANUAL_PRI IS NOT NULL
                    GROUP BY MAJ_CAT, MANUAL_PRI
                    HAVING COUNT(*) > 1
                """)).fetchall()
                for mc_name, pri, c in dups[:50]:
                    logger.warning(
                        f"{RANK_TABLE}: MANUAL_ST_PRIORITY={pri} set on {c} stores in "
                        f"MAJ_CAT={mc_name}; kept best by W_SCORE at slot {pri}, "
                        f"other(s) shifted to next free slot"
                    )

            # Populate ST_RANK on ARS_LISTING. ST_RANK is the per-MAJ_CAT
            # store rank computed above (REQ × FILL weighted score). It is
            # NOT used by _stage_a_assign_rank anymore (that's now partitioned
            # per (WERKS, OPT_TYPE), so a per-store rank inside it would be
            # constant). It IS still needed downstream:
            #   • _stage_a_materialize_listed selects [ST_RANK] from the
            #     working table — without this column the query 500s.
            #   • The allocation waterfall uses it as a tiebreaker so two
            #     options with the same OPT_PRIORITY_RANK ship in store-rank
            #     order across MAJ_CATs.
            try:
                rc.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ST_RANK] INT NULL"))
                rc.commit()
            except Exception:
                pass  # column may already exist from a prior run
            _run(rc, f"""
                UPDATE L SET L.[ST_RANK] = R.[ST_RANK]
                FROM [{LISTING_TABLE}] L
                INNER JOIN [{RANK_TABLE}] R
                    ON L.[WERKS] = R.[WERKS] AND L.[MAJ_CAT] = R.[MAJ_CAT]
            """)
            logger.info(f"ST_RANK populated into {LISTING_TABLE}")
    except Exception as e:
        logger.warning(f"{RANK_TABLE} creation failed: {e}")
    t0 = _time_step("Part 6 (Store Ranking)", t0)

    # ── PART 6.6: Materialize eligibility into ELIG_FLAG / ELIG_REASON ─
    # Codifies the legacy Part 7 WHERE clause (listing flag, MSA stock,
    # store demand, display capacity, TBL size coverage) into two columns
    # on ARS_LISTING.  Part 7's filter then collapses to a single column,
    # and the row count for each rejection reason is trivially queryable:
    #     SELECT ELIG_REASON, COUNT(*) FROM ARS_LISTING GROUP BY ELIG_REASON
    #
    # ELIG_FLAG is the conjunctive AND of every applicable gate.  Reason
    # priority below (NOT_LISTED → NO_STOCK → NO_DEMAND → NO_DISPLAY →
    # TBL_SIZE_LT_60) only governs which label a failing row reports; it
    # does not change which rows are eligible.
    try:
        with de.connect() as ec:
            elig_cols_upper = {c.upper() for c in _get_columns(ec, LISTING_TABLE)}
            if "ELIG_FLAG" not in elig_cols_upper:
                ec.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ELIG_FLAG] INT NOT NULL DEFAULT 0"))
                ec.commit()
            if "ELIG_REASON" not in elig_cols_upper:
                ec.execute(text(f"ALTER TABLE [{LISTING_TABLE}] ADD [ELIG_REASON] NVARCHAR(50) NULL"))
                ec.commit()
            elig_cols_upper = {c.upper() for c in _get_columns(ec, LISTING_TABLE)}

            _has_listing = "LISTING"      in elig_cols_upper
            _has_msa     = "MSA_FNL_Q"    in elig_cols_upper
            _has_hold    = "RL_HOLD_QTY"  in elig_cols_upper
            _has_req     = "OPT_REQ_WH"   in elig_cols_upper
            _has_req_rod = "OPT_REQ_ROD"  in elig_cols_upper
            _has_disp    = "MJ_DISP_Q"    in elig_cols_upper
            _has_opttype = "OPT_TYPE"     in elig_cols_upper
            _has_var     = "VAR_COUNT" in elig_cols_upper and "VAR_FNL_COUNT" in elig_cols_upper

            # "1=1" means "gate not applicable" — never fails, never names a reason.
            gate_listed  = "ISNULL(TRY_CAST([LISTING] AS INT), 1) = 1" if _has_listing else "1=1"
            if _has_msa and _has_hold:
                gate_stock = "(ISNULL([MSA_FNL_Q], 0) > 0 OR ISNULL([RL_HOLD_QTY], 0) > 0)"
            elif _has_msa:
                gate_stock = "ISNULL([MSA_FNL_Q], 0) > 0"
            else:
                gate_stock = "1=1"
            # FS-10 — demand gate source column. With use_irod_eligibility the
            # gate tests the full I_ROD entitlement (OPT_REQ_ROD) instead of a
            # single round (OPT_REQ_WH). Falls back to OPT_REQ_WH whenever the
            # column is absent, so replays against older listing tables keep
            # working. MUST stay in lock-step with R05 in rule_engine_new —
            # a disagreement makes Part 7 drop rows on ELIG_FLAG.
            _use_rod = bool(getattr(req, "use_irod_eligibility", False)) and _has_req_rod
            if _use_rod:
                gate_demand = "ISNULL([OPT_REQ_ROD], 0) >= 1"
            elif _has_req:
                gate_demand = "ISNULL([OPT_REQ_WH], 0) >= 1"
            else:
                gate_demand = "1=1"
            gate_display = "ISNULL(TRY_CAST([MJ_DISP_Q] AS FLOAT), 0) > 0" if _has_disp else "1=1"

            _t = float(req.stock_threshold_pct or 0.6)
            _min_sz = int(req.min_size_count or 0)
            # TBL_SIZE_LT_60 is a size COUNT check — off when the run uses the
            # Size CONT % check instead (one at a time, 2026-11-10).
            if _has_var and _has_opttype and _req_size_checks(req)["listing_gate"]:
                _min_sz_rescue = f" OR ISNULL([VAR_FNL_COUNT], 0) >= {_min_sz}" if _min_sz > 0 else ""
                gate_size = (
                    f"(ISNULL([OPT_TYPE], '') != 'TBL' "
                    f"OR ISNULL([VAR_COUNT], 0) = 0 "
                    f"OR CAST(ISNULL([VAR_FNL_COUNT], 0) AS FLOAT) / NULLIF([VAR_COUNT], 0) >= {_t}"
                    f"{_min_sz_rescue})"
                )
            else:
                gate_size = "1=1"

            _run(ec, f"""
                UPDATE [{LISTING_TABLE}] SET
                  [ELIG_REASON] = CASE
                    WHEN NOT ({gate_listed})  THEN 'NOT_LISTED'
                    WHEN NOT ({gate_stock})   THEN 'NO_STOCK'
                    WHEN NOT ({gate_demand})  THEN 'NO_DEMAND'
                    WHEN NOT ({gate_display}) THEN 'NO_DISPLAY'
                    WHEN NOT ({gate_size})    THEN 'TBL_SIZE_LT_60'
                    ELSE 'OK'
                  END,
                  [ELIG_FLAG] = CASE
                    WHEN ({gate_listed}) AND ({gate_stock}) AND ({gate_demand})
                     AND ({gate_display}) AND ({gate_size})
                    THEN 1 ELSE 0
                  END
            """)

            try:
                _run(ec, f"CREATE NONCLUSTERED INDEX IX_{LISTING_TABLE}_ELIG ON [{LISTING_TABLE}]([ELIG_FLAG])")
            except Exception:
                pass

            _diag_rows = ec.execute(text(
                f"SELECT [ELIG_REASON], COUNT(*) FROM [{LISTING_TABLE}] GROUP BY [ELIG_REASON]"
            )).fetchall()
            logger.info(
                f"Part 6.6 eligibility breakdown "
                f"[demand gate = {'OPT_REQ_ROD (I_ROD-aware)' if _use_rod else 'OPT_REQ_WH (1 round)'}]: "
                f"{ {r[0]: r[1] for r in _diag_rows} }"
            )
    except Exception as e:
        logger.warning(f"Part 6.6 (eligibility) failed: {e}")
    t0 = _time_step("Part 6.6 (Eligibility flag)", t0)

    # ── Auto-create ARS_LISTING_WORKING (filtered copy) ───────────────
    working_rows = 0
    try:
        with de.connect() as wc:
            all_cols = _get_columns(wc, LISTING_TABLE)
            all_upper = {c.upper(): c for c in all_cols}
            selected = list(all_cols)
            if selected:
                col_list = ", ".join(f"[{c}]" for c in selected)
                _run(wc, f"IF OBJECT_ID('{FINAL_TABLE}','U') IS NOT NULL DROP TABLE [{FINAL_TABLE}]")

                # All eligibility gates (stock / demand / display / listing /
                # TBL size coverage) are materialized into ELIG_FLAG by Part 6.6
                # above.  When the toggle is OFF we filter here; when ON the
                # working table mirrors ARS_LISTING (audit mode) and downstream
                # readers anchor on ELIG_FLAG = 1 themselves.
                # Audit mode — business rule LST_AUDIT_ALL_TO_WORKING is the
                # source of truth (2026-07-31, migrated from Settings →
                # Application). Legacy app_settings.json value only serves as
                # the fallback default when the rules table is unreachable.
                _legacy_shift = False
                try:
                    from app.api.v1.endpoints.settings import load_app_settings as _load_app_settings
                    _app_cfg = _load_app_settings()
                    _legacy_shift = bool(
                        (_app_cfg.get("application") or {}).get("shift_all_to_working", False)
                    )
                except Exception as _cfg_err:
                    logger.warning(f"shift_all_to_working lookup failed, defaulting OFF: {_cfg_err}")
                shift_all_to_working = rule_flag('LST_AUDIT_ALL_TO_WORKING', _legacy_shift)
                if shift_all_to_working or "ELIG_FLAG" not in all_upper:
                    where_sql = ""
                else:
                    where_sql = "WHERE [ELIG_FLAG] = 1"

                # Growth inputs (used by both paths below).
                growth_pct = float(req.mj_req_growth_pct or 100.0)
                # MJ (always) + every active, non-pivot Grid Builder grid.
                grid_prefixes: List[str] = discover_grid_prefixes(wc)
                lifted_log: List[str] = []

                # FS-LAR-25 (growth part, rule LST_WORKING_CALC_IN_SELECT,
                # default off): the growth columns are expressions of this
                # SELECT INTO — same values, column order and types as the
                # per-prefix ALTER + UPDATE loop below, with zero extra passes.
                # The GH/H, PRI/SEC_CT% and ALLOC_FLAG columns join it when the
                # hierarchy table exists (they read the post-growth REQ, so they
                # only move together with growth).
                growth_in_select = False
                hier_in_select = None      # GH/H plan when computed in the SELECT INTO
                _w_groups: Dict[str, str] = {}
                if rule_flag("LST_WORKING_CALC_IN_SELECT", False):
                    try:
                        _w_hier_cols = (_get_columns(wc, "ARS_GRID_HIERARCHY")
                                        if _table_exists(wc, "ARS_GRID_HIERARCHY") else None)
                        _w_groups = load_grid_groups(wc) if _w_hier_cols is not None else {}
                        _g_sel, _w_info, _g_block = working_select(
                            selected, column_types(wc, LISTING_TABLE), grid_prefixes, growth_pct,
                            _w_hier_cols, _w_groups, LISTING_TABLE, FINAL_TABLE,
                            elig_filter=bool(where_sql))
                    except Exception as _g_err:
                        _g_sel, _w_info, _g_block = None, {}, f"setup failed: {str(_g_err)[:150]}"
                    if _g_block:
                        logger.warning(f"Part 7: growth in SELECT INTO not possible ({_g_block}) — per-prefix updates")
                    else:
                        try:
                            _run(wc, _g_sel)
                            growth_in_select = True
                            lifted_log = _w_info["lifted"]
                            if _w_info["hier"] is not None:
                                hier_in_select = _w_info["hier"]
                                apply_defaults(wc, _run, FINAL_TABLE, _w_info["defaults"])
                        except Exception as _g_err:
                            logger.warning(f"Part 7: growth in SELECT INTO failed ({str(_g_err)[:200]}) — per-prefix updates")
                            try:
                                wc.rollback()
                            except Exception:
                                pass
                            _run(wc, f"IF OBJECT_ID('{FINAL_TABLE}','U') IS NOT NULL DROP TABLE [{FINAL_TABLE}]")

                if not growth_in_select:
                    _run(wc, f"""
                        SELECT {col_list}
                        INTO [{FINAL_TABLE}]
                        FROM [{LISTING_TABLE}]
                        {where_sql}
                    """)
                working_rows = wc.execute(text(f"SELECT COUNT(*) FROM [{FINAL_TABLE}]")).scalar()
                logger.info(
                    f"{FINAL_TABLE}: {working_rows} rows "
                    f"(shift_all_to_working={shift_all_to_working}, where='{where_sql}')"
                )
                # Index on ELIG_FLAG so downstream `WHERE ELIG_FLAG = 1` reads
                # stay cheap when audit mode triples the row count.
                try:
                    _run(wc, f"CREATE NONCLUSTERED INDEX IX_{FINAL_TABLE}_ELIG ON [{FINAL_TABLE}]([ELIG_FLAG])")
                except Exception:
                    pass

                # ── Allocation Gate: MBQ growth headroom (MJ + all sec-grids) ─
                # Lift the per-(WERKS, MAJ_CAT[, extras]) target by scaling
                # each grid's MBQ into a sibling {prefix}_MBQ_REV column.  The
                # ORIGINAL {prefix}_MBQ value is snapshotted to {prefix}_MBQ_ORIG
                # (first run wins) and the growth multiplier is ALWAYS applied
                # against ORIG — so re-runs are idempotent and never compound.
                # When growth ≠ 100, the lifted REV value is promoted into the
                # live {prefix}_MBQ and {prefix}_REQ columns so every engine
                # consumer (waterfall, sec-cap gate, MJ_REQ gate, store-broken
                # pre-band, post-waterfall recompute) sees the new ceiling
                # with zero code changes.  ORIG columns remain queryable for
                # audit and for the MBQ-cap formulas that anchor to original
                # (rl/tbc/tbl_mbq_cap_pct × MJ_MBQ_ORIG, Decision 4-B).
                #
                # Scope: MJ (always) + every active Grid Builder grid where
                # pivot_only = 0.  Pivot-only grids skip lookups & MBQ math,
                # so they have no _MBQ column to lift. (grid_prefixes and
                # growth_pct are resolved above, before the SELECT INTO.)
                # Per-prefix path — skipped when the SELECT INTO already
                # computed the growth columns (growth_in_select).
                final_cols_upper = {c.upper() for c in _get_columns(wc, FINAL_TABLE)}
                for prefix in ([] if growth_in_select else grid_prefixes):
                    mbq_col      = f"{prefix}_MBQ"
                    mbq_rev_col  = f"{prefix}_MBQ_REV"
                    mbq_orig_col = f"{prefix}_MBQ_ORIG"
                    req_col      = f"{prefix}_REQ"
                    req_rev_col  = f"{prefix}_REQ_REV"
                    req_orig_col = f"{prefix}_REQ_ORIG"
                    stk_col      = f"{prefix}_STK_TTL"

                    if mbq_col.upper() not in final_cols_upper:
                        continue  # grid's MBQ column not materialised on FINAL_TABLE

                    has_req = req_col.upper() in final_cols_upper
                    has_stk = stk_col.upper() in final_cols_upper

                    # Always create the audit/revised columns (idempotent).
                    for _rev_col in (mbq_orig_col, mbq_rev_col,
                                     req_orig_col if has_req else None,
                                     req_rev_col  if has_req else None):
                        if not _rev_col:
                            continue
                        try:
                            _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{_rev_col}] FLOAT NULL")
                        except Exception:
                            pass  # idempotent — column may already exist

                    # Snapshot original MBQ (one-time per session).
                    _run(wc, f"""
                        UPDATE [{FINAL_TABLE}]
                        SET [{mbq_orig_col}] = [{mbq_col}]
                        WHERE [{mbq_orig_col}] IS NULL
                    """)
                    if has_req:
                        _run(wc, f"""
                            UPDATE [{FINAL_TABLE}]
                            SET [{req_orig_col}] = [{req_col}]
                            WHERE [{req_orig_col}] IS NULL
                        """)

                    # Lift: REV = ORIG × growth_pct/100 (always reads ORIG, never REV → idempotent).
                    _run(wc, f"""
                        UPDATE [{FINAL_TABLE}]
                        SET [{mbq_rev_col}] = ROUND(ISNULL([{mbq_orig_col}], 0) * {growth_pct} / 100.0, 0)
                    """)
                    if has_req and has_stk:
                        # MJ uses the same MIN(WITH_EXC, NO_EXC) logic as Part 4e,
                        # but against the revised MBQ. WITH_EXC needs raw stock,
                        # which Part 4e snapshotted to MJ_STK_TTL_ORIG; STK_TTL
                        # carries deducted stock. MJ_REQ_WITH_EXC / MJ_REQ_NO_EXC
                        # are refreshed alongside so the audit columns reflect
                        # the post-growth view that drives MJ_REQ.
                        if prefix == "MJ" and "MJ_STK_TTL_ORIG" in final_cols_upper:
                            with_exc_branch = (
                                f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0) > 0 "
                                f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([MJ_STK_TTL_ORIG], 0), 0) "
                                f"ELSE 0 END"
                            )
                            no_exc_branch = (
                                f"CASE WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0 "
                                f"THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0) "
                                f"ELSE 0 END"
                            )
                            min_branch = (
                                f"CASE WHEN ({with_exc_branch}) < ({no_exc_branch}) "
                                f"THEN ({with_exc_branch}) ELSE ({no_exc_branch}) END"
                            )
                            _run(wc, f"""
                                UPDATE [{FINAL_TABLE}]
                                SET [MJ_REQ_WITH_EXC] = {with_exc_branch},
                                    [MJ_REQ_NO_EXC]   = {no_exc_branch},
                                    [{req_rev_col}]   = CASE WHEN ({min_branch}) > 0
                                                             THEN ({min_branch})
                                                             ELSE 0 END
                            """)
                        else:
                            _run(wc, f"""
                                UPDATE [{FINAL_TABLE}]
                                SET [{req_rev_col}] = CASE
                                    WHEN ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0) > 0
                                    THEN ROUND(ISNULL([{mbq_rev_col}], 0) - ISNULL([{stk_col}], 0), 0)
                                    ELSE 0 END
                            """)

                    # Promote: lifted MBQ → live column, only when growth ≠ 100.
                    if growth_pct != 100.0:
                        _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{mbq_col}] = [{mbq_rev_col}]")
                        if has_req:
                            _run(wc, f"UPDATE [{FINAL_TABLE}] SET [{req_col}] = [{req_rev_col}]")
                        lifted_log.append(prefix)

                if growth_pct != 100.0:
                    logger.info(
                        f"{FINAL_TABLE}: MBQ × {growth_pct}% (lifted from ORIG) — "
                        f"prefixes: {lifted_log or ['(none)']}; "
                        f"_MBQ_REV / _REQ_REV materialised; "
                        f"_MBQ_ORIG / _REQ_ORIG preserved for caps & audit"
                        f"{' [computed in SELECT INTO]' if growth_in_select else ''}"
                    )
                else:
                    logger.info(
                        f"{FINAL_TABLE}: growth=100% — MJ_MBQ_REV/MJ_REQ_REV "
                        f"populated for audit; MJ_REQ unchanged"
                        f"{' [computed in SELECT INTO]' if growth_in_select else ''}"
                    )

                # ── Add ARS_GRID_HIERARCHY columns to working table ────────
                # For each hierarchy column (RNG_SEG, MACRO_MVGR, etc.):
                #   Add new column H_{name} = (1 if {name}_REQ > 0 else 0) × hierarchy value
                # Existing REQ columns are NOT modified — H_ columns are added alongside.
                HIER_TABLE = "ARS_GRID_HIERARCHY"
                # Info-only master-data cols sitting inside ARS_GRID_HIERARCHY
                # (Y/N labels, not 1/0 grid flags). Skipped by the GH_/H_
                # generators; copied verbatim into the working table so
                # downstream consumers can read the label without joining
                # the hierarchy table.
                _HIER_INFO_ONLY_COLS = {"SZ_APPLICABLE"}
                if hier_in_select is not None:
                    # FS-LAR-25: already computed by the SELECT INTO above.
                    _hi = [n for n, _, _ in hier_in_select["items"]]
                    logger.info(f"Grid group mapping: {_w_groups}")
                    logger.info(f"{FINAL_TABLE}: set {len(_hi)} GH/H cols: {_hi} [computed in SELECT INTO]")
                    logger.info(f"{FINAL_TABLE}: PRI_CT%/SEC_CT% calculated "
                                f"(pri_h={len(hier_in_select['pri_h'])}, sec_h={len(hier_in_select['sec_h'])}) "
                                f"[computed in SELECT INTO]")
                    logger.info(f"{FINAL_TABLE}: ALLOC_FLAG set (1=eligible, 0=fallback) [computed in SELECT INTO]")
                elif _table_exists(wc, HIER_TABLE):
                    hier_cols = _get_columns(wc, HIER_TABLE)
                    work_cols_upper = {c.upper() for c in _get_columns(wc, FINAL_TABLE)}

                    add_cols = []
                    set_parts = []

                    # Load grid_group (Primary/Secondary) for each hierarchy column
                    # Map: last hierarchy col → grid_group from ARS_GRID_BUILDER
                    grid_groups = {}  # {HIER_COL_UPPER: grid_group}
                    _SKIP_ART = {"GEN_ART_NUMBER", "ARTICLE_NUMBER", "GEN_ART", "VAR_ART"}
                    try:
                        gb_rows = wc.execute(text(
                            "SELECT grid_name, hierarchy_columns, ISNULL(grid_group, 'None') "
                            "FROM [ARS_GRID_BUILDER] WHERE UPPER(status)='ACTIVE' ORDER BY seq"
                        )).fetchall()
                        for gn, hj, gg in gb_rows:
                            try:
                                h = json.loads(hj) if isinstance(hj, str) else hj
                            except Exception:
                                continue
                            if not h or len(h) < 2:
                                continue
                            # Skip article-level grids (same rule as hierarchy table)
                            if any(x.upper() in _SKIP_ART for x in h):
                                continue
                            last = h[-1].upper()
                            if last not in ("WERKS", "MAJ_CAT"):
                                grid_groups[last] = gg
                        # MJ grid → MAJ_CAT level
                        grid_groups["MJ"] = next(
                            (gg for gn, hj, gg in gb_rows if gn.upper() == "MJ"), "Primary"
                        )
                    except Exception:
                        pass
                    logger.info(f"Grid group mapping: {grid_groups}")

                    pri_gh = []   # GH_ col names for Primary grids
                    sec_gh = []   # GH_ col names for Secondary grids
                    pri_h = []    # H_ col names for Primary grids
                    sec_h = []    # H_ col names for Secondary grids

                    # ── Step 1: GH_MJ + all GH_ columns (raw hierarchy 0/1) ──
                    # GH_MJ = 1 if MAJ_CAT matched in hierarchy
                    gh_mj = "GH_MJ"
                    if gh_mj not in work_cols_upper:
                        try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{gh_mj}] INT NULL DEFAULT 0")
                        except Exception: pass
                    set_parts.append(f"W.[{gh_mj}] = 1")  # always 1 (MJ base grid)
                    add_cols.append(gh_mj)
                    if grid_groups.get("MJ", "Primary") == "Primary":
                        pri_gh.append(gh_mj)
                    elif grid_groups.get("MJ") == "Secondary":
                        sec_gh.append(gh_mj)

                    for hc in hier_cols:
                        if hc.upper() == "MAJ_CAT":
                            continue
                        if hc.upper() in _HIER_INFO_ONLY_COLS:
                            continue  # info label (Y/N), not a grid flag
                        col = f"GH_{hc.upper()}"
                        if col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{col}] INT NULL DEFAULT 0")
                            except Exception: pass
                        # If MAJ_CAT not in hierarchy → default GH to 1 (assume all grids apply)
                        set_parts.append(
                            f"W.[{col}] = CASE WHEN H.[MAJ_CAT] IS NULL THEN 1 "
                            f"ELSE ISNULL(TRY_CAST(H.[{hc}] AS INT), 0) END")
                        add_cols.append(col)
                        grp = grid_groups.get(hc.upper(), "None")
                        if grp == "Primary": pri_gh.append(col)
                        elif grp == "Secondary": sec_gh.append(col)

                    # ── Step 2: H_MJ + all H_ columns (REQ>0 × hierarchy) ──
                    h_mj = "H_MJ"
                    if h_mj not in work_cols_upper:
                        try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{h_mj}] INT NULL DEFAULT 0")
                        except Exception: pass
                    mj_req = "MJ_REQ"
                    if mj_req in work_cols_upper:
                        set_parts.append(f"W.[{h_mj}] = CASE WHEN ISNULL(W.[{mj_req}], 0) > 0 THEN 1 ELSE 0 END")
                    else:
                        set_parts.append(f"W.[{h_mj}] = 1")
                    add_cols.append(h_mj)
                    if grid_groups.get("MJ", "Primary") == "Primary": pri_h.append(h_mj)
                    elif grid_groups.get("MJ") == "Secondary": sec_h.append(h_mj)

                    for hc in hier_cols:
                        if hc.upper() == "MAJ_CAT":
                            continue
                        if hc.upper() in _HIER_INFO_ONLY_COLS:
                            continue  # info label (Y/N), not a grid flag
                        col = f"H_{hc.upper()}"
                        req_col = f"{hc.upper()}_REQ"
                        if col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{col}] INT NULL DEFAULT 0")
                            except Exception: pass
                        # If MAJ_CAT not in hierarchy → treat hierarchy as 1
                        hier_val = (f"CASE WHEN H.[MAJ_CAT] IS NULL THEN 1 "
                                    f"ELSE ISNULL(TRY_CAST(H.[{hc}] AS INT), 0) END")
                        if req_col in work_cols_upper:
                            set_parts.append(
                                f"W.[{col}] = CASE WHEN ISNULL(W.[{req_col}], 0) > 0 THEN 1 ELSE 0 END "
                                f"* ({hier_val})")
                        else:
                            set_parts.append(f"W.[{col}] = ({hier_val})")
                        add_cols.append(col)
                        grp = grid_groups.get(hc.upper(), "None")
                        if grp == "Primary": pri_h.append(col)
                        elif grp == "Secondary": sec_h.append(col)

                    # ── Copy info-only hierarchy cols (SZ_APPLICABLE etc.) ─
                    # Not flags — just copy the Y/N value verbatim into the
                    # working table for downstream consumers. NULL when the
                    # MAJ_CAT is missing from the hierarchy table.
                    hier_cols_upper = {c.upper() for c in hier_cols}
                    for info_col in _HIER_INFO_ONLY_COLS:
                        if info_col not in hier_cols_upper:
                            continue  # column not yet present in hierarchy
                        if info_col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{info_col}] NVARCHAR(10) NULL")
                            except Exception: pass
                        set_parts.append(f"W.[{info_col}] = H.[{info_col}]")
                        add_cols.append(info_col)

                    # ── UPDATE 1: Set all GH_ and H_ columns ──────────────
                    if set_parts:
                        try:
                            _run(wc, f"""
                                UPDATE W SET {', '.join(set_parts)}
                                FROM [{FINAL_TABLE}] W
                                LEFT JOIN [{HIER_TABLE}] H WITH (NOLOCK)
                                    ON W.[MAJ_CAT] = H.[MAJ_CAT]
                            """)
                            logger.info(f"{FINAL_TABLE}: set {len(add_cols)} GH/H cols: {add_cols}")
                        except Exception as he:
                            logger.warning(f"{FINAL_TABLE}: GH/H columns failed: {he}")

                    # ── UPDATE 2: PRI_CT% and SEC_CT% (SEPARATE UPDATE so it reads
                    #    the just-written H_/GH_ values, not pre-update zeros) ──
                    pct_sets = []
                    for pct_col, h_list, gh_list in [
                        ("PRI_CT%", pri_h, pri_gh),
                        ("SEC_CT%", sec_h, sec_gh),
                    ]:
                        if pct_col not in work_cols_upper:
                            try: _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [{pct_col}] FLOAT NULL DEFAULT 0")
                            except Exception: pass
                        if h_list and gh_list:
                            h_sum = " + ".join(f"ISNULL([{c}], 0)" for c in h_list)
                            gh_sum = " + ".join(f"ISNULL([{c}], 0)" for c in gh_list)
                            pct_sets.append(
                                f"[{pct_col}] = CASE WHEN ({gh_sum}) = 0 THEN 0 "
                                f"ELSE ROUND(CAST(({h_sum}) AS FLOAT) / ({gh_sum}) * 100, 1) END")
                        else:
                            pct_sets.append(f"[{pct_col}] = 0")
                    if pct_sets:
                        try:
                            _run(wc, f"UPDATE [{FINAL_TABLE}] SET {', '.join(pct_sets)}")
                            logger.info(f"{FINAL_TABLE}: PRI_CT%/SEC_CT% calculated (pri_h={len(pri_h)}, sec_h={len(sec_h)})")
                        except Exception as pe:
                            logger.warning(f"{FINAL_TABLE}: PRI/SEC CT% failed: {pe}")

                    # ALLOC_FLAG: 1 if PRI_CT% = 100 (eligible for allocation), 0 = fallback
                    try:
                        _run(wc, f"ALTER TABLE [{FINAL_TABLE}] ADD [ALLOC_FLAG] INT NULL DEFAULT 0")
                    except Exception:
                        pass
                    try:
                        _run(wc, f"""
                            UPDATE [{FINAL_TABLE}]
                            SET [ALLOC_FLAG] = CASE WHEN ISNULL([PRI_CT%], 0) >= 100 THEN 1 ELSE 0 END
                        """)
                        logger.info(f"{FINAL_TABLE}: ALLOC_FLAG set (1=eligible, 0=fallback)")
                    except Exception as ae:
                        logger.warning(f"{FINAL_TABLE}: ALLOC_FLAG failed: {ae}")
                else:
                    logger.info(f"{FINAL_TABLE}: {HIER_TABLE} not found, skipping")

    except Exception as e:
        logger.warning(f"Auto-create {FINAL_TABLE} failed: {e}")
    t0 = _time_step(f"Part 7 (Working table + Hierarchy + ALLOC_FLAG → {working_rows} rows)", t0)

    # ── Part 7.5 — slot counter, listing-time count (option slot plan Phase 3) ──
    # Steps 1-2 per store × MAJ_CAT wall (MIX, then L / RL on display) BEFORE
    # allocation, so the page can show the free slots. REPORT ONLY: writes
    # ARS_OPT_SLOT_WALL (SLOT_STAGE 'LISTING'); nothing the engine reads.
    # Listing page › Slot counter Off (default) = no count, no table.
    from app.services import slot_counter_run as _slots
    _slot_mix_mode = mix_lines.normalise_mode(req.mix_mode)[0]
    if req.slot_counter:
        try:
            summary["slots_listing"] = _slots.count(
                de, _run, FINAL_TABLE, _slots.settings_from(req, req.mix_factor), after_alloc=False,
                mix_mode=_slot_mix_mode, mixf_by_cat=_mix_f_cats, stage="LISTING", session_id=session_id)
        except Exception as e:
            logger.warning(f"Part 7.5: slot counter (listing) failed: {e}")
        t0 = _time_step("Part 7.5 (slot counter: MIX + L before allocation)", t0)

    # ── Part 8 — rule engine (list OPTs + allocate VAR_ART × SZ) ──
    # Spec: docs/NEW_RULE_ENGINE_SPEC.md
    # per_opt is the ONLY engine (2026-07-10 removal — see
    # docs/REMOVAL_PLAN_PER_OPT_ONLY.md). Dispatch goes through
    # rule_engine_pandas.run_listing_and_allocation_pandas, which owns the
    # orchestration (worker pool, writer queue, table loads, sec-cap specs,
    # Stage D pak rounding, write-back) and is hard-pinned to the per_opt
    # band (rule_engine_per_opt._run_band_per_opt). No env-var switch —
    # /generate already 400s on any allocation_mode other than 'per_opt'.
    alloc_rows = 0
    alloc_batch_id = None
    alloc_failed_count = 0
    mode = "per_opt"
    n_workers = max(2, min(8, int(req.parallel_workers or 4)))
    _growth = req.mj_req_growth_pct
    # One TBL size check at a time: the other one goes in as 0 (off).
    _sc = _req_size_checks(req)
    logger.info(f"[generate] TBL size check = {_sc['mode']} "
                f"(count {_sc['size_threshold']:g}/min {_sc['min_size_count']}, "
                f"CONT cap {_sc['size_cont_threshold']:g})")
    try:
        from app.services.rule_engine_pandas import (
            run_listing_and_allocation_pandas,
        )
        alloc_result = run_listing_and_allocation_pandas(
            working_table=FINAL_TABLE,
            listed_table="ARS_LISTED_OPT",
            alloc_table=ALLOC_TABLE,
            n_workers=n_workers,
            batch_id=preset_batch_id,
            size_threshold=_sc["size_threshold"],
            min_size_count=_sc["min_size_count"],
            size_cont_threshold=_sc["size_cont_threshold"],
            # FS-10 — must match the Part 6.6 gate above, or Part 7 drops rows.
            use_irod_eligibility=req.use_irod_eligibility,
            pri_ct_check_rl=req.pri_ct_check_rl,
            pri_ct_check_tbc=req.pri_ct_check_tbc,
            rl_mbq_cap_pct=req.rl_mbq_cap_pct,
            tbc_mbq_cap_pct=req.tbc_mbq_cap_pct,
            tbl_mbq_cap_pct=req.tbl_mbq_cap_pct,
            rl_mj_req_cap_pct=req.rl_mj_req_cap_pct,
            tbc_mj_req_cap_pct=req.tbc_mj_req_cap_pct,
            tbl_mj_req_cap_pct=req.tbl_mj_req_cap_pct,
            mj_req_growth_pct=_growth,
            opt_types=req.opt_types or ["RL", "TBC", "TBL"],
            use_writer_queue=req.use_writer_queue,
            apply_sec_cap_in_normal=req.apply_sec_cap_in_normal,
            rl_dispatch_mode=req.rl_dispatch_mode,
            tbc_dispatch_mode=req.tbc_dispatch_mode,
            mj_need_basis=req.mj_need_basis,
            cont_fallback_mode=req.cont_fallback_mode,
            # Fresh/GRT typed pool + hold suppression (FS-02/03/05/06)
            alloc_type=req.alloc_type,
            skip_hold_upc=req.skip_hold_upc,
            apply_hold_seg_app=req.apply_hold_seg_app,
            apply_hold_seg_gm=req.apply_hold_seg_gm,
            # Post-TBL hold release + retry (Option B) — cover threshold
            # mirrors the Part 3.6/8.5 classification inputs. Master switch =
            # business rule ALC_TBL_HOLD_RETRY (inactive → freed pcs wait for
            # the next run; Part 8.55 still releases post-run).
            stock_threshold_pct=req.stock_threshold_pct,
            default_acs_d=float(req.default_acs_d or 18.0),
            tbl_hold_release_retry=rule_flag('ALC_TBL_HOLD_RETRY', True),
            # Central RDC Pool — resolved once at run start (§B1.4 / M9).
            # False for every Own and Cross run, and for an All RDCs run
            # on an Own or Cross run.
            central_pool=_CENTRAL_POOL,
            # Size uplift (option slot plan Phase 4) — None = Off, no pass.
            size_uplift=_su_cfg,
            # Open-slot fill (option slot plan point 6) — None = Off, no pass.
            slot_fill=_sf_cfg,
        )
        alloc_rows = alloc_result.get("alloc_rows", 0)
        alloc_batch_id = alloc_result.get("batch_id")
        alloc_failed_count = alloc_result.get("failed", 0) or 0
        # Engine returned but reported per-MAJ_CAT failures → surface as FAILED
        # so the parked-runs UI doesn't show a green SUCCESS for a broken run.
        if alloc_failed_count > 0:
            summary["error"] = (
                f"rule engine ({mode}): {alloc_failed_count} MAJ_CAT(s) failed"
            )
    except Exception as e:
        logger.exception(f"Rule engine ({mode}) failed: {e}")
        summary["error"] = f"rule engine ({mode}) raised: {e}"
    t0 = _time_step(
        f"Part 8 ({mode}, workers={n_workers} → {alloc_rows} alloc rows, "
        f"failed={alloc_failed_count}, batch={alloc_batch_id})",
        t0,
    )

    # ── Part 8.35 — FS-07: stamp ALLOC_TYPE on ARS_ALLOC_WORKING ──────
    # Stage B re-creates the alloc table via SELECT…INTO every run, so the
    # column must be (re-)added when the engine path didn't emit it (this
    # is the catch-all for the per_opt dispatch). Runs BEFORE Part 8.4 so
    # the parked snapshot — and the later promotion to ARS_ALLOC_HISTORY —
    # carries the run's pool type.
    try:
        with de.connect() as ac:
            if _table_exists(ac, ALLOC_TABLE):
                _run(ac, f"""
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('{ALLOC_TABLE}')
                          AND name = 'ALLOC_TYPE'
                    )
                    ALTER TABLE [{ALLOC_TABLE}] ADD [ALLOC_TYPE] NVARCHAR(10) NULL
                """)
                _run(ac, f"UPDATE [{ALLOC_TABLE}] SET [ALLOC_TYPE] = :t",
                     {"t": req.alloc_type})
                logger.info(
                    f"Part 8.35: ALLOC_TYPE='{req.alloc_type}' stamped on {ALLOC_TABLE}"
                )
    except Exception as e:
        logger.warning(f"Part 8.35: ALLOC_TYPE stamp failed: {e}")
    t0 = _time_step("Part 8.35 (ALLOC_TYPE stamp)", t0)

    # ── Part 8.36 — stamp run dates on ARS_ALLOC_WORKING (2026-07-18) ──
    # Information-only columns: STOCK_CONSIDER_DT (mandatory, the date the
    # stock figures reflect) and PICKING_DT (optional, planned pick/dispatch
    # date). Same pattern as the ALLOC_TYPE stamp above and runs BEFORE Part
    # 8.4 parking, so the column-introspection copy in parked_history.py
    # carries both columns and their values into ARS_ALLOC_PARKED and then
    # ARS_ALLOC_HISTORY with no changes to the parking code. These dates do
    # NOT enter any allocation/stock math — pure traceability.
    try:
        with de.connect() as ac:
            if _table_exists(ac, ALLOC_TABLE):
                _run(ac, f"""
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('{ALLOC_TABLE}')
                          AND name = 'STOCK_CONSIDER_DT'
                    )
                    ALTER TABLE [{ALLOC_TABLE}] ADD [STOCK_CONSIDER_DT] DATE NULL
                """)
                _run(ac, f"""
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('{ALLOC_TABLE}')
                          AND name = 'PICKING_DT'
                    )
                    ALTER TABLE [{ALLOC_TABLE}] ADD [PICKING_DT] DATE NULL
                """)
                _run(ac, f"""
                    UPDATE [{ALLOC_TABLE}]
                    SET [STOCK_CONSIDER_DT] = :s, [PICKING_DT] = :p
                """, {"s": req.stock_consider_dt, "p": req.picking_dt})
                logger.info(
                    f"Part 8.36: run dates stamped on {ALLOC_TABLE} "
                    f"(stock={req.stock_consider_dt}, picking={req.picking_dt})"
                )
    except Exception as e:
        logger.warning(f"Part 8.36: run-date stamp failed: {e}")
    t0 = _time_step("Part 8.36 (run-date stamp)", t0)

    # ── Part 8.37 — RDC split pass (FS-RDC-04, spec v1.5 §B6) ─────────────
    # Allocation has just finished against ONE clubbed pool; nothing yet says
    # WHICH warehouse ships each line. This pass decides that, walking the
    # lines in waterfall order against a single shared balance ledger.
    #
    # Placement is deliberate: AFTER the run-date stamp and BEFORE Part 8.4
    # parking, so ARS_ALLOC_PARKED -> ARS_ALLOC_HISTORY inherit SRC_RDC
    # through the existing column reconcile with no change to parked_history.
    #
    # BR-RDC-11 mode separation: this does not execute at all unless the run
    # is `All RDCs`. An Own or Cross run leaves SRC_RDC NULL and writes zero
    # split rows (invariant I-11 / V14).
    # GUARD: only tag an allocation THIS run produced.
    #
    # ARS_ALLOC_WORKING carries no SESSION_ID — it is a working table that
    # survives between runs. When the engine finds nothing to list it returns
    # early WITHOUT rebuilding it, so the previous run's rows are still
    # sitting there. Without this check the split pass tags those stale rows
    # and writes a picking record for them under the CURRENT session id —
    # i.e. a warehouse instruction for an allocation that is not part of this
    # run. Caught by the Step 6 A/B test on 2026-09-22: a run that listed 0
    # options still produced 70 split rows for a MAJ_CAT it never touched.
    rdc_split_summary = None
    if _CENTRAL_POOL and not alloc_rows:
        logger.info(
            "Part 8.37 skipped — the engine allocated nothing this run, so "
            "ARS_ALLOC_WORKING still holds the previous run's rows and must "
            "not be tagged"
        )
    if _CENTRAL_POOL and alloc_rows:
        try:
            from app.services import rdc_split_service as _rdc
            with de.begin() as _sc:
                rdc_split_summary = _rdc.run_split_pass(
                    _sc,
                    alloc_table=ALLOC_TABLE,
                    listing_table=FINAL_TABLE,
                    msa_var_table="ARS_MSA_VAR_ART",
                    alloc_type=req.alloc_type,
                    policy=req.rdc_split_policy,
                    max_split=req.rdc_max_split,
                    priority_raw=rule_value('ALC_RDC_PRIORITY', None),
                )
            summary["rdc_split"] = rdc_split_summary
        except Exception as e:
            # A partial tagging is worse than none: the picking requirement
            # would under-state and stock would look free that is already
            # committed. Fail the run loudly instead.
            logger.error(f"Part 8.37: RDC split pass FAILED — {e}")
            raise
        t0 = _time_step("Part 8.37 (RDC split pass)", t0)

    # ── Part 8.38 — plain-language result / reason / note / steps (2026-11-12)
    # ALLOC_RESULT, ALLOC_WHY, ALLOC_NOTE, ALLOC_STEPS on every size line and
    # listed article, plus the corrected ALLOC_REASON codes (alloc_notes.py).
    # Here because the allocation is final only after the RDC split pass (it
    # can still cut lines) and the parked/history copies must carry it. Only
    # when the engine finished this run (finalise ran → "done" in the result):
    # an early return leaves the previous run's ARS_ALLOC_WORKING behind.
    # Never fails the run; off switch = business rule ALC_PLAIN_NOTES.
    try:
        if isinstance(alloc_result, dict) and "done" in alloc_result:
            from app.services.alloc_notes import write_alloc_notes
            summary["alloc_notes"] = write_alloc_notes(de, FINAL_TABLE, ALLOC_TABLE,
                                                       need_basis=req.mj_need_basis)
    except NameError:
        pass  # engine raised before alloc_result existed
    except Exception as e:
        logger.warning(f"Part 8.38: plain-language notes failed: {e}")
    t0 = _time_step("Part 8.38 (plain-language notes)", t0)

    # ── Part 8.4 — Park ARS_ALLOC_WORKING + ARS_LISTING_WORKING for review ──
    # Snapshot the freshly-built allocation AND the working listing into
    # their parked tables tagged with this session_id. The user reviews
    # them in the UI and either promotes both to history (Approve) or
    # marks both as REJECTED.
    # Failures here do NOT fail the run — listing succeeded, parking is
    # bookkeeping. The session row carries PARKED_STATUS so the UI can
    # surface a warning when the snapshot was skipped.
    #
    # WHEN it runs — business rule LST_STATUS_BEFORE_PARK (FSD FS-LAR-52,
    # 2026-12-03). Approve copies the PARKED rows into *_HISTORY, so the
    # history only carries what the working tables held at park time.
    #   ON (default): parking runs AFTER Part 8.5 / 8.55, so
    #     ARS_LISTING_WORKING_PARKED → _HISTORY carry OPT_STATUS,
    #     TBL_LISTED_DATE and HOLD_RELEASED_QTY, and the released holds are
    #     already zero on every copy.
    #   OFF: the old order — park first, stamp after. OPT_STATUS,
    #     TBL_LISTED_DATE and HOLD_RELEASED_QTY then stay NULL in the
    #     listing's parked / history copies (every approved session up to
    #     2026-12-02 is like that).
    def _park_session_snapshot() -> str:
        parked_status = "PARKED"
        try:
            snap = parked_history.snapshot_session_to_parked(session_id)
            # Aggregate result: at least one target parked rows → PARKED;
            # all targets had errors → SKIPPED_ERROR; all targets were empty
            # or already parked with zero rows → SKIPPED_EMPTY.
            if not snap.get("any_parked"):
                parked_status = (
                    "SKIPPED_ERROR" if snap.get("any_error") else "SKIPPED_EMPTY"
                )
            elif snap.get("any_error"):
                # Partial success — at least one target parked, but another
                # failed. Treat as SKIPPED_ERROR so the UI surfaces a warning;
                # the partial parked rows are still safely recorded under
                # this session_id.
                parked_status = "SKIPPED_ERROR"
            elif snap.get("empty_targets"):
                # At least one EXPECTED target parked 0 rows (its source table was
                # empty at park time — e.g. ARS_MSA_TOTAL emptied by a concurrent
                # MSA rebuild). The run's alloc/listing are safely parked, but the
                # empty target will NOT reach *_HISTORY on Approve. Flag it so the
                # UI warns instead of showing a clean PARKED. Observed on
                # 20260713_164356_383 (MSA_TOTAL missing from history).
                parked_status = "PARKED_PARTIAL"
                summary["parked_empty_targets"] = snap.get("empty_targets")
            logger.info(
                f"[generate] parked snapshot: total_rows={snap.get('total_parked_rows')} "
                f"by_table={snap.get('by_table')} parked_status={parked_status} "
                f"empty_targets={snap.get('empty_targets')}"
            )
        except Exception as e:
            logger.warning(f"[generate] parked snapshot failed: {e}")
            parked_status = "SKIPPED_ERROR"
        # slot tables park on their own (no-op when the counter was Off)
        try:
            _slots.history_action("park", session_id)
        except Exception as e:
            logger.warning(f"[generate] slot tables park skipped: {e}")
        return parked_status

    # ── Part 8.45 — slot counter close (option slot plan Phase 3) ──────────
    # Every step on the finished run, replayed in allocation's own order
    # (RL → TBC → TBL round by round, ALLOC_SEQ inside a round): last MIX count,
    # OPEN slots with their reason, ARS_OPT_SLOT_LINE + the SLOT_* columns on
    # ARS_LISTING_WORKING. Runs just before parking so the run's park takes the
    # slot tables (→ _PARKED → _HISTORY on Approve). REPORT ONLY.
    # Off: the current-run slot tables are dropped (no-op when absent), so a
    # previous On run's slots are never parked with this run.
    def _slot_close() -> None:
        try:
            if not req.slot_counter:
                with de.connect() as _sc:
                    _slots.drop_tables(_sc, _run)
                return
            summary["slots"] = _slots.count(
                de, _run, FINAL_TABLE, _slots.settings_from(req, req.mix_factor), after_alloc=True,
                mix_mode=_slot_mix_mode, mixf_by_cat=_mix_f_cats, stage="END", session_id=session_id)
        except Exception as e:
            logger.warning(f"Part 8.45: slot counter (close) failed: {e}")

    _status_before_park = rule_flag('LST_STATUS_BEFORE_PARK', True)
    if not _status_before_park:
        _slot_close()                        # before the early park (OPT_STATUS not stamped yet)
        if req.slot_counter:
            t0 = _time_step("Part 8.45 (slot counter close)", t0)
        logger.info("Part 8.4 parks BEFORE Part 8.5 — business rule "
                    "LST_STATUS_BEFORE_PARK inactive (OPT_STATUS stays NULL "
                    "in the listing's parked / history copies)")
        summary["parked_status"] = _park_session_snapshot()
        t0 = _time_step("Part 8.4 (park alloc + listing snapshots)", t0)

    # ── Part 8.5 — OPT_STATUS post-alloc classification + TBL_LISTED_DATE ──
    # Reworked 2026-07-30 (user-specified). Evaluated on post-alloc stock
    # (post = STK_TTL + ALLOC_QTY) against the same threshold as OPT_TYPE
    # (g = thr × eff_ACS_D). First match wins:
    #   1. OPT_TYPE L    → L      (report-only passthrough)
    #   2. OPT_TYPE MIX  → MIX    (passthrough)
    #   3. RL  alloc=0   → WRL    (not allocated this run — Waiting RL)
    #   4. TBL alloc=0   → UNQ    (not allocated this run — UNQualified;
    #                              symmetric with RL→WRL. Renamed from
    #                              'TBL' 2026-07-31 so the post-alloc status
    #                              never collides with the OPT_TYPE value)
    #   5. post < g      → MIX    (gate for rows that DID ship but remain
    #                              under the display threshold; also catches
    #                              TBC that got 0)
    #   6. TBL           → NL     (shipped and covered — newly listed)
    #   7. TBC           → RL     (shipped to full cover — graduated live)
    #   8. RL            → RL     (refilled)
    #   9. anything else → covered leftovers: alloc>0 → RL, else → L
    # Every row gets a real status — there is NO 'NA' in the vocabulary.
    # TBL_LISTED_DATE = GETDATE() when OPT_TYPE='TBL' AND ALLOC_QTY>0.
    # Business rule LST_OPT_STATUS_STAMP: inactive → skip Part 8.5 entirely
    # (and with it 8.55, which keys on OPT_STATUS='MIX').
    # Runs BEFORE Part 8.4 parking while LST_STATUS_BEFORE_PARK is on (default,
    # 2026-12-03), so these columns reach ARS_LISTING_WORKING_PARKED / _HISTORY.
    _opt_status_enabled = rule_flag('LST_OPT_STATUS_STAMP', True)
    if not _opt_status_enabled:
        logger.info("Part 8.5 skipped — business rule LST_OPT_STATUS_STAMP inactive")
    try:
        if not _opt_status_enabled:
            raise StopIteration("skip")  # caught below; clean rule-driven skip
        thr = float(req.stock_threshold_pct or 0.6)
        default_acs = float(req.default_acs_d or 18.0)
        with de.connect() as ac:
            # Guard: ALLOC_QTY only exists on FINAL_TABLE after the rule engine's
            # Stage A runs (_stage_a_add_columns). If the engine failed in Part 8
            # (e.g. kwarg mismatch, schema drift), the column is missing and this
            # UPDATE would fail with a confusing "Invalid column name 'ALLOC_QTY'"
            # SQL error. Surface the upstream failure clearly instead.
            alloc_qty_exists = ac.execute(text(
                "SELECT 1 FROM INFORMATION_SCHEMA.COLUMNS "
                "WHERE TABLE_NAME = :t AND COLUMN_NAME = 'ALLOC_QTY'"
            ), {"t": FINAL_TABLE}).fetchone()
            if not alloc_qty_exists:
                logger.warning(
                    f"Part 8.5 skipped: ALLOC_QTY column missing on {FINAL_TABLE} "
                    f"(rule engine likely failed in Part 8 — check warnings above)"
                )
                raise RuntimeError("ALLOC_QTY missing — engine failure upstream")
            for coldef in ("[OPT_STATUS] NVARCHAR(10) NULL",
                            "[TBL_LISTED_DATE] DATETIME NULL"):
                try:
                    _run(ac, f"ALTER TABLE [{FINAL_TABLE}] ADD {coldef}")
                except Exception:
                    pass  # column exists
            _run(ac, f"""
                UPDATE [{FINAL_TABLE}] WITH (ROWLOCK, UPDLOCK) SET
                  [OPT_STATUS] = CASE
                    -- 1-2. L / MIX pass through unchanged (never allocated)
                    WHEN [OPT_TYPE] = 'L'   THEN 'L'
                    WHEN [OPT_TYPE] = 'MIX' THEN 'MIX'
                    -- 3-4. not allocated this run → per-type waiting status
                    WHEN [OPT_TYPE] = 'RL'  AND ISNULL([ALLOC_QTY],0) = 0
                        THEN 'WRL'
                    WHEN [OPT_TYPE] = 'TBL' AND ISNULL([ALLOC_QTY],0) = 0
                        THEN 'UNQ'
                    -- 5. shipped but still under the display threshold → MIX
                    --    (also catches TBC that got 0)
                    WHEN ISNULL([STK_TTL],0) + ISNULL([ALLOC_QTY],0)
                         < {thr} * ISNULL(NULLIF([ACS_D],0), {default_acs})
                        THEN 'MIX'
                    -- 6. TBL shipped and covered → newly listed
                    WHEN [OPT_TYPE] = 'TBL' THEN 'NL'
                    -- 7. TBC shipped to full cover → live
                    WHEN [OPT_TYPE] = 'TBC' THEN 'RL'
                    -- 8. RL refilled
                    WHEN [OPT_TYPE] = 'RL' THEN 'RL'
                    -- 9. covered leftovers (unknown/NULL type, post >= g):
                    --    shipped → RL, untouched → L. Never 'NA'.
                    WHEN ISNULL([ALLOC_QTY],0) > 0 THEN 'RL'
                    ELSE 'L'
                  END,
                  [TBL_LISTED_DATE] = CASE
                    WHEN [OPT_TYPE] = 'TBL' AND ISNULL([ALLOC_QTY],0) > 0
                         AND [TBL_LISTED_DATE] IS NULL
                        THEN GETDATE()
                    ELSE [TBL_LISTED_DATE]
                  END
            """)

            # ── Part 8.55 — release warehouse holds on NOT-covered options ──
            # An option whose post-alloc OPT_STATUS is MIX (it shipped
            # something but the display is still under threshold) keeps NO
            # warehouse hold: reserving RDC stock for a display that isn't
            # viable just strands it. The released qty simply stays in the
            # free pool for the next run (no counter-booking needed — holds
            # only materialise in ARS_NL_TBL_HOLD_TRACKING at Approve).
            #
            # MUST zero three copies: the option row (FINAL_TABLE), the
            # size rows (ALLOC_TABLE) and this session's ARS_ALLOC_PARKED
            # rows — hold-tracking Step B reads HOLD_QTY from
            # ARS_ALLOC_HISTORY, which is copied from PARKED at Approve.
            # With LST_STATUS_BEFORE_PARK on (default) parking runs AFTER
            # this step and copies the zeroed working rows, so the PARKED
            # updates below find no rows of this session; they stay for the
            # rule-off order, where Part 8.4 has already parked the rows
            # and zeroing only the working copies would still commit the hold.
            # Audit: HOLD_RELEASED_QTY on the option row + ALLOC_REMARKS
            # stamp on every size row.
            try:
                # Business rule ALC_HOLD_RELEASE_855: inactive → MIX options
                # keep their holds (pre-2026-07-30 behavior).
                if not rule_flag('ALC_HOLD_RELEASE_855', True):
                    logger.info("Part 8.55 skipped — business rule ALC_HOLD_RELEASE_855 inactive")
                    raise StopIteration("skip")
                try:
                    _run(ac, f"ALTER TABLE [{FINAL_TABLE}] ADD [HOLD_RELEASED_QTY] FLOAT NULL")
                except Exception:
                    pass  # column exists
                # 1. option grain: remember the released qty, zero the hold
                _run(ac, f"""
                    UPDATE [{FINAL_TABLE}]
                    SET [HOLD_RELEASED_QTY] = ISNULL([HOLD_QTY], 0),
                        [HOLD_QTY] = 0
                    WHERE [OPT_STATUS] = 'MIX'
                      AND ISNULL([HOLD_QTY], 0) > 0
                """)
                # 2-3. size grain: alloc working + this session's parked copy
                for _htbl, _hfilter in ((ALLOC_TABLE, ""),
                                        ("ARS_ALLOC_PARKED",
                                         "AND A.[SESSION_ID] = :sid")):
                    if not _table_exists(ac, _htbl):
                        continue
                    ac.execute(text(f"""
                        UPDATE A SET
                            A.[ALLOC_REMARKS] = ISNULL(A.[ALLOC_REMARKS], '')
                                + ';HOLD_RELEASED_NOT_COVERED('
                                + CAST(CAST(ISNULL(A.[HOLD_QTY],0) AS INT) AS NVARCHAR(20)) + ')',
                            A.[HOLD_QTY] = 0,
                            A.[ROUND_HOLD] = 0
                        FROM [{_htbl}] A
                        INNER JOIN [{FINAL_TABLE}] L
                            ON  L.[WERKS] = A.[WERKS]
                            AND L.[MAJ_CAT] = A.[MAJ_CAT]
                            AND L.[GEN_ART_NUMBER] = A.[GEN_ART_NUMBER]
                            AND ISNULL(L.[CLR], '') = ISNULL(A.[CLR], '')
                        WHERE L.[OPT_STATUS] = 'MIX'
                          AND ISNULL(L.[HOLD_RELEASED_QTY], 0) > 0
                          AND ISNULL(A.[HOLD_QTY], 0) > 0
                          {_hfilter}
                    """), ({"sid": session_id} if _hfilter else {}))
                # 4. the RDC split rows (§B6.6). A fourth copy of the hold
                # lives in the picking requirement; without this it would keep
                # reserving stock this step has just returned to the pool.
                # Only an `All RDCs` run has split rows at all.
                if _CENTRAL_POOL:
                    try:
                        from app.services import rdc_split_service as _rdc855
                        _rdc855.release_holds_for_mix_options(
                            ac, session_id, FINAL_TABLE
                        )
                    except Exception as _se:
                        logger.warning(
                            f"Part 8.55: split-row hold cascade failed: {_se}"
                        )
                rel = ac.execute(text(
                    f"SELECT COUNT(*), ISNULL(SUM([HOLD_RELEASED_QTY]),0) "
                    f"FROM [{FINAL_TABLE}] WHERE ISNULL([HOLD_RELEASED_QTY],0) > 0 "
                    f"AND [OPT_STATUS] = 'MIX'"
                )).fetchone()
                logger.info(
                    f"Part 8.55: released warehouse holds on {rel[0]} "
                    f"not-covered (MIX) options — {rel[1]:.0f} pcs back to pool"
                )
            except StopIteration:
                pass  # rule-driven skip (ALC_HOLD_RELEASE_855 inactive) — logged above
            except Exception as he:
                logger.warning(f"Part 8.55 hold release failed: {he}")
    except StopIteration:
        pass  # rule-driven skip (LST_OPT_STATUS_STAMP inactive) — logged above
    except Exception as e:
        logger.warning(f"OPT_STATUS post-processing failed: {e}")
    t0 = _time_step("Part 8.5 (OPT_STATUS + TBL_LISTED_DATE + hold release)", t0)

    if _status_before_park:
        _slot_close()
        if req.slot_counter:
            t0 = _time_step("Part 8.45 (slot counter close)", t0)

    # Part 8.4 in the default order (LST_STATUS_BEFORE_PARK on): park now, so
    # the parked copies — and the history Approve builds from them — carry the
    # statuses and released holds stamped just above.
    if _status_before_park:
        summary["parked_status"] = _park_session_snapshot()
        t0 = _time_step("Part 8.4 (park alloc + listing snapshots)", t0)

    # ── Part 8.6 — NL/TBL hold-tracking table (persistent, WERKS × VAR_ART × SZ) ─
    # NOTE: Hold-tracking WRITES (Step A decrement of consumed RL/TBC,
    # Step B MERGE of new TBL holds) used to happen here during generate.
    # They've been moved to parked_history.approve_parked so HOLD commits
    # at the same lifecycle event as PEND_ALC — symmetric, and means a
    # rejected listing leaves no trace in ARS_NL_TBL_HOLD_TRACKING.
    #
    # What remains in this Part 8.6 block: the DDL guards (CREATE TABLE,
    # ALTER ADD RDC, indexes, FROM_HOLD_QTY column on alloc table) plus a
    # one-time RDC backfill from the store master. The actual data writes
    # are deferred until approve.
    try:
        with de.connect() as ac:
            _run(ac, """
                IF OBJECT_ID('ARS_NL_TBL_HOLD_TRACKING','U') IS NULL
                CREATE TABLE [ARS_NL_TBL_HOLD_TRACKING] (
                    [WERKS]           NVARCHAR(50)  NOT NULL,
                    [RDC]             NVARCHAR(20)  NULL,
                    [SRC_RDC]         NVARCHAR(20)  NULL,
                    [MAJ_CAT]         NVARCHAR(200) NULL,
                    [GEN_ART_NUMBER]  BIGINT        NULL,
                    [CLR]             NVARCHAR(200) NULL,
                    [VAR_ART]         BIGINT        NOT NULL,
                    [SZ]              NVARCHAR(50)  NOT NULL,
                    [OPT_STATUS]      NVARCHAR(10)  NULL,
                    [LISTED_DATE]     DATETIME      NOT NULL DEFAULT GETDATE(),
                    [HOLD_QTY_INITIAL] FLOAT        NOT NULL DEFAULT 0,
                    [HOLD_REM]        FLOAT         NOT NULL DEFAULT 0,
                    [LAST_UPDATED]    DATETIME      NOT NULL DEFAULT GETDATE(),
                    [IS_CLOSED]       BIT           NOT NULL DEFAULT 0,
                    [CLOSED_DATE]     DATETIME      NULL,
                    [ALLOC_TYPE]      NVARCHAR(10)  NOT NULL DEFAULT '',
                    CONSTRAINT PK_ARS_NL_TBL_HOLD_TRACKING
                        PRIMARY KEY CLUSTERED ([WERKS], [VAR_ART], [SZ], [ALLOC_TYPE])
                )
            """)
            # Add RDC column if the table predates this change (idempotent).
            # Storing RDC directly avoids the WERKS→RDC join with the store
            # master every time MSA needs to reseed HOLD_QTY.
            try:
                _run(ac, """
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('ARS_NL_TBL_HOLD_TRACKING')
                          AND name = 'RDC'
                    )
                    ALTER TABLE [ARS_NL_TBL_HOLD_TRACKING] ADD [RDC] NVARCHAR(20) NULL
                """)
            except Exception:
                pass

            # (2026-10-14) RDC = the store's own warehouse; SRC_RDC = the
            # warehouse physically reserving the hold, written at Approve
            # (parked_history._apply_hold_tracking_from_history) and read by
            # every MSA hold deduction. Nullable: rows that predate it held
            # the reserving warehouse in RDC and resolve through the fallback.
            try:
                _run(ac, """
                    IF COL_LENGTH('dbo.ARS_NL_TBL_HOLD_TRACKING', 'SRC_RDC') IS NULL
                    ALTER TABLE [ARS_NL_TBL_HOLD_TRACKING] ADD [SRC_RDC] NVARCHAR(20) NULL
                """)
            except Exception:
                pass

            # Add ALLOC_TYPE if the table predates the Fresh/GRT change
            # (FS-DB-03 / FS-10 item 1 — mirrors the RDC guard above).
            # NOT NULL DEFAULT '' backfills legacy rows with '' = "matches
            # any run type". Note: the PK widening to (WERKS, VAR_ART, SZ,
            # ALLOC_TYPE) on pre-existing tables is handled by the migration
            # (already applied on HOPC866); this inline guard only adds the
            # column so fresh envs and old snapshots keep working.
            try:
                _run(ac, """
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('ARS_NL_TBL_HOLD_TRACKING')
                          AND name = 'ALLOC_TYPE'
                    )
                    ALTER TABLE [ARS_NL_TBL_HOLD_TRACKING]
                        ADD [ALLOC_TYPE] NVARCHAR(10) NOT NULL DEFAULT ''
                """)
            except Exception:
                pass

            # Backfill RDC (the store's own warehouse) on any rows still blank
            # by joining the store master. Idempotent — only touches rows
            # where RDC IS NULL or ''. Never touches SRC_RDC.
            try:
                _run(ac, f"""
                    IF EXISTS (SELECT 1 FROM sys.columns
                               WHERE object_id = OBJECT_ID('ARS_NL_TBL_HOLD_TRACKING')
                                 AND name = 'RDC')
                    AND OBJECT_ID('Master_ALC_INPUT_ST_MASTER','U') IS NOT NULL
                    BEGIN
                        UPDATE T SET T.[RDC] = S.[RDC]
                        FROM [ARS_NL_TBL_HOLD_TRACKING] T
                        INNER JOIN [Master_ALC_INPUT_ST_MASTER] S
                            ON S.[ST_CD] = T.[WERKS]
                        WHERE (T.[RDC] IS NULL OR T.[RDC] = '')
                    END
                """)
            except Exception:
                pass

            try:
                _run(ac, """
                    IF NOT EXISTS (SELECT 1 FROM sys.indexes
                                   WHERE name='IX_NLTBL_OPEN'
                                     AND object_id=OBJECT_ID('ARS_NL_TBL_HOLD_TRACKING'))
                    CREATE NONCLUSTERED INDEX IX_NLTBL_OPEN
                        ON [ARS_NL_TBL_HOLD_TRACKING] ([IS_CLOSED])
                        INCLUDE ([HOLD_REM])
                """)
            except Exception:
                pass

            # DDL guard — FROM_HOLD_QTY written by the allocation engine.
            try:
                _run(ac, f"""
                    IF NOT EXISTS (
                        SELECT 1 FROM sys.columns
                        WHERE object_id = OBJECT_ID('{ALLOC_TABLE}')
                          AND name = 'FROM_HOLD_QTY'
                    )
                    ALTER TABLE [{ALLOC_TABLE}] ADD [FROM_HOLD_QTY] FLOAT NULL
                """)
            except Exception:
                pass

            # STEP A / STEP B / MSA HOLD sync — REMOVED from generate.
            # All three are now executed during approve_parked so the HOLD
            # axis commits at the same point as PEND_ALC (symmetric design,
            # rejected listings leave no trace in hold tracking).
            # See parked_history._apply_hold_tracking_from_history.
    except Exception as e:
        logger.warning(f"NL/TBL hold tracking schema setup failed: {e}")
    t0 = _time_step("Part 8.6 (NL/TBL hold tracking schema)", t0)

    duration = round(time.time() - start, 1)
    logger.info(f"ARS_LISTING: {total} rows (grid={grid_count}, new={new_count}) in {duration}s")

    # Summary of all step timings
    logger.info("="*60)
    logger.info("STEP TIMINGS SUMMARY:")
    for st in step_timings:
        logger.info(f"  {st['step']:<45} {st['seconds']:>7}s")
    logger.info(f"  {'TOTAL':<45} {duration:>7}s")
    logger.info("="*60)

    # Post-run sweep: count rows in each tracked table and classify the
    # action relative to its pre-run existence. Single chokepoint — no
    # per-stage instrumentation. Surfaced in the session row's
    # TABLES_AFFECTED column for the UI's completion panel.
    tables_affected: List[Dict[str, Any]] = []
    try:
        tables_affected = parked_history.tables_affected_summary(pre_existence)
    except Exception as e:
        logger.warning(f"[generate] tables_affected sweep failed: {e}")

    # Feed the session record before returning so the UI's session list
    # shows correct totals + step timings.
    summary.update({
        "duration_sec":   duration,
        "alloc_rows":     alloc_rows,
        "ship_qty_total": (alloc_result.get("ship_qty_total")
                           if 'alloc_result' in locals() else None),
        "hold_qty_total": (alloc_result.get("hold_qty_total")
                           if 'alloc_result' in locals() else None),
        "listed_opts":    (alloc_result.get("listed_opts")
                           if 'alloc_result' in locals() else None),
        "failed_majcats": alloc_failed_count,
        "step_timings":   step_timings,
        "tables_affected": tables_affected,
    })

    return {
        "success": True,
        "message": (f"{pipeline_msg}Listing: {total:,} rows ({grid_count:,} grid + {new_count:,} new) "
                    f"| Working: {working_rows:,} | Alloc: {alloc_rows:,} | MIX={mixl_count}, TBL={tbl_count}, TBC={toc_count}, RL={rl_count} in {duration}s"),
        "data": {
            "total_rows": total, "existing_rows": grid_count,
            "new_rows": new_count, "working_rows": working_rows, "alloc_rows": alloc_rows,
            "duration_sec": duration,
            "stock_columns": len(stock_cols),
            "opt_type": {
                "MIX": mixl_count, "TBL": tbl_count, "TBC": toc_count,
                "RL": rl_count, "NL": nl_count, "untagged": untagged,
            },
            "step_timings": step_timings,
            "session_id":   session_id,
            # Parallel allocation tracking.
            "allocation_mode":  mode,
            "parallel_workers": n_workers,
            "alloc_batch_id":   alloc_batch_id,
            "alloc_failed":     alloc_failed_count,
        }
    }


# ===========================================================================
# PARALLEL ALLOCATION — progress poll, retry, recent batches
# ===========================================================================

@router.get("/alloc-progress")
def alloc_progress(batch_id: str,
                   current_user: User = Depends(get_current_user)):
    """
    Live progress for a parallel allocation run. The UI polls this every
    few seconds while a Generate is in flight, then once more after it
    completes to populate the Failed list.
    """
    from app.services.alloc_queue import (
        get_failed_list, get_progress, get_done_summary,
    )
    de = get_data_engine()
    with de.connect() as conn:
        progress = get_progress(conn, batch_id)
        failed   = get_failed_list(conn, batch_id)
        # Skip the SUM aggregate while the batch still has open rows — its
        # totals are only meaningful once everything is DONE, and running it
        # mid-run was the worst lock-contention query on every 3s poll.
        if int(progress.get("pending", 0)) + int(progress.get("in_progress", 0)) > 0:
            summary = {
                "ship_total":   0.0, "hold_total":   0.0,
                "rows_total":   0,
                "max_duration": 0.0, "sum_duration": 0.0,
            }
        else:
            summary = get_done_summary(conn, batch_id)
        return {
            "success":  True,
            "progress": progress,
            "failed":   failed,
            "summary":  summary,
        }


class RetryFailedRequest(BaseModel):
    batch_id:         str
    parallel_workers: int = 8


@router.post("/retry-failed")
def retry_failed(req: RetryFailedRequest,
                 current_user: User = Depends(ACC_RUN)):
    """
    Manual retry path. Resets every FAILED row in the batch back to
    PENDING (with ATTEMPTS=0 so the auto-retry budget is restored),
    then re-dispatches workers on those MAJ_CATs only. Parts 1-7 are
    NOT re-run — the existing ARS_LISTING_WORKING / ARS_ALLOC_WORKING
    are reused.

    Defensive against the "no action" UX trap: if a previous retry
    click already moved the rows to PENDING and a worker is already
    chewing through them, this endpoint won't re-spawn another pool.
    Instead it tells the caller exactly what state the batch is in so
    the UI can show a meaningful message.
    """
    from app.services.alloc_queue import (
        get_failed_list, reset_failed_for_retry, get_progress,
    )
    de = get_data_engine()
    with de.connect() as conn:
        failed = get_failed_list(conn, req.batch_id)
        progress_before = get_progress(conn, req.batch_id)

        if not failed:
            # Nothing currently FAILED. If there are PENDING/IN_PROGRESS
            # rows it means a prior retry click is still working — surface
            # that to the user instead of pretending we did something.
            in_flight = (
                int(progress_before.get("pending", 0))
                + int(progress_before.get("in_progress", 0))
            )
            if in_flight > 0:
                return {
                    "success":  True,
                    "retried":  0,
                    "message":  (
                        f"Nothing to retry — {in_flight} MAJ_CAT(s) are still "
                        f"running from an earlier retry/run. Wait for them to "
                        f"finish, then retry again if any fail."
                    ),
                    "progress": progress_before,
                }
            raise HTTPException(400, "No failed MAJ_CATs to retry for this batch_id")

        failed_mcs = [f["maj_cat"] for f in failed]
        reset_count = reset_failed_for_retry(conn, req.batch_id)

        # Recover the original run's pool + hold-toggle context. Retry reuses
        # the existing ARS_ALLOC_WORKING (Stage A/B not re-run), but the
        # waterfall still needs alloc_type for the typed hold-tracking load
        # and the three toggles for the TBL suppression mask — defaulting
        # them would silently retry a GRT run as FRESH.
        _retry_alloc_type = None
        try:
            _retry_alloc_type = conn.execute(text(
                "SELECT TOP 1 [ALLOC_TYPE] FROM [ARS_ALLOC_WORKING] "
                "WHERE [ALLOC_TYPE] IN ('FRESH','GRT')"
            )).scalar()
        except Exception:
            pass
        _saved = _load_listing_settings(conn)
        _retry_alloc_type = _retry_alloc_type or _saved.get("alloc_type") or "FRESH"
        _retry_skip_upc  = str(_saved.get("skip_hold_upc", "false")).lower() == "true"
        _retry_hold_app  = str(_saved.get("apply_hold_seg_app", "true")).lower() != "false"
        _retry_hold_gm   = str(_saved.get("apply_hold_seg_gm", "true")).lower() != "false"
        try:
            _retry_stock_thr = float(_saved.get("stock_threshold_pct") or 0.6)
        except Exception:
            _retry_stock_thr = 0.6
        try:
            _retry_dacs = float(_saved.get("default_acs_d") or 18.0)
        except Exception:
            _retry_dacs = 18.0
        # The run's own size checks and pool mode (2026-11-04). The retry fell
        # back to the engine defaults — size count 0.6 / min 3, CONT cap off,
        # per-RDC pool — whatever the run had used, so a retried MAJ_CAT of an
        # All RDCs run drew from per-RDC pools. Read them from the run's
        # REQUEST_JSON (batch id = session id), else the saved settings.
        _run_req: dict = {}
        try:
            _rj = conn.execute(text(
                "SELECT TOP 1 REQUEST_JSON FROM ARS_LISTING_SESSIONS WHERE SESSION_ID = :b"
            ), {"b": req.batch_id}).scalar()
            _run_req = json.loads(_rj) if _rj else {}
        except Exception:
            _run_req = {}

        def _run_setting(key, default):
            v = _run_req.get(key)
            return v if v not in (None, "") else _saved.get(key, default)

        try:
            _retry_size_thr = float(_run_setting("size_threshold", 0.6))
            _retry_min_sz = int(float(_run_setting("min_size_count", 3)))
        except Exception:
            _retry_size_thr, _retry_min_sz = 0.6, 3
        if _run_req and "tbl_size_check" not in _run_req:
            # A run made before the one-at-a-time switch retries as it ran:
            # its count check, and its cap only if its request had one (a run
            # made before the cap existed retries with it off).
            _retry_mode = "AS RUN"
            _retry_size_cont = _size_cont_share(_run_req.get("size_cont_threshold", 0))
        else:
            # The run's own check (else the saved one); the other is off.
            _sc = _size_checks(_run_setting("tbl_size_check", "CONT"), _retry_size_thr,
                               _retry_min_sz, _run_setting("size_cont_threshold", 0))
            _retry_mode = _sc["mode"]
            _retry_size_thr, _retry_min_sz = _sc["size_threshold"], _sc["min_size_count"]
            _retry_size_cont = _sc["size_cont_threshold"]
        _retry_central = str(_run_setting("rdc_mode", "all")).strip().lower() == "all"
        # The run's own MAJ_CAT need check; a run made before the setting
        # existed retries on DISPLAY, the rule it ran with.
        from app.services.rule_engine_new import mj_need_basis_of
        _retry_mj_need = mj_need_basis_of(
            _run_req.get("mj_need_basis") if _run_req else _run_setting("mj_need_basis", "DISPLAY"))
        # The run's own size uplift (REQUEST_JSON); a run without the field ran
        # with it off and retries off. Category bands are read again (current).
        _retry_su = None
        if _run_req and str(_run_req.get("size_uplift", "")).strip().lower() in ("true", "1", "on"):
            try:
                _rcb = size_uplift_svc.load_cat_bands(conn)
            except Exception:
                _rcb = {}
            _retry_su = size_uplift_svc.norm_settings(
                True, _run_req.get("size_uplift_types") or "TBL",
                size_uplift_svc.parse_bands_text(_run_req.get("size_uplift_bands")
                                                 or size_uplift_svc.DEFAULT_BANDS_TEXT),
                _rcb, _run_req.get("size_uplift_max_factor") or size_uplift_svc.DEFAULT_MAX_FACTOR)
        # The run's own open-slot fill (REQUEST_JSON); absent = Off. MIX factors read again.
        _retry_sf = None
        if _run_req and str(_run_req.get("slot_fill", "")).strip().lower() in ("true", "1", "on"):
            try:
                _rmf = mix_factor.load(conn)
            except Exception:
                _rmf = {}
            from app.services import slot_counter_run as _scr

            class _RR:                                    # the run's request as attributes
                def __init__(self, d):
                    self.__dict__.update(d)
            _rr = _RR(_run_req)
            _retry_sf = slot_fill_svc.norm_settings(
                True, _run_req.get("slot_fill_max_x", slot_fill_svc.DEFAULT_MAX_X),
                _run_req.get("slot_fill_grid_checks", True),
                _scr.settings_from(_rr, _run_req.get("mix_factor") or mix_factor.DEFAULT).__dict__,
                mix_lines.normalise_mode(_run_req.get("mix_mode") or "st_maj_rng")[0], _rmf)

    logger.info(
        f"[retry-failed] batch={req.batch_id} mode=per_opt "
        f"size check={_retry_mode} count={_retry_size_thr:g}/min {_retry_min_sz} CONT cap={_retry_size_cont:g} "
        f"central_pool={_retry_central} "
        f"workers={req.parallel_workers} alloc_type={_retry_alloc_type} "
        f"→ re-dispatching {reset_count} "
        f"MAJ_CAT(s): {failed_mcs[:10]}{'...' if len(failed_mcs) > 10 else ''}"
    )

    n_workers = max(2, min(8, int(req.parallel_workers or 4)))
    from app.services.rule_engine_pandas import run_listing_and_allocation_pandas
    result = run_listing_and_allocation_pandas(
        n_workers=n_workers,
        batch_id=req.batch_id,
        only_majcats=failed_mcs,
        alloc_type=_retry_alloc_type,
        skip_hold_upc=_retry_skip_upc,
        apply_hold_seg_app=_retry_hold_app,
        apply_hold_seg_gm=_retry_hold_gm,
        stock_threshold_pct=_retry_stock_thr,
        default_acs_d=_retry_dacs,
        size_threshold=_retry_size_thr,
        min_size_count=_retry_min_sz,
        size_cont_threshold=_retry_size_cont,
        central_pool=_retry_central,
        mj_need_basis=_retry_mj_need,
        size_uplift=_retry_su,
        slot_fill=_retry_sf,
    )

    # Plain-language notes for the retried MAJ_CATs (alloc_notes.py): the old
    # words would otherwise stay on lines the retry changed. Never fails it.
    try:
        if isinstance(result, dict) and "done" in result:
            from app.services.alloc_notes import write_alloc_notes
            result["alloc_notes"] = write_alloc_notes(de, only_majcats=failed_mcs,
                                                      need_basis=_retry_mj_need)
    except Exception as e:
        logger.warning(f"[retry-failed] plain-language notes failed: {e}")

    # Re-read progress so the UI can update without a separate poll round-trip.
    with de.connect() as conn:
        progress_after = get_progress(conn, req.batch_id)
        failed_after = get_failed_list(conn, req.batch_id)

    logger.info(
        f"[retry-failed] batch={req.batch_id} done: "
        f"done={progress_after.get('done')} failed={progress_after.get('failed')}"
    )
    # Reports › MSA vs Alloc review: refresh the batch's review, if it has one,
    # now that its queue status has moved. Never affects the retry.
    try:
        from app.services.msa_alloc_review import refresh_build
        refresh_build(req.batch_id, "auto")
    except Exception:
        logger.warning("[retry-failed] MSA vs Alloc review build not started", exc_info=True)

    return {
        "success":         True,
        "retried":         len(failed_mcs),
        "still_failed":    len(failed_after),
        "progress":        progress_after,
        "failed":          failed_after,
        "result":          result,
    }


@router.get("/alloc-batches")
def alloc_batches(limit: int = 20,
                  current_user: User = Depends(get_current_user)):
    """List recent allocation batches for the UI history panel."""
    from app.services.alloc_queue import list_recent_batches
    de = get_data_engine()
    with de.connect() as conn:
        return {
            "success": True,
            "batches": list_recent_batches(conn, limit=limit),
        }


# ---------------------------------------------------------------------------
# Parked alloc runs — review queue (snapshot of ARS_ALLOC_WORKING per session)
# ---------------------------------------------------------------------------
class _RejectParkedRequest(BaseModel):
    note: Optional[str] = None


@router.get("/parked-runs")
def list_parked_runs(include_rejected: bool = False,
                     current_user: User = Depends(get_current_user)):
    """List sessions whose alloc snapshot is still parked (awaiting review).
    Pass `include_rejected=true` to also see sessions the user already
    rejected (kept for audit until TTL purge)."""
    from app.services import parked_history
    return {
        "success": True,
        "runs": parked_history.list_parked_runs(
            include_rejected=bool(include_rejected)
        ),
    }


@router.get("/parked-runs/{session_id}")
def get_parked_run_detail(session_id: str,
                          page: int = 1,
                          page_size: int = 100,
                          which: str = "alloc",
                          current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope)):
    """Paginated detail rows for one parked session (for review UI).
    `which` selects which parked table to read:
      - 'alloc'   → ARS_ALLOC_PARKED (default)
      - 'listing' → ARS_LISTING_WORKING_PARKED
    """
    from app.services import parked_history
    if not (rls or UNLIMITED).unlimited:
        tgt = parked_history._get_target((which or "alloc").lower())
        if tgt is not None:
            return {"success": True, "data": _scoped_page(
                tgt["parked"], ["SESSION_ID = :sid"], {"sid": session_id}, "PARKED_AT",
                page, page_size, rls, extra={"which": which})}
    return {
        "success": True,
        "data": parked_history.get_parked_detail(
            session_id, page=page, page_size=page_size, which=which
        ),
    }


def _scoped_page(table: str, where: List[str], params: Dict[str, Any], order: str,
                 page: int, page_size: int, rls: Optional[Scope],
                 extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Paged read of a parked / history table limited to the user's data scope —
    the same shape as parked_history's readers, used only when the scope limits
    (those readers have no store / MAJ_CAT filter)."""
    page = max(1, int(page))
    page_size = max(1, min(5000, int(page_size)))
    out: Dict[str, Any] = {"columns": [], "rows": [], "total": 0,
                           "page": page, "page_size": page_size, **(extra or {})}
    with get_data_engine().connect() as conn:
        if not _table_exists(conn, table):
            return out
        cols = _get_columns(conn, table)
        parts = list(where) + _scope_parts(rls, cols)
        where_sql = ("WHERE " + " AND ".join(parts)) if parts else ""
        total = conn.execute(text(f"SELECT COUNT(*) FROM [{table}] WITH (NOLOCK) {where_sql}"),
                             params).scalar()
        rows = conn.execute(text(f"""
            SELECT {', '.join(f'[{c}]' for c in cols)}
              FROM [{table}] WITH (NOLOCK) {where_sql}
             ORDER BY {order}
             OFFSET :off ROWS FETCH NEXT :lim ROWS ONLY
        """), {**params, "off": (page - 1) * page_size, "lim": page_size}).fetchall()
    out.update(columns=cols, total=int(total or 0), rows=[
        {c: (v.isoformat() if hasattr(v, "isoformat") else v) for c, v in zip(cols, r)}
        for r in rows])
    return out


def _history_where(session_id, date_from, date_to):
    where, params = [], {}
    if session_id:
        where.append("SESSION_ID = :sid"); params["sid"] = session_id
    if date_from:
        where.append("APPROVED_AT >= :fr"); params["fr"] = date_from
    if date_to:
        where.append("APPROVED_AT <= :to"); params["to"] = date_to
    return where, params


@router.post("/parked-runs/{session_id}/approve")
def approve_parked_run(session_id: str,
                       current_user: User = Depends(ACC_APPROVE)):
    """Promote a parked session into ARS_ALLOC_HISTORY. Idempotent — a
    duplicate call returns `{already_approved: true}` without inserting.

    Business Rule ALC_APPROVE_ASYNC on: returns `{async: true, job_id}` at
    once and approves in the background; poll /pend-alc/async-jobs/{job_id}
    (progress names the step and rows moved; result = the approve result).

    R-08: a run whose STATUS is not SUCCESS, or whose PARKED_STATUS is not
    PARKED, is refused with HTTP 409 before any work starts, on both paths
    ("This run failed at <stage>. It cannot be approved. Resume or rerun
    it."). approve_parked checks again inside its lock."""
    from app.services import parked_history
    user = getattr(current_user, "username", None) or "user"
    try:
        refusal = parked_history.approve_refusal(session_id)
    except Exception as e:
        logger.warning(f"[approve] status check failed for {session_id}: {e}")
        raise HTTPException(503, "Could not check this run's status. Try again.")
    if refusal:
        logger.warning(f"[approve] session {session_id} refused by {user}: {refusal}")
        raise HTTPException(409, refusal)
    if rule_flag("ALC_APPROVE_ASYNC", default=False):
        from app.api.v1.endpoints.pend_alc import _new_job
        import threading as _th
        job_id = _new_job("approve", label=f"Approve {session_id}", started_by=user)
        _th.Thread(target=_approve_job, args=(job_id, session_id, user),
                   name=f"Approve-{session_id}", daemon=True).start()
        return {"success": True, "async": True, "job_id": job_id, "session_id": session_id}
    result = parked_history.approve_parked(session_id, user=user)
    if result.get("blocked"):
        raise HTTPException(409, result["error"])
    if result.get("error") and not result.get("already_approved"):
        raise HTTPException(400, result["error"])
    _after_approve(session_id, user, result)
    return {"success": True, **result}


def _approve_job(job_id: str, session_id: str, user: str) -> None:
    """Background approve (ALC_APPROVE_ASYNC). Same work as the request path;
    start / end time and seconds are kept on the job result."""
    from datetime import datetime as _dtm
    from app.api.v1.endpoints.pend_alc import _job_update
    from app.services import parked_history
    t0 = time.perf_counter()
    started = _dtm.now().isoformat()
    _job_update(job_id, status="running", started_at=started, progress="starting")
    try:
        result = parked_history.approve_parked(
            session_id, user=user,
            progress=lambda msg: _job_update(job_id, progress=str(msg)[:200]))
        took = round(time.perf_counter() - t0, 1)
        stamp = {"session_id": session_id, "started_at": started,
                 "finished_at": _dtm.now().isoformat(), "seconds": took}
        if result.get("error") and not result.get("already_approved"):
            _job_update(job_id, status="failed", error=str(result["error"])[:1000],
                        finished_at=stamp["finished_at"], duration=took, result=stamp)
            return
        _after_approve(session_id, user, result)
        logger.info(f"[approve-async] {session_id} by {user}: {took}s rows={result.get('approved_rows')}")
        _job_update(job_id, status="completed", progress="done",
                    finished_at=stamp["finished_at"], duration=took,
                    result=json.loads(json.dumps({**result, **stamp}, default=str)))
    except Exception as e:
        logger.exception(f"[approve-async] {session_id} failed: {e}")
        _job_update(job_id, status="failed", error=str(e)[:1000],
                    finished_at=_dtm.now().isoformat(),
                    duration=round(time.perf_counter() - t0, 1))


def _after_approve(session_id: str, user: str, result: Dict[str, Any]) -> None:
    """Report events + MSA vs Alloc review build after a FRESH approve."""
    # Fire report-generation events on a FRESH approve only (not a duplicate).
    # In ARS one parked-run approve both promotes the listing AND writes its
    # pending allocations, so both events fire from this single point — a
    # report subscribed to either will run in the background with this
    # session_id as its folder name. Never blocks/​fails the approve.
    if not result.get("error") and not result.get("already_approved"):
        try:
            from app.services.report_scheduler_service import (
                emit_event, EVENT_LISTING_APPROVED, EVENT_PENDALC_APPROVED,
            )
            emit_event(EVENT_LISTING_APPROVED, session_id=session_id, user=user)
            emit_event(EVENT_PENDALC_APPROVED, session_id=session_id, user=user)
        except Exception as e:
            logger.warning(f"[report-gen] emit approve events failed: {e}")
        # Reports › MSA vs Alloc review: build the approved run's review in the
        # background (again=True: a build still running on the parked snapshot
        # is followed by one on the approved one). Never affects the approve.
        try:
            from app.services.msa_alloc_review import schedule_build
            schedule_build(session_id, "auto", again=True)
        except Exception:
            logger.warning("[approve] MSA vs Alloc review build not started", exc_info=True)
        # Reports › ALC Report: read the approved run in the background (never affects the approve).
        try:
            from app.services.alc_report import schedule_build as alc_report_build
            alc_report_build("approve", user)
        except Exception:
            logger.warning("[approve] ALC Report build not started", exc_info=True)


@router.post("/parked-runs/{session_id}/reject")
def reject_parked_run(session_id: str,
                      body: _RejectParkedRequest,
                      current_user: User = Depends(ACC_APPROVE)):
    """Mark a parked session as REJECTED. Rows stay in ARS_ALLOC_PARKED
    (kept for audit until TTL purge)."""
    from app.services import parked_history
    user = getattr(current_user, "username", None) or "user"
    result = parked_history.reject_parked(
        session_id, user=user, note=body.note
    )
    if result.get("error"):
        raise HTTPException(400, result["error"])
    return {"success": True, **result}


@router.get("/alloc-history")
def alloc_history(session_id: Optional[str] = None,
                  date_from: Optional[str] = None,
                  date_to:   Optional[str] = None,
                  page: int = 1, page_size: int = 100,
                  current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope)):
    """Query approved alloc history (ARS_ALLOC_HISTORY). Filter by
    session_id (exact) OR APPROVED_AT date range."""
    from app.services import parked_history
    if not (rls or UNLIMITED).unlimited:
        where, params = _history_where(session_id, date_from, date_to)
        return {"success": True, "data": _scoped_page(
            parked_history._get_target("alloc")["history"], where, params,
            "APPROVED_AT DESC", page, page_size, rls)}
    return {
        "success": True,
        "data": parked_history.list_alloc_history(
            session_id=session_id,
            date_from=date_from, date_to=date_to,
            page=page, page_size=page_size,
        ),
    }


@router.get("/listing-history")
def listing_history(session_id: Optional[str] = None,
                    date_from: Optional[str] = None,
                    date_to:   Optional[str] = None,
                    page: int = 1, page_size: int = 100,
                    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope)):
    """Query approved listing-working history (ARS_LISTING_WORKING_HISTORY).
    Filter by session_id (exact) OR APPROVED_AT date range."""
    from app.services import parked_history
    if not (rls or UNLIMITED).unlimited:
        where, params = _history_where(session_id, date_from, date_to)
        return {"success": True, "data": _scoped_page(
            parked_history._get_target("listing_working")["history"], where, params,
            "APPROVED_AT DESC", page, page_size, rls)}
    return {
        "success": True,
        "data": parked_history.list_listing_history(
            session_id=session_id,
            date_from=date_from, date_to=date_to,
            page=page, page_size=page_size,
        ),
    }


@router.post("/parked-runs/purge")
def purge_parked_runs(current_user: User = Depends(ACC_DELETE)):
    """Maintenance: delete PARKED rows older than 14d, REJECTED rows older
    than 30d, and approved history rows older than allocation.history_retention_days
    (default 30d, 0 = keep forever). Configurable via Settings → Allocation."""
    from app.services import parked_history
    return {"success": True, **parked_history.purge_old_parked()}


# ---------------------------------------------------------------------------
# Listing sessions — per-run header rows + per-session log files
# ---------------------------------------------------------------------------
@router.get("/sessions")
def list_listing_sessions(limit:  int           = 100,
                          status: Optional[str] = None,
                          mode:   Optional[str] = None,
                          user:   Optional[str] = None,
                          current_user: User = Depends(get_current_user)):
    """
    Recent /listing/generate runs. Drives the Logs page session selector.
    Filters: status (RUNNING/SUCCESS/FAILED), mode (sequential/python_parallel/
    sql_parallel), user (username).
    """
    from app.services.listing_sessions import list_sessions
    return {
        "success":  True,
        "sessions": list_sessions(limit=limit, status=status, mode=mode, user=user),
    }


@router.get("/sessions/{session_id}")
def get_listing_session(session_id: str,
                        current_user: User = Depends(get_current_user)):
    """Full metadata for one session — request params, step timings, errors."""
    from app.services.listing_sessions import get_session
    s = get_session(session_id)
    if not s:
        raise HTTPException(404, f"Session {session_id} not found")
    return {"success": True, "session": s}


@router.get("/sessions/{session_id}/run-params")
def get_session_run_params(session_id: str,
                           current_user: User = Depends(get_current_user)):
    """Every tunable + condition that produced a run, from ARS_RUN_PARAMS_AUDIT.

    Session-wise review surface for the audit table (which is otherwise
    write-only). Returns params grouped by PARAM_GROUP plus a friendly
    `conditions` summary that answers "which fallback / which mode did this
    run use?" at a glance — including the sec-cap STANDARD vs MATRIX
    condition.

    Pins to the LATEST run of the session (a session normally has one
    /generate, but reruns are guarded via MAX(RUN_TS)). Never raises 500 —
    a missing table or a session with no audit rows returns empty groups
    with a `note`, so the UI degrades gracefully for pre-audit sessions.
    """
    # Friendly summary keys → the "conditions" strip in the UI.
    _COND_KEYS = [
        "sec_cap_mode", "apply_sec_cap_in_normal", "cont_fallback_mode",
        "rl_dispatch_mode", "tbc_dispatch_mode", "mj_need_basis", "alloc_type",
        "mix_mode", "mix_factor", "rdc_mode", "run_mode", "size_uplift",
    ]
    _GROUP_ORDER = ["LISTING", "MIX_FACTOR", "SLOTS", "RANKING", "ALLOCATION", "SIZE_UPLIFT",
                    "SIZE_UPLIFT_CAT", "SEC_CAP", "FLAGS"]

    de = get_data_engine()
    try:
        with de.connect() as conn:
            if not _table_exists(conn, "ARS_RUN_PARAMS_AUDIT"):
                return {"success": True, "session_id": session_id,
                        "run_id": None, "user_id": None, "run_ts": None,
                        "groups": {}, "conditions": {},
                        "note": "ARS_RUN_PARAMS_AUDIT does not exist yet — "
                                "no run has been audited."}

            head = conn.execute(text(
                "SELECT TOP 1 RUN_ID, USER_ID, RUN_TS "
                "FROM [ARS_RUN_PARAMS_AUDIT] WHERE SESSION_ID = :sid "
                "ORDER BY RUN_TS DESC"
            ), {"sid": session_id}).fetchone()
            if not head:
                return {"success": True, "session_id": session_id,
                        "run_id": None, "user_id": None, "run_ts": None,
                        "groups": {}, "conditions": {},
                        "note": f"No audited parameters for session {session_id}."}

            run_id  = head[0]
            user_id = head[1]
            run_ts  = utc_iso(head[2])  # RUN_TS is stored in UTC

            rows = conn.execute(text(
                "SELECT PARAM_GROUP, PARAM_NAME, PARAM_VALUE "
                "FROM [ARS_RUN_PARAMS_AUDIT] WHERE RUN_ID = :rid "
                "ORDER BY PARAM_GROUP, PARAM_NAME"
            ), {"rid": run_id}).fetchall()

        groups: Dict[str, List[Dict[str, Any]]] = {}
        flat: Dict[str, str] = {}
        for grp, name, val in rows:
            grp = str(grp)
            groups.setdefault(grp, []).append({"name": str(name), "value": val})
            flat[str(name)] = val

        # Back-compat: runs written before 2026-07-18 have no flat
        # `sec_cap_mode` row — derive it from the growth_matrix JSON `enabled`
        # flag so historic runs still show STANDARD/MATRIX.
        if "sec_cap_mode" not in flat and "growth_matrix" in flat:
            try:
                _gm = json.loads(flat["growth_matrix"] or "{}")
                _mode = "MATRIX" if _gm.get("enabled") else "STANDARD"
            except Exception:
                _mode = "STANDARD"
            flat["sec_cap_mode"] = _mode
            groups.setdefault("SEC_CAP", []).append(
                {"name": "sec_cap_mode", "value": _mode, "derived": True})

        # Order groups for stable UI rendering; unknown groups appended.
        ordered = {g: groups[g] for g in _GROUP_ORDER if g in groups}
        for g in groups:
            if g not in ordered:
                ordered[g] = groups[g]

        conditions = {k: flat[k] for k in _COND_KEYS if k in flat}

        return {"success": True, "session_id": session_id,
                "run_id": run_id, "user_id": user_id, "run_ts": run_ts,
                "groups": ordered, "conditions": conditions}
    except Exception as e:
        logger.warning(f"[run-params] read failed for session {session_id}: {e}")
        return {"success": False, "session_id": session_id,
                "groups": {}, "conditions": {}, "error": str(e)}


def _rp_is_number(v) -> bool:
    if v is None:
        return False
    try:
        float(str(v))
        return True
    except (TypeError, ValueError):
        return False


@router.get("/run-params/catalog")
def get_run_params_catalog(current_user: User = Depends(get_current_user)):
    """Distinct (group, name) params ever audited — drives the Trends picker.

    `numeric` = every non-null value for that param parses as a float, so the
    UI can plot it as a line vs. render it as a categorical step.
    """
    de = get_data_engine()
    try:
        with de.connect() as conn:
            if not _table_exists(conn, "ARS_RUN_PARAMS_AUDIT"):
                return {"success": True, "params": []}
            rows = conn.execute(text(
                "SELECT PARAM_GROUP, PARAM_NAME, PARAM_VALUE "
                "FROM [ARS_RUN_PARAMS_AUDIT]"
            )).fetchall()
        agg: Dict[tuple, Dict[str, Any]] = {}
        for grp, name, val in rows:
            key = (str(grp), str(name))
            a = agg.setdefault(key, {"group": str(grp), "name": str(name),
                                     "numeric": True, "n": 0})
            if val is not None and str(val) != "":
                a["n"] += 1
                if not _rp_is_number(val):
                    a["numeric"] = False
        params = sorted(agg.values(), key=lambda x: (x["group"], x["name"]))
        return {"success": True, "params": params}
    except Exception as e:
        logger.warning(f"[run-params] catalog failed: {e}")
        return {"success": False, "params": [], "error": str(e)}


@router.get("/run-params/trend")
def get_run_params_trend(params: str = "",
                         limit: int = 30,
                         current_user: User = Depends(get_current_user)):
    """Value of each requested param across the last N runs (ascending by time).

    `params` = comma-separated PARAM_NAMEs. Returns one series per param with
    points {session_id, run_ts, value, num}; `num` is the float value or null,
    and series-level `numeric` says whether every point is numeric.
    """
    names = [p.strip() for p in (params or "").split(",") if p.strip()]
    de = get_data_engine()
    try:
        with de.connect() as conn:
            if not names or not _table_exists(conn, "ARS_RUN_PARAMS_AUDIT"):
                return {"success": True, "series": []}
            # The last N runs (by RUN_TS), ascending for charting.
            run_rows = conn.execute(text(
                "SELECT RUN_ID, MAX(RUN_TS) AS TS, MAX(SESSION_ID) AS SID "
                "FROM [ARS_RUN_PARAMS_AUDIT] GROUP BY RUN_ID "
                "ORDER BY TS DESC OFFSET 0 ROWS FETCH NEXT :lim ROWS ONLY"
            ), {"lim": int(limit)}).fetchall()
            runs = list(reversed(run_rows))  # ascending
            run_ids = [r[0] for r in runs]
            if not run_ids:
                return {"success": True, "series": []}
            # Pull all values for the requested names across those runs.
            in_names = ", ".join(f":n{i}" for i in range(len(names)))
            in_runs = ", ".join(f":r{i}" for i in range(len(run_ids)))
            qp: Dict[str, Any] = {}
            for i, n in enumerate(names):
                qp[f"n{i}"] = n
            for i, r in enumerate(run_ids):
                qp[f"r{i}"] = r
            vrows = conn.execute(text(
                f"SELECT RUN_ID, PARAM_NAME, PARAM_VALUE FROM [ARS_RUN_PARAMS_AUDIT] "
                f"WHERE PARAM_NAME IN ({in_names}) AND RUN_ID IN ({in_runs})"
            ), qp).fetchall()
        val_by = {(str(rid), str(nm)): val for rid, nm, val in vrows}
        meta_by_run = {r[0]: (r[1], r[2]) for r in runs}
        series = []
        for nm in names:
            points = []
            numeric = True
            for rid in run_ids:
                v = val_by.get((str(rid), nm))
                ts, sid = meta_by_run.get(rid, (None, None))
                num = float(str(v)) if _rp_is_number(v) else None
                if v is not None and num is None:
                    numeric = False
                points.append({
                    "session_id": sid,
                    "run_ts": utc_iso(ts),  # RUN_TS is stored in UTC
                    "value": v,
                    "num": num,
                })
            series.append({"name": nm, "numeric": numeric, "points": points})
        return {"success": True, "series": series}
    except Exception as e:
        logger.warning(f"[run-params] trend failed: {e}")
        return {"success": False, "series": [], "error": str(e)}


@router.get("/sessions/{session_id}/log")
def get_listing_session_log(session_id: str,
                            tail: Optional[int] = None,
                            current_user: User = Depends(get_current_user)):
    """
    Return the per-session loguru log as plain text.
    `tail=N` returns only the last N lines (cheap for huge runs).
    """
    from app.services.listing_sessions import get_session_log
    content = get_session_log(session_id, tail_lines=tail)
    if content is None:
        raise HTTPException(404, f"Log for session {session_id} not found")
    return {
        "success":    True,
        "session_id": session_id,
        "tail":       tail,
        "log":        content,
        "size_bytes": len(content),
    }


@router.post("/sessions/{session_id}/kill")
def kill_listing_session(session_id: str,
                         current_user: User = Depends(ACC_RUN)):
    """
    Force-terminate a RUNNING session: marks the session row FAILED and
    cancels any PENDING/IN_PROGRESS queue rows linked to its batch_id.
    Use when a run has hung or you want to stop it from the Logs page.
    """
    from app.services.listing_sessions import kill_session
    try:
        result = kill_session(
            session_id,
            reason=f"killed by {getattr(current_user, 'username', 'user')}",
        )
    except Exception as e:
        raise HTTPException(500, f"kill failed: {e}")
    return {"success": True, **result}


@router.delete("/sessions/{session_id}")
def delete_listing_session(session_id: str,
                           current_user: User = Depends(ACC_DELETE)):
    """
    Permanently delete a finished session header row and its log file.
    Refuses to delete a session whose status is still RUNNING — kill it
    via POST /sessions/{id}/kill first.
    """
    from app.services.listing_sessions import delete_session
    try:
        result = delete_session(session_id)
    except RuntimeError as e:
        # Most common case: trying to delete a still-running session.
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(500, f"delete failed: {e}")
    return {"success": True, **result}


class CancelBatchRequest(BaseModel):
    batch_id: str


@router.post("/cancel-batch")
def cancel_batch(req: CancelBatchRequest,
                 current_user: User = Depends(ACC_RUN)):
    """
    HARD-cancel a running allocation batch. Four-step kill:

      1. Set the in-process cancel event so worker threads exit before
         claiming any new MAJ_CAT.
      2. KILL each worker's SQL Server SPID so any in-flight UPDATE
         terminates immediately (best-effort: needs ALTER ANY CONNECTION
         on the app login).
      3. Mark every PENDING / IN_PROGRESS queue row as FAILED with
         ERROR_MSG='cancelled by <user>'.
      4. Mark the matching ARS_LISTING_SESSIONS row as FAILED if it's
         still RUNNING.

    DONE rows are untouched — partial results stay intact.
    """
    from app.services import alloc_cancellation as ac
    from app.services.alloc_queue import QUEUE_TABLE
    from app.services.listing_sessions import SESSIONS_TABLE

    user = getattr(current_user, "username", "user")

    # Step 1+2: signal the threads + KILL their SQL sessions.
    cancel_info = ac.hard_cancel(req.batch_id)

    de = get_data_engine()
    with de.connect() as conn:
        # Step 3: mark queue rows CANCELLED (terminal state).
        # Crucially NOT 'FAILED' — a 'FAILED' row would be re-claimable by
        # claim_next (STATUS='FAILED' AND ATTEMPTS<MAX) and resurrectable
        # by mark_in_progress, defeating the cancel. CANCELLED is excluded
        # from both filters so workers can never pick the rows back up.
        # Also covers FAILED rows in the same batch (if a deadlock-failed
        # row was about to be auto-retried, freeze it permanently too).
        res = conn.execute(text(f"""
            UPDATE {QUEUE_TABLE}
               SET STATUS       = 'CANCELLED',
                   COMPLETED_AT = GETDATE(),
                   ERROR_MSG    = :msg
             WHERE BATCH_ID = :b
               AND STATUS IN ('PENDING','IN_PROGRESS','FAILED')
        """), {"b": req.batch_id, "msg": f"cancelled by {user}"})
        cancelled = int(res.rowcount or 0)

        # Step 4: mark session row CANCELLED so the orchestrator's post-
        # Part-8 check sees it and short-circuits before Part 8.4 / 8.5 /
        # 8.6 / parking. (batch_id == session_id in async path.)
        try:
            conn.execute(text(f"""
                UPDATE {SESSIONS_TABLE}
                   SET STATUS       = 'CANCELLED',
                       COMPLETED_AT = GETDATE(),
                       ERROR_MSG    = :msg
                 WHERE SESSION_ID = :sid
                   AND STATUS = 'RUNNING'
            """), {"sid": req.batch_id, "msg": f"cancelled by {user}"})
        except Exception as e:
            logger.warning(f"[cancel-batch] session update skipped: {e}")
        conn.commit()

    logger.warning(
        f"[cancel-batch] batch={req.batch_id} cancelled_by={user} "
        f"queue_rows={cancelled} kill_attempted={cancel_info['kill_attempted']} "
        f"killed={cancel_info.get('killed')} "
        f"kill_failed={len(cancel_info.get('kill_failed', []))}"
    )
    return {
        "success":         True,
        "batch_id":        req.batch_id,
        "cancelled":       cancelled,
        "kill_attempted":  cancel_info["kill_attempted"],
        "killed":          cancel_info.get("killed", []),
        "kill_failed":     cancel_info.get("kill_failed", []),
        "event_set":       cancel_info.get("event_set"),
    }


@router.get("/active-job")
def active_job(current_user: User = Depends(get_current_user)):
    """
    Detect any in-flight allocation batch on the server. Used by the UI to
    pick up a Python job already running in the backend (e.g. when the
    user lands on the page mid-run, or after a refresh that drops the
    locally-cached batch_id).

    Returns the most-recent batch with PENDING / IN_PROGRESS rows. If no
    such batch exists, returns the latest completed batch (so the UI can
    still show the last result). Stage is inferred from queue state:
        no queue rows yet         -> "listing"   (Stage A/B in flight)
        any IN_PROGRESS / PENDING -> "alloc"     (Stage C waterfall)
        all DONE/FAILED           -> "complete"  (Stage D done)
    """
    from app.services.alloc_queue import (
        QUEUE_TABLE, get_progress, get_failed_list, get_done_summary,
    )
    # Stale-batch thresholds (in minutes).
    #   STALE_MIN: how long a PENDING/IN_PROGRESS row may sit without ANY
    #     queue activity (PICKED_AT update) before it's treated as abandoned.
    #     Workers usually claim within seconds, so 10 min is generous.
    #   ORPHAN_PEND_MIN: a queue with NO PICKED_AT at all (workers never
    #     started) is considered an orphan after this much time. Lower
    #     because Stage A/B normally take a few minutes max before workers
    #     begin Stage C.
    STALE_MIN = 10
    ORPHAN_PEND_MIN = 5
    de = get_data_engine()
    with de.connect() as conn:
        # Skip if queue table doesn't exist yet (first-ever install).
        exists = conn.execute(text(
            "SELECT 1 FROM sys.tables WHERE name = :t"
        ), {"t": QUEUE_TABLE}).fetchone()
        if not exists:
            return {"success": True, "active": None, "last": None}

        # ── Auto-fail abandoned rows so this endpoint stops reporting them.
        # Two cases:
        #   1. IN_PROGRESS with no PICKED_AT update in STALE_MIN min — the
        #      worker probably crashed / connection dropped.
        #   2. PENDING in a batch that has NEVER been claimed (no row has
        #      PICKED_AT) and was created > ORPHAN_PEND_MIN min ago — the
        #      caller (e.g. the synchronous /listing/generate request)
        #      errored before workers could start Stage C.
        try:
            conn.execute(text(f"""
                UPDATE {QUEUE_TABLE}
                   SET STATUS       = 'FAILED',
                       COMPLETED_AT = GETDATE(),
                       ERROR_MSG    = 'auto-cancelled (stale, no worker activity)'
                 WHERE STATUS = 'IN_PROGRESS'
                   AND DATEDIFF(MINUTE, ISNULL(PICKED_AT, CREATED_AT), GETDATE()) > :stale
            """), {"stale": STALE_MIN})
            conn.execute(text(f"""
                UPDATE q
                   SET STATUS       = 'FAILED',
                       COMPLETED_AT = GETDATE(),
                       ERROR_MSG    = 'auto-cancelled (orphan, never claimed)'
                  FROM {QUEUE_TABLE} q
                  JOIN (
                       SELECT BATCH_ID
                         FROM {QUEUE_TABLE}
                        GROUP BY BATCH_ID
                        HAVING MAX(PICKED_AT) IS NULL
                           AND DATEDIFF(MINUTE, MIN(CREATED_AT), GETDATE()) > :orphan
                       ) o ON o.BATCH_ID = q.BATCH_ID
                 WHERE q.STATUS = 'PENDING'
            """), {"orphan": ORPHAN_PEND_MIN})
            conn.commit()
        except Exception as exc:
            logger.warning(f"[active-job] stale-batch sweep failed: {exc}")

        # 1) Try to find a batch with open work (most recent first).
        row = conn.execute(text(f"""
            SELECT TOP 1 BATCH_ID,
                   MIN(CREATED_AT)        AS started_at,
                   MAX(ALLOCATION_MODE)   AS mode,
                   MAX(PICKED_AT)         AS last_pick
            FROM {QUEUE_TABLE}
            WHERE STATUS IN ('PENDING','IN_PROGRESS')
            GROUP BY BATCH_ID
            ORDER BY MIN(CREATED_AT) DESC
        """)).fetchone()
        is_active = row is not None
        if not row:
            # 2) Fall back to the most recent batch (completed) so the UI
            #    can still display the last run.
            row = conn.execute(text(f"""
                SELECT TOP 1 BATCH_ID,
                       MIN(CREATED_AT)      AS started_at,
                       MAX(ALLOCATION_MODE) AS mode,
                       MAX(COMPLETED_AT)    AS last_pick
                FROM {QUEUE_TABLE}
                GROUP BY BATCH_ID
                ORDER BY MIN(CREATED_AT) DESC
            """)).fetchone()
        if not row:
            return {"success": True, "active": None, "last": None}

        batch_id   = row[0]
        started_at = row[1]
        mode       = row[2]
        last_event = row[3]
        progress   = get_progress(conn, batch_id)
        failed     = get_failed_list(conn, batch_id)
        summary    = get_done_summary(conn, batch_id)

        if progress["pending"] > 0 or progress["in_progress"] > 0:
            stage = "alloc"          # Stage C waterfall in flight
        elif progress["total"] > 0:
            stage = "complete"
        else:
            stage = "listing"        # queue empty — Stage A/B before seed

        # Final completion timestamp (only meaningful when the batch is done)
        completed_at = conn.execute(text(f"""
            SELECT MAX(COMPLETED_AT) FROM {QUEUE_TABLE}
            WHERE BATCH_ID = :b
        """), {"b": batch_id}).scalar() if not is_active else None

        elapsed = None
        if started_at:
            from datetime import datetime as _dt
            try:
                ref = completed_at or _dt.now()
                elapsed = max(0.0, (ref - started_at).total_seconds())
            except Exception:
                elapsed = None

        # Per-store completion (proxy: how many distinct WERKS are covered by
        # MAJ_CATs the queue has marked DONE, vs total WERKS in alloc table).
        # Lets the UI render a Store-based progress bar alongside MAJ_CAT %.
        store_total, store_done = 0, 0
        if _table_exists(conn, ALLOC_TABLE):
            ac = _get_columns(conn, ALLOC_TABLE)
            if "WERKS" in ac and "MAJ_CAT" in ac:
                try:
                    store_total = conn.execute(text(
                        f"SELECT COUNT(DISTINCT [WERKS]) FROM [{ALLOC_TABLE}]"
                    )).scalar() or 0
                    store_done = conn.execute(text(f"""
                        SELECT COUNT(DISTINCT a.[WERKS])
                        FROM [{ALLOC_TABLE}] a
                        WHERE a.[MAJ_CAT] IN (
                            SELECT MAJ_CAT FROM {QUEUE_TABLE}
                            WHERE BATCH_ID = :b AND STATUS = 'DONE'
                        )
                    """), {"b": batch_id}).scalar() or 0
                except Exception:
                    store_total, store_done = 0, 0
        store_pct = round(100.0 * store_done / store_total, 1) if store_total else 0.0

        payload = {
            "batch_id":     batch_id,
            "started_at":   started_at.isoformat() if started_at else None,
            "completed_at": completed_at.isoformat() if completed_at else None,
            "last_event":   last_event.isoformat() if last_event else None,
            "mode":         mode,
            "stage":        stage,
            "is_active":    is_active,
            "elapsed_sec":  elapsed,
            "progress":     progress,
            "store_progress": {
                "total":  store_total,
                "done":   store_done,
                "pct":    store_pct,
            },
            "failed":       failed,
            "summary":      summary,
        }
        return {
            "success":  True,
            "active":   payload if is_active else None,
            "last":     payload,  # always include latest, active or not
        }


# ===========================================================================
# FINAL TABLE — filtered + cleaned extract from ARS_LISTING
# ===========================================================================

@router.post("/create-final")
def create_final_table(
    body: dict = None,
    current_user: User = Depends(ACC_RUN),
):
    """
    Create ARS_LISTING_FINAL from ARS_LISTING:
      - Filter: MSA_FNL_Q > 0 AND OPT_REQ_WH >= 1
      - Columns: only identity + calculated outputs (no SLOC stock, no Part 4 grid-prefix)

    Optional body params:
      min_opt_req_wh: float (default 1) — minimum requirement to include
      min_msa_fnl_q: float (default 0) — minimum MSA_FNL_Q (> this value)
      extra_keep_cols: list[str] — additional columns to keep beyond defaults
      extra_filters: dict — {column: {op: 'gte'|'gt'|'lte'|'lt'|'eq', value: N}}
      use_irod_eligibility: bool — FS-10. When true the requirement filter reads
        OPT_REQ_ROD (full I_ROD entitlement) instead of OPT_REQ_WH (one round),
        matching the generate-time gate. Defaults to the saved run setting so a
        manual /create-final does not silently re-drop rows the run admitted.
    """
    import time as _t
    start = _t.time()
    body = body or {}
    min_req_wh = float(body.get("min_opt_req_wh", 1))
    min_fnl_q  = float(body.get("min_msa_fnl_q", 0))
    extra_keep = set(c.upper() for c in body.get("extra_keep_cols", []))
    extra_filters = body.get("extra_filters", {})

    de = get_data_engine()
    with de.connect() as conn:
        if not _table_exists(conn, LISTING_TABLE):
            raise HTTPException(404, f"{LISTING_TABLE} not found. Generate listing first.")

        # Get all listing columns
        all_cols = _get_columns(conn, LISTING_TABLE)
        all_upper = {c.upper(): c for c in all_cols}

        # Determine which columns to include
        keep = _FINAL_KEEP_COLS | extra_keep
        selected = [c for c in all_cols if c.upper() in keep]
        if not selected:
            raise HTTPException(400, "No columns selected for final table")

        col_list = ", ".join(f"[{c}]" for c in selected)

        # Build WHERE clause
        where_parts = []
        params = {}

        # MSA_FNL_Q > min_fnl_q
        if "MSA_FNL_Q" in all_upper:
            where_parts.append(f"ISNULL([MSA_FNL_Q], 0) > :min_fnl")
            params["min_fnl"] = min_fnl_q

        # Requirement filter — FS-10. Mirrors the generate-time demand gate:
        # OPT_REQ_ROD (full I_ROD entitlement) when the run used it, else the
        # legacy single-round OPT_REQ_WH. Without this the endpoint would
        # re-drop exactly the rows the I_ROD gate admitted.
        if "use_irod_eligibility" in body:
            _cf_use_rod = bool(body.get("use_irod_eligibility"))
        else:
            _cf_use_rod = str(
                _load_listing_settings(conn).get("use_irod_eligibility", "false")
            ).lower() == "true"
        _req_col = "OPT_REQ_ROD" if (_cf_use_rod and "OPT_REQ_ROD" in all_upper) else "OPT_REQ_WH"
        if _req_col in all_upper:
            where_parts.append(f"ISNULL([{_req_col}], 0) >= :min_req")
            params["min_req"] = min_req_wh

        # Extra user-supplied filters
        for i, (col, flt) in enumerate(extra_filters.items()):
            if col.upper() not in all_upper:
                continue
            actual = all_upper[col.upper()]
            op_map = {"gte": ">=", "gt": ">", "lte": "<=", "lt": "<", "eq": "="}
            op = op_map.get(flt.get("op", "gte"), ">=")
            pname = f"ef{i}"
            where_parts.append(f"ISNULL([{actual}], 0) {op} :{pname}")
            params[pname] = float(flt.get("value", 0))

        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""

        # Drop + create final table
        _run(conn, f"IF OBJECT_ID('{FINAL_TABLE}','U') IS NOT NULL DROP TABLE [{FINAL_TABLE}]")
        _run(conn, f"""
            SELECT {col_list}
            INTO [{FINAL_TABLE}]
            FROM [{LISTING_TABLE}]
            {where_sql}
            ORDER BY [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR]
        """, params)

        row_count = conn.execute(text(f"SELECT COUNT(*) FROM [{FINAL_TABLE}]")).scalar()
        src_count = conn.execute(text(f"SELECT COUNT(*) FROM [{LISTING_TABLE}]")).scalar()

    duration = round(_t.time() - start, 1)
    logger.info(f"ARS_LISTING_FINAL: {row_count} rows (from {src_count} listing rows) in {duration}s")

    return {
        "success": True,
        "message": f"Final: {row_count:,} rows from {src_count:,} listing (MSA_FNL_Q>{min_fnl_q}, {_req_col}>={min_req_wh}) in {duration}s",
        "data": {
            "table": FINAL_TABLE,
            "rows": row_count,
            "source_rows": src_count,
            "columns": selected,
            "filters_applied": where_parts,
            "duration_sec": duration,
        },
    }


@router.get("/final/preview")
def preview_final(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=10, le=5000),
    search: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Preview ARS_LISTING_FINAL with pagination and search."""
    de = get_data_engine()
    with de.connect() as conn:
        if not _table_exists(conn, FINAL_TABLE):
            raise HTTPException(404, f"{FINAL_TABLE} not found. Create it first.")

        cols = _get_columns(conn, FINAL_TABLE)
        where_parts = []
        params = {}

        if search and search.strip():
            search_conds = [f"CAST([{c}] AS NVARCHAR(MAX)) LIKE :_gs" for c in cols]
            where_parts.append(f"({' OR '.join(search_conds)})")
            params["_gs"] = f"%{search.strip()}%"

        where_parts += _scope_parts(rls, cols)          # data scope (stores / MAJ_CATs)
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
        total = conn.execute(text(f"SELECT COUNT(*) FROM [{FINAL_TABLE}]{where_sql}"), params).scalar()

        col_list = ", ".join(f"[{c}]" for c in cols)
        offset = (page - 1) * page_size
        rows = conn.execute(text(f"""
            SELECT {col_list} FROM [{FINAL_TABLE}]{where_sql}
            ORDER BY [WERKS],
                     CASE [OPT_TYPE] WHEN 'RL'  THEN 1
                                     WHEN 'TBC' THEN 2
                                     WHEN 'TBL' THEN 3
                                     ELSE 4 END,
                     ISNULL([OPT_PRIORITY_RANK], 999999) ASC,
                     ISNULL([ST_RANK], 999999) ASC,
                     [MAJ_CAT], [GEN_ART_NUMBER], [CLR]
            OFFSET :off ROWS FETCH NEXT :ps ROWS ONLY
        """), {**params, "off": offset, "ps": page_size}).fetchall()

        data = [dict(zip(cols, r)) for r in rows]

    return {
        "success": True,
        "data": {"columns": cols, "data": data, "total": total, "page": page, "page_size": page_size},
    }


@router.get("/alloc-preview")
def preview_alloc(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=10, le=5000),
    search: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Preview ARS_ALLOC_WORKING with pagination and search."""
    de = get_data_engine()
    with de.connect() as conn:
        if not _table_exists(conn, ALLOC_TABLE):
            raise HTTPException(404, f"{ALLOC_TABLE} not found. Generate listing first.")
        cols = _get_columns(conn, ALLOC_TABLE)
        where_parts, params = [], {}
        if search and search.strip():
            conds = [f"CAST([{c}] AS NVARCHAR(MAX)) LIKE :_gs" for c in cols]
            where_parts.append(f"({' OR '.join(conds)})")
            params["_gs"] = f"%{search.strip()}%"
        where_parts += _scope_parts(rls, cols)          # data scope (stores / MAJ_CATs)
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
        total = conn.execute(text(f"SELECT COUNT(*) FROM [{ALLOC_TABLE}]{where_sql}"), params).scalar()
        col_list = ", ".join(f"[{c}]" for c in cols)
        offset = (page - 1) * page_size
        rows = conn.execute(text(f"""
            SELECT {col_list} FROM [{ALLOC_TABLE}]{where_sql}
            ORDER BY [WERKS],
                     CASE [OPT_TYPE] WHEN 'RL'  THEN 1
                                     WHEN 'TBC' THEN 2
                                     WHEN 'TBL' THEN 3
                                     ELSE 4 END,
                     ISNULL([OPT_PRIORITY_RANK], 999999) ASC,
                     ISNULL([ST_RANK], 999999) ASC,
                     [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [SZ]
            OFFSET :off ROWS FETCH NEXT :ps ROWS ONLY
        """), {**params, "off": offset, "ps": page_size}).fetchall()
        data = [dict(zip(cols, r)) for r in rows]
    return {
        "success": True,
        "data": {"columns": cols, "data": data, "total": total, "page": page, "page_size": page_size},
    }


@router.get("/store-ranking")
def preview_store_ranking(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=10, le=5000),
    search: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Preview ARS_STORE_RANKING with pagination and search."""
    de = get_data_engine()
    with de.connect() as conn:
        if not _table_exists(conn, "ARS_STORE_RANKING"):
            raise HTTPException(404, "ARS_STORE_RANKING not found. Generate listing first.")
        cols = _get_columns(conn, "ARS_STORE_RANKING")
        where_parts, params = [], {}
        if search and search.strip():
            conds = [f"CAST([{c}] AS NVARCHAR(MAX)) LIKE :_gs" for c in cols]
            where_parts.append(f"({' OR '.join(conds)})")
            params["_gs"] = f"%{search.strip()}%"
        where_parts += _scope_parts(rls, cols)          # data scope (stores / MAJ_CATs)
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
        total = conn.execute(text(f"SELECT COUNT(*) FROM [ARS_STORE_RANKING]{where_sql}"), params).scalar()
        col_list = ", ".join(f"[{c}]" for c in cols)
        offset = (page - 1) * page_size
        rows = conn.execute(text(f"""
            SELECT {col_list} FROM [ARS_STORE_RANKING]{where_sql}
            ORDER BY [MAJ_CAT], [ST_RANK] DESC
            OFFSET :off ROWS FETCH NEXT :ps ROWS ONLY
        """), {**params, "off": offset, "ps": page_size}).fetchall()
        data = [dict(zip(cols, r)) for r in rows]
    return {
        "success": True,
        "data": {"columns": cols, "data": data, "total": total, "page": page, "page_size": page_size},
    }


@router.get("/preview")
def preview_listing(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=10, le=5000),
    filters: Optional[str] = None,
    search: Optional[str] = None,
    table: str = Query("working", pattern="^(listing|working|alloc)$"),
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Preview ARS_LISTING, ARS_LISTING_WORKING, or ARS_ALLOC_WORKING with column filters, global search, and pagination.

    Uses READ UNCOMMITTED so it never deadlocks with a concurrent
    listing-generation / allocation job. Dirty reads are acceptable for a
    preview — at worst an in-flight UPDATE's intermediate value is shown.
    """
    tbl = {"working": FINAL_TABLE, "alloc": ALLOC_TABLE}.get(table, LISTING_TABLE)
    de = get_data_engine()
    with de.connect() as conn:
        # Session-level isolation — applies to every SELECT on this connection.
        conn.execute(text("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED"))

        if not _table_exists(conn, tbl):
            raise HTTPException(404, f"{tbl} not found. Generate listing first.")

        cols = _get_columns(conn, tbl)
        where_parts, params = _build_filter_where(filters, set(cols))

        if search and search.strip():
            search_conds = [f"CAST([{c}] AS NVARCHAR(MAX)) LIKE :_gsearch" for c in cols]
            where_parts.append(f"({' OR '.join(search_conds)})")
            params["_gsearch"] = f"%{search.strip()}%"

        where_parts += _scope_parts(rls, cols)          # data scope (stores / MAJ_CATs)
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""
        total = conn.execute(text(f"SELECT COUNT(*) FROM [{tbl}] WITH (NOLOCK){where_sql}"), params).scalar()

        col_list = ", ".join(f"[{c}]" for c in cols)
        offset = (page - 1) * page_size
        order = _safe_order(cols, table)
        rows = conn.execute(text(f"""
            SELECT {col_list} FROM [{tbl}] WITH (NOLOCK){where_sql}
            ORDER BY {order}
            OFFSET :off ROWS FETCH NEXT :ps ROWS ONLY
        """), {**params, "off": offset, "ps": page_size}).fetchall()

        data = [dict(zip(cols, row)) for row in rows]

    return {
        "success": True,
        "data": {"data": data, "total": total, "columns": cols, "page": page, "page_size": page_size, "table": tbl}
    }


@router.get("/summary")
def listing_summary(current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope)):
    """Summary stats for ARS_LISTING.

    Uses READ UNCOMMITTED so it never blocks (or gets deadlocked by) a
    concurrent allocation / listing-generation job. A summary view is
    tolerant of dirty reads — a row that's being inserted right now is
    at worst off-by-one in the counts shown to the user.

    Retries once on SQL Server deadlock (error 1205).

    Business Rule PERF_LISTING_SUMMARY_CACHE (off by default): the summary is
    worked out once per data scope and served until one of its tables changes
    (any server's write); users opening the page together share one calculation.
    """
    import time as _time

    de = get_data_engine()

    def _run():
        with de.connect() as conn:
            # Avoid shared locks; tolerate dirty reads for this summary.
            conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
            if not _table_exists(conn, LISTING_TABLE):
                return {"success": True, "data": None}
            return _compute_listing_summary(conn, rls)

    def _compute():
        for attempt in (1, 2):
            try:
                return _run()
            except Exception as exc:
                # 1205 = deadlock victim; transient, safe to retry
                if "1205" in str(exc) and attempt == 1:
                    logger.warning("listing/summary deadlocked — retrying once")
                    _time.sleep(0.25)
                    continue
                raise

    if not rule_flag("PERF_LISTING_SUMMARY_CACHE", default=False):
        return _compute()

    def _fingerprint():
        with de.connect() as conn:
            return table_fingerprint(conn, _SUMMARY_TABLES, _SUMMARY_VIEWS)

    rls = rls or UNLIMITED
    key = ("all",) if rls.unlimited else (rls.stores, rls.majcats)
    return _summary_cache.get(key, _fingerprint, _compute)


# Tables (and views) _compute_listing_summary reads — the cache's change marker.
_SUMMARY_TABLES = (LISTING_TABLE, FINAL_TABLE, ALLOC_TABLE, "ARS_ALLOC_RDC_SPLIT",
                   "ARS_MSA_GEN_ART", "Master_ALC_INPUT_ST_MASTER")
_SUMMARY_VIEWS = ("vw_master_product",)
_summary_cache = FingerprintCache("listing_summary")


def _compute_listing_summary(conn, rls: Optional[Scope] = None):
    """Internal: compute the summary dict using an already-open connection.

    `rls` = the user's data scope: every figure is computed from their stores (WERKS /
    ST_CD) and MAJ_CATs; warehouse stock pools and MSA stock (RDC grain, no store)
    by MAJ_CAT only. Nothing changes for an unlimited scope."""
    summary = {}
    _S = lambda alias="": _scope_and(rls, ("WERKS", "MAJ_CAT"), alias)    # stores + MAJ_CATs
    _P = lambda alias="": _scope_and(rls, ("MAJ_CAT",), alias)            # MAJ_CATs only
    _ST = lambda alias="": _scope_and(rls, ("ST_CD",), alias)             # store master

    rows = conn.execute(text(f"""
        SELECT [RDC], COUNT(*) AS cnt,
               SUM(CASE WHEN [IS_NEW] = 1 THEN 1 ELSE 0 END) AS new_cnt,
               SUM(CASE WHEN [IS_NEW] = 0 THEN 1 ELSE 0 END) AS existing_cnt
        FROM [{LISTING_TABLE}]
        WHERE 1=1{_S()}
        GROUP BY [RDC] ORDER BY [RDC]
    """)).fetchall()
    by_rdc = {r[0]: {"rdc": r[0], "total": r[1], "new": r[2], "existing": r[3], "alloc_qty": 0}
              for r in rows}

    # Allocated qty + Hold qty from ARS_ALLOC_WORKING (size-grain source of
    # truth produced by the waterfall). Previously read from
    # ARS_LISTING_WORKING (option-grain rollup via _stage_d_reflect); using
    # the source directly avoids any drift if the rollup ever lags or
    # filters rows.
    WORKING_TABLE = "ARS_ALLOC_WORKING"
    if _table_exists(conn, WORKING_TABLE):
        wk_cols = _get_columns(conn, WORKING_TABLE)
        if "ALLOC_QTY" in wk_cols and "RDC" in wk_cols:
            hold_expr = "ISNULL(SUM(TRY_CAST([HOLD_QTY] AS FLOAT)), 0)" if "HOLD_QTY" in wk_cols else "0"
            fnl_expr  = "ISNULL(MAX(TRY_CAST([FNL_Q] AS FLOAT)), 0)"     if "FNL_Q"    in wk_cols else "0"
            alloc_rows = conn.execute(text(f"""
                ;WITH AllocByRdc AS (
                    SELECT [RDC],
                           ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)), 0) AS aq,
                           {hold_expr} AS hq
                    FROM [{WORKING_TABLE}] WITH (NOLOCK)
                    WHERE 1=1{_S()}
                    GROUP BY [RDC]
                ),
                PoolByRdc AS (
                    SELECT [RDC], SUM(pool_sz) AS stock_avail
                    FROM (
                        SELECT [RDC], [MAJ_CAT], [GEN_ART_NUMBER], [CLR], [VAR_ART], [SZ],
                               MAX(TRY_CAST([FNL_Q] AS FLOAT)) AS pool_sz
                        FROM [{WORKING_TABLE}] WITH (NOLOCK)
                        WHERE 1=1{_P()}
                        GROUP BY [RDC],[MAJ_CAT],[GEN_ART_NUMBER],[CLR],[VAR_ART],[SZ]
                    ) T
                    GROUP BY [RDC]
                )
                SELECT A.[RDC], A.aq, A.hq, ISNULL(P.stock_avail, 0) AS stock_avail
                FROM AllocByRdc A
                LEFT JOIN PoolByRdc P ON P.[RDC] = A.[RDC]
            """)).fetchall()
            for ar in alloc_rows:
                rdc_key = ar[0]
                aq = round(ar[1] or 0)
                hq = round(ar[2] or 0)
                sa = round(ar[3] or 0)
                if rdc_key in by_rdc:
                    by_rdc[rdc_key]["alloc_qty"]   = aq
                    by_rdc[rdc_key]["hold_qty"]    = hq
                    by_rdc[rdc_key]["stock_avail"] = sa
                else:
                    by_rdc[rdc_key] = {"rdc": rdc_key, "total": 0, "new": 0, "existing": 0,
                                        "alloc_qty": aq, "hold_qty": hq, "stock_avail": sa}

    # Ensure every row has hold_qty / stock_avail keys
    for v in by_rdc.values():
        v.setdefault("hold_qty", 0)
        v.setdefault("alloc_qty", 0)
        v.setdefault("stock_avail", 0)

    summary["by_rdc"] = sorted(by_rdc.values(), key=lambda x: x["rdc"])

    # by_maj_cat: SUM(ALLOC_QTY) from ARS_ALLOC_WORKING (size-grain) — every
    # MAJ_CAT that contributed to the allocation. Same source as the by_rdc
    # totals above, so the MAJ_CAT-modal total reconciles exactly with the
    # TOTAL ALLOC QTY tile. The chart only renders top/bottom N anyway.
    # Also enrich each row with msa_qty = SUM(<MSA qty col>) FROM ARS_MSA_GEN_ART
    # for the same MAJ_CAT so the modal can show ALLOC vs MSA side-by-side.
    by_maj_cat: List[Dict[str, Any]] = []
    if _table_exists(conn, WORKING_TABLE):
        wk_cols = _get_columns(conn, WORKING_TABLE)
        if "ALLOC_QTY" in wk_cols and "MAJ_CAT" in wk_cols:
            rows = conn.execute(text(f"""
                SELECT [MAJ_CAT],
                       ROUND(ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)), 0), 0) AS aq
                FROM [{WORKING_TABLE}]
                WHERE [MAJ_CAT] IS NOT NULL{_S()}
                GROUP BY [MAJ_CAT]
                HAVING ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)), 0) > 0
                ORDER BY aq DESC
            """)).fetchall()
            by_maj_cat = [
                {"maj_cat": r[0], "alloc_qty": round(r[1] or 0), "msa_qty": 0}
                for r in rows
            ]

    # Lookup MSA stock per MAJ_CAT and merge into by_maj_cat. Done as a
    # separate query (not a JOIN) because the MSA table may have MAJ_CATs
    # that aren't in this listing run, and vice versa — keeping them
    # decoupled is cheaper than a full outer join.
    if by_maj_cat and _table_exists(conn, "ARS_MSA_GEN_ART"):
        mc = _get_columns(conn, "ARS_MSA_GEN_ART")
        qty_col = next((c for c in ("FNL_Q", "MSA_FNL_Q", "QTY") if c in mc), None)
        if qty_col and "MAJ_CAT" in mc:
            try:
                msa_rows = conn.execute(text(f"""
                    SELECT [MAJ_CAT],
                           ROUND(ISNULL(SUM(TRY_CAST([{qty_col}] AS FLOAT)), 0), 0) AS mq
                    FROM [ARS_MSA_GEN_ART]
                    WHERE [MAJ_CAT] IS NOT NULL{_P()}
                    GROUP BY [MAJ_CAT]
                """)).fetchall()
                msa_map = {r[0]: round(r[1] or 0) for r in msa_rows}
                for row in by_maj_cat:
                    row["msa_qty"] = msa_map.get(row["maj_cat"], 0)
            except Exception:
                # Leave msa_qty=0 on any error — modal still functions
                pass

    summary["by_maj_cat"] = by_maj_cat

    # by_maj_cat_rdc: (MAJ_CAT × RDC) breakdown — stock available, alloc, hold,
    # and MJ_REQ. Used by the MAJ_CAT modal to pivot one row per MAJ_CAT with
    # per-RDC columns. Residual FNL_Q (stock − alloc − hold) is computed on the
    # frontend so the modal stays in sync if any of the three move.
    if _table_exists(conn, WORKING_TABLE):
        wk_cols = _get_columns(conn, WORKING_TABLE)
        if "ALLOC_QTY" in wk_cols and "MAJ_CAT" in wk_cols and "RDC" in wk_cols and "FNL_Q" in wk_cols:
            try:
                hold_sel = ("ROUND(ISNULL(SUM(TRY_CAST(A.[HOLD_QTY] AS FLOAT)), 0), 0)"
                            if "HOLD_QTY" in wk_cols else "0")
                # MJ_REQ / MJ_MBQ / MJ_STK_TTL all live at WERKS×MAJ_CAT grain
                # in ARS_LISTING_WORKING. Dedup per (WERKS, MAJ_CAT, RDC) with
                # MAX, then SUM across WERKS to land at MAJ_CAT × RDC.
                lw_exists = _table_exists(conn, "ARS_LISTING_WORKING")
                lw_cols   = _get_columns(conn, "ARS_LISTING_WORKING") if lw_exists else []
                lw_keys_ok = (lw_exists and "WERKS" in lw_cols
                              and "RDC" in lw_cols and "MAJ_CAT" in lw_cols)
                has_req = lw_keys_ok and "MJ_REQ" in lw_cols
                has_mbq = lw_keys_ok and "MJ_MBQ" in lw_cols
                has_stk = lw_keys_ok and "MJ_STK_TTL" in lw_cols
                src_cte = ""
                src_join = ""
                req_sel = "0"
                mbq_sel = "0"
                stk_sel = "0"
                if lw_keys_ok and (has_req or has_mbq or has_stk):
                    req_inner = ("MAX(ISNULL(TRY_CAST([MJ_REQ] AS FLOAT), 0))"
                                 if has_req else "0")
                    mbq_inner = ("MAX(ISNULL(TRY_CAST([MJ_MBQ] AS FLOAT), 0))"
                                 if has_mbq else "0")
                    stk_inner = ("MAX(ISNULL(TRY_CAST([MJ_STK_TTL] AS FLOAT), 0))"
                                 if has_stk else "0")
                    src_cte = f""",
                    SrcByMR AS (
                        SELECT [MAJ_CAT], [RDC],
                               SUM(req_w) AS req_qty,
                               SUM(mbq_w) AS mbq_qty,
                               SUM(stk_w) AS stk_qty
                        FROM (
                            SELECT [WERKS], [MAJ_CAT], [RDC],
                                   {req_inner} AS req_w,
                                   {mbq_inner} AS mbq_w,
                                   {stk_inner} AS stk_w
                            FROM [ARS_LISTING_WORKING] WITH (NOLOCK)
                            WHERE [MAJ_CAT] IS NOT NULL AND [RDC] IS NOT NULL{_S()}
                            GROUP BY [WERKS], [MAJ_CAT], [RDC]
                        ) S
                        GROUP BY [MAJ_CAT], [RDC]
                    )"""
                    src_join = ("LEFT JOIN SrcByMR R "
                                "ON R.[MAJ_CAT] = A.[MAJ_CAT] AND R.[RDC] = A.[RDC]")
                    if has_req:
                        req_sel = "ROUND(ISNULL(MAX(R.req_qty), 0), 0)"
                    if has_mbq:
                        mbq_sel = "ROUND(ISNULL(MAX(R.mbq_qty), 0), 0)"
                    if has_stk:
                        stk_sel = "ROUND(ISNULL(MAX(R.stk_qty), 0), 0)"

                # EXCESS_STK lives at option grain on ARS_LISTING (Part 4d
                # populates: max(0, STK_TTL − excess_multiplier × OPT_MBQ),
                # MIX rows skipped). Aggregate to MAJ_CAT × RDC here.
                lst_exists = _table_exists(conn, LISTING_TABLE)
                lst_cols   = _get_columns(conn, LISTING_TABLE) if lst_exists else []
                has_excess = (lst_exists and "EXCESS_STK" in lst_cols
                              and "MAJ_CAT" in lst_cols and "RDC" in lst_cols)
                excess_cte = ""
                excess_join = ""
                excess_sel = "0"
                if has_excess:
                    excess_cte = f""",
                    ExcessByMR AS (
                        SELECT [MAJ_CAT], [RDC],
                               SUM(ISNULL(TRY_CAST([EXCESS_STK] AS FLOAT), 0)) AS excess_stk
                        FROM [{LISTING_TABLE}] WITH (NOLOCK)
                        WHERE [MAJ_CAT] IS NOT NULL AND [RDC] IS NOT NULL{_S()}
                        GROUP BY [MAJ_CAT], [RDC]
                    )"""
                    excess_join = ("LEFT JOIN ExcessByMR EX "
                                   "ON EX.[MAJ_CAT] = A.[MAJ_CAT] AND EX.[RDC] = A.[RDC]")
                    excess_sel = "ROUND(ISNULL(MAX(EX.excess_stk), 0), 0)"

                mr_rows = conn.execute(text(f"""
                    ;WITH PoolPerSize AS (
                        SELECT [MAJ_CAT], [RDC], [GEN_ART_NUMBER], [CLR], [VAR_ART], [SZ],
                               MAX(TRY_CAST([FNL_Q] AS FLOAT)) AS pool_sz
                        FROM [{WORKING_TABLE}] WITH (NOLOCK)
                        WHERE 1=1{_P()}
                        GROUP BY [MAJ_CAT],[RDC],[GEN_ART_NUMBER],[CLR],[VAR_ART],[SZ]
                    ){src_cte}{excess_cte}
                    SELECT A.[MAJ_CAT], A.[RDC],
                           ROUND(ISNULL(SUM(TRY_CAST(A.[ALLOC_QTY] AS FLOAT)), 0), 0) AS aq,
                           ROUND(ISNULL(MAX(P.stock_avail), 0), 0) AS stock_avail,
                           {hold_sel} AS hq,
                           {req_sel} AS req_qty,
                           {mbq_sel} AS mbq_qty,
                           {stk_sel} AS store_stk,
                           {excess_sel} AS excess_stk
                    FROM [{WORKING_TABLE}] A WITH (NOLOCK)
                    LEFT JOIN (
                        SELECT [MAJ_CAT], [RDC], SUM(pool_sz) AS stock_avail
                        FROM PoolPerSize
                        GROUP BY [MAJ_CAT], [RDC]
                    ) P ON P.[MAJ_CAT] = A.[MAJ_CAT] AND P.[RDC] = A.[RDC]
                    {src_join}
                    {excess_join}
                    WHERE A.[MAJ_CAT] IS NOT NULL AND A.[RDC] IS NOT NULL{_S('A')}
                    GROUP BY A.[MAJ_CAT], A.[RDC]
                    ORDER BY A.[MAJ_CAT], A.[RDC]
                """)).fetchall()
                summary["by_maj_cat_rdc"] = [
                    {"maj_cat": r[0], "rdc": r[1],
                     "alloc_qty":   int(r[2] or 0), "stock_avail": int(r[3] or 0),
                     "hold_qty":    int(r[4] or 0), "req_qty":     int(r[5] or 0),
                     "mbq_qty":     int(r[6] or 0), "store_stk":   int(r[7] or 0),
                     "excess_stk":  int(r[8] or 0)}
                    for r in mr_rows if r[0] and r[1]
                ]
            except Exception:
                summary["by_maj_cat_rdc"] = []
        else:
            summary["by_maj_cat_rdc"] = []
    else:
        summary["by_maj_cat_rdc"] = []

    # FS-RDC-07 (§B9) — by_maj_cat_rdc above is grouped on the STORE's RDC and
    # therefore answers "demand by store's warehouse". After clubbing that is
    # no longer the same question as "what does each warehouse pick", so the
    # pick view is ADDED rather than substituted: replacing it would silently
    # change a number ops reads every day.
    #
    # This function summarises the CURRENT working tables, and since
    # 2026-10-03 the split table is a working table too — it holds this run
    # and only this run, so no SESSION_ID filter is needed (and none exists:
    # the column moved to the PARKED / HISTORY copies as a control column).
    # An Own/Cross run writes no split rows, so this stays empty for them.
    summary["by_maj_cat_src_rdc"] = []
    try:
        if _table_exists(conn, "ARS_ALLOC_RDC_SPLIT"):
            _sp_rows = conn.execute(text(f"""
                SELECT [MAJ_CAT], [SRC_RDC],
                       SUM(ISNULL([SHIP_QTY],0)) AS pick_qty,
                       SUM(ISNULL([HOLD_QTY],0)) AS hold_qty,
                       SUM(CASE WHEN [IS_CROSS] = 1
                                THEN ISNULL([SHIP_QTY],0) ELSE 0 END) AS cross_qty
                FROM   [ARS_ALLOC_RDC_SPLIT]
                WHERE  1=1{_S()}
                GROUP  BY [MAJ_CAT], [SRC_RDC]
                ORDER  BY [MAJ_CAT], [SRC_RDC]
            """)).fetchall()
            summary["by_maj_cat_src_rdc"] = [
                {"maj_cat": r[0], "src_rdc": r[1],
                 "pick_qty": int(r[2] or 0), "hold_qty": int(r[3] or 0),
                 "cross_qty": int(r[4] or 0)}
                for r in _sp_rows if r[0] and r[1]
            ]
    except Exception as _e:
        logger.warning(f"summary: by_maj_cat_src_rdc failed: {_e}")

    # GEN_ART_NUMBER is BIGINT — must CAST for string concatenation
    opt_key = "ISNULL([MAJ_CAT],'') + '|' + ISNULL(CAST([GEN_ART_NUMBER] AS NVARCHAR(50)),'') + '|' + ISNULL([CLR],'')"
    row = conn.execute(text(f"""
        SELECT COUNT(*) AS total,
               ISNULL(SUM(CASE WHEN [IS_NEW] = 1 THEN 1 ELSE 0 END), 0) AS new_rows,
               COUNT(DISTINCT [WERKS]) AS stores,
               COUNT(DISTINCT [RDC]) AS rdcs,
               COUNT(DISTINCT {opt_key}) AS options,
               COUNT(DISTINCT CASE WHEN [IS_NEW] = 1 THEN {opt_key} END) AS new_options,
               COUNT(DISTINCT CASE WHEN [IS_NEW] = 0 THEN {opt_key} END) AS existing_options
        FROM [{LISTING_TABLE}]
        WHERE 1=1{_S()}
    """)).fetchone()
    total = row[0] or 0
    new_rows = row[1] or 0
    summary["totals"] = {
        "total": total, "new": new_rows, "existing": total - new_rows,
        "stores": row[2] or 0, "rdcs": row[3] or 0,
        "options": row[4] or 0,
        "new_options": row[5] or 0,
        "existing_options": row[6] or 0,
        "hold_qty": sum(r.get("hold_qty", 0) for r in by_rdc.values()),
        "alloc_qty": sum(r.get("alloc_qty", 0) for r in by_rdc.values()),
    }

    # OPT_TYPE breakdown
    cols = _get_columns(conn, LISTING_TABLE)
    if "OPT_TYPE" in cols:
        opt_rows = conn.execute(text(f"""
            SELECT ISNULL([OPT_TYPE], 'UNTAGGED') AS opt, COUNT(*) AS cnt
            FROM [{LISTING_TABLE}]
            WHERE 1=1{_S()}
            GROUP BY [OPT_TYPE]
        """)).fetchall()
        summary["by_opt_type"] = {r[0]: r[1] for r in opt_rows}

    # Alloc qty by OPT_TYPE from ARS_ALLOC_WORKING (size-grain source of truth)
    if _table_exists(conn, WORKING_TABLE):
        wk_cols = _get_columns(conn, WORKING_TABLE)
        if "ALLOC_QTY" in wk_cols and "OPT_TYPE" in wk_cols:
            alloc_opt_rows = conn.execute(text(f"""
                SELECT ISNULL([OPT_TYPE], 'UNTAGGED') AS opt,
                       ROUND(ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)), 0), 0) AS aq
                FROM [{WORKING_TABLE}]
                WHERE 1=1{_S()}
                GROUP BY [OPT_TYPE]
            """)).fetchall()
            summary["alloc_by_opt_type"] = {r[0]: round(r[1] or 0) for r in alloc_opt_rows}

    # Working + Alloc row counts
    if _table_exists(conn, FINAL_TABLE):
        summary["working_rows"] = conn.execute(text(
            f"SELECT COUNT(*) FROM [{FINAL_TABLE}] WHERE 1=1{_S()}"
        )).scalar() or 0
    if _table_exists(conn, ALLOC_TABLE):
        ac = _get_columns(conn, ALLOC_TABLE)
        if "ALLOC_QTY" in ac:
            alloc_total = conn.execute(text(
                f"SELECT COUNT(*) FROM [{ALLOC_TABLE}] WHERE ISNULL([ALLOC_QTY], 0) > 0{_S()}"
            )).scalar() or 0
            summary["alloc_rows"] = alloc_total
        else:
            summary["alloc_rows"] = 0

    # ALLOC_STATUS breakdown from ARS_LISTING_WORKING
    if _table_exists(conn, FINAL_TABLE):
        fc = _get_columns(conn, FINAL_TABLE)
        if "ALLOC_STATUS" in fc:
            status_rows = conn.execute(text(f"""
                SELECT ISNULL([ALLOC_STATUS], 'UNKNOWN') AS st, COUNT(*) AS cnt
                FROM [{FINAL_TABLE}] WHERE 1=1{_S()} GROUP BY [ALLOC_STATUS]
            """)).fetchall()
            summary["by_alloc_status"] = {r[0]: r[1] for r in status_rows}

    # MSA total quantity (sum of FNL_Q across MSA gen-art rows) for KPI tile
    if _table_exists(conn, "ARS_MSA_GEN_ART"):
        mc = _get_columns(conn, "ARS_MSA_GEN_ART")
        qty_col = next((c for c in ("FNL_Q", "MSA_FNL_Q", "QTY") if c in mc), None)
        if qty_col:
            try:
                msa_qty = conn.execute(text(
                    f"SELECT ISNULL(SUM(TRY_CAST([{qty_col}] AS FLOAT)), 0) "
                    f"FROM [ARS_MSA_GEN_ART] WHERE 1=1{_P()}"
                )).scalar() or 0
                summary["msa_qty"] = round(float(msa_qty))
            except Exception:
                summary["msa_qty"] = 0

    # Distinct active stores from master + store-status breakdown for the chart
    if _table_exists(conn, "Master_ALC_INPUT_ST_MASTER"):
        st_cols = _get_columns(conn, "Master_ALC_INPUT_ST_MASTER")
        listing_filter = ""
        if "LISTING" in st_cols:
            listing_filter = (" WHERE ISNULL(CAST([LISTING] AS NVARCHAR(10)), '1') "
                              "NOT IN ('0','N','n')")
        try:
            summary["active_store_count"] = conn.execute(text(
                f"SELECT COUNT(DISTINCT [ST_CD]) FROM [Master_ALC_INPUT_ST_MASTER]"
                f"{(listing_filter or ' WHERE 1=1') + _ST()}"
            )).scalar() or 0
        except Exception:
            summary["active_store_count"] = 0
        if "STSTATUS" in st_cols:
            try:
                rows = conn.execute(text(f"""
                    SELECT ISNULL(NULLIF(LTRIM(RTRIM(CAST([STSTATUS] AS NVARCHAR(50)))),''), 'UNKNOWN') AS st,
                           COUNT(DISTINCT [ST_CD])
                    FROM [Master_ALC_INPUT_ST_MASTER]
                    WHERE 1=1{_ST()}
                    GROUP BY [STSTATUS]
                    ORDER BY 2 DESC
                """)).fetchall()
                summary["by_store_status"] = [
                    {"status": r[0], "count": int(r[1])} for r in rows
                ]
            except Exception:
                summary["by_store_status"] = []

    # Listed-store count (distinct WERKS in current listing) — for "5 / 346 active"
    summary["listed_store_count"] = summary.get("totals", {}).get("stores", 0)

    # Alloc + Hold by SSN and DIV — drives the new season/division charts
    if _table_exists(conn, WORKING_TABLE):
        wk_cols = _get_columns(conn, WORKING_TABLE)
        if "ALLOC_QTY" in wk_cols and "GEN_ART_NUMBER" in wk_cols:
            hold_col = "ROUND(ISNULL(SUM(TRY_CAST(W.[HOLD_QTY] AS FLOAT)),0),0)" if "HOLD_QTY" in wk_cols else "0"
            try:
                rows = conn.execute(text(f"""
                    SELECT MP.[SSN],
                           ROUND(ISNULL(SUM(TRY_CAST(W.[ALLOC_QTY] AS FLOAT)),0),0) AS aq,
                           {hold_col} AS hq
                    FROM [{WORKING_TABLE}] W WITH (NOLOCK)
                    LEFT JOIN [vw_master_product] MP WITH (NOLOCK)
                          ON W.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    WHERE MP.[SSN] IS NOT NULL{_S('W')}
                    GROUP BY MP.[SSN]
                    ORDER BY aq DESC
                """)).fetchall()
                summary["by_ssn"] = [
                    {"ssn": r[0], "alloc_qty": int(r[1] or 0), "hold_qty": int(r[2] or 0)}
                    for r in rows if r[0]
                ]
            except Exception:
                summary["by_ssn"] = []
            try:
                rows = conn.execute(text(f"""
                    SELECT MP.[DIV],
                           ROUND(ISNULL(SUM(TRY_CAST(W.[ALLOC_QTY] AS FLOAT)),0),0) AS aq,
                           {hold_col} AS hq
                    FROM [{WORKING_TABLE}] W WITH (NOLOCK)
                    LEFT JOIN [vw_master_product] MP WITH (NOLOCK)
                          ON W.[GEN_ART_NUMBER] = MP.[ARTICLE_NUMBER]
                    WHERE MP.[DIV] IS NOT NULL{_S('W')}
                    GROUP BY MP.[DIV]
                    ORDER BY aq DESC
                """)).fetchall()
                summary["by_div"] = [
                    {"div": r[0], "alloc_qty": int(r[1] or 0), "hold_qty": int(r[2] or 0)}
                    for r in rows if r[0]
                ]
            except Exception:
                summary["by_div"] = []

    # Top stores by allocated qty — drives the new Top/Bottom N stores chart
    if _table_exists(conn, FINAL_TABLE):
        fc = _get_columns(conn, FINAL_TABLE)
        if "ALLOC_QTY" in fc and "WERKS" in fc:
            try:
                hold_sel = ("ROUND(ISNULL(SUM(TRY_CAST([HOLD_QTY] AS FLOAT)), 0), 0)"
                            if "HOLD_QTY" in fc else "0")
                # Join ARS_LISTING_WORKING for MJ_REQ (total store requirement
                # across all MAJ_CATs in this run).
                wt_exists = _table_exists(conn, "ARS_LISTING_WORKING")
                wt_cols   = _get_columns(conn, "ARS_LISTING_WORKING") if wt_exists else []
                has_req   = wt_exists and "MJ_REQ" in wt_cols and "WERKS" in wt_cols
                hold_sel_f = ("ROUND(ISNULL(SUM(TRY_CAST(f.[HOLD_QTY] AS FLOAT)), 0), 0)"
                              if "HOLD_QTY" in fc else "0")
                if has_req:
                    rows = conn.execute(text(f"""
                        SELECT f.[WERKS],
                               ROUND(ISNULL(SUM(TRY_CAST(f.[ALLOC_QTY] AS FLOAT)), 0), 0) AS aq,
                               {hold_sel_f} AS hq,
                               COUNT(*) AS rows_cnt,
                               ROUND(ISNULL(MAX(w.mj_req_store), 0), 0) AS mj_req
                        FROM [{FINAL_TABLE}] f
                        LEFT JOIN (
                            -- MAX per (WERKS, MAJ_CAT) de-duplicates OPT rows that share
                            -- the same MAJ_CAT-level MJ_REQ, then SUM across MAJ_CATs.
                            SELECT [WERKS],
                                   SUM(mj_req_per_mc) AS mj_req_store
                            FROM (
                                SELECT [WERKS], [MAJ_CAT],
                                       MAX(ISNULL(TRY_CAST([MJ_REQ] AS FLOAT), 0)) AS mj_req_per_mc
                                FROM [ARS_LISTING_WORKING]
                                WHERE 1=1{_S()}
                                GROUP BY [WERKS], [MAJ_CAT]
                            ) mc
                            GROUP BY [WERKS]
                        ) w ON w.[WERKS] = f.[WERKS]
                        WHERE 1=1{_S('f')}
                        GROUP BY f.[WERKS]
                    """)).fetchall()
                    summary["by_store"] = [
                        {"werks": r[0], "alloc_qty": int(r[1] or 0),
                         "hold_qty": int(r[2] or 0), "rows": int(r[3] or 0),
                         "mj_req": int(r[4] or 0)}
                        for r in rows if r[0]
                    ]
                else:
                    rows = conn.execute(text(f"""
                        SELECT [WERKS],
                               ROUND(ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)), 0), 0) AS aq,
                               {hold_sel} AS hq,
                               COUNT(*) AS rows_cnt
                        FROM [{FINAL_TABLE}]
                        WHERE 1=1{_S()}
                        GROUP BY [WERKS]
                    """)).fetchall()
                    summary["by_store"] = [
                        {"werks": r[0], "alloc_qty": int(r[1] or 0),
                         "hold_qty": int(r[2] or 0), "rows": int(r[3] or 0),
                         "mj_req": 0}
                        for r in rows if r[0]
                    ]
            except Exception:
                summary["by_store"] = []

    # By-HUB allocation — joins ARS_LISTING_WORKING.WERKS to store master HUB
    # column when one exists in addition to the RDC column.
    if _table_exists(conn, FINAL_TABLE) and _table_exists(conn, "Master_ALC_INPUT_ST_MASTER"):
        fc = _get_columns(conn, FINAL_TABLE)
        sm_cols = _get_columns(conn, "Master_ALC_INPUT_ST_MASTER")
        if "ALLOC_QTY" in fc and "WERKS" in fc and "HUB" in sm_cols and "ST_CD" in sm_cols:
            try:
                hold_sel = ("ROUND(ISNULL(SUM(TRY_CAST(f.[HOLD_QTY] AS FLOAT)),0),0)"
                            if "HOLD_QTY" in fc else "0")
                rows = conn.execute(text(f"""
                    SELECT ISNULL(NULLIF(LTRIM(RTRIM(CAST(s.[HUB] AS NVARCHAR(50)))),''), 'UNKNOWN') AS hub,
                           ROUND(ISNULL(SUM(TRY_CAST(f.[ALLOC_QTY] AS FLOAT)),0),0) AS aq,
                           {hold_sel} AS hq
                    FROM [{FINAL_TABLE}] f
                    LEFT JOIN [Master_ALC_INPUT_ST_MASTER] s ON s.[ST_CD] = f.[WERKS]
                    WHERE 1=1{_S('f')}
                    GROUP BY s.[HUB]
                    ORDER BY aq DESC
                """)).fetchall()
                summary["by_hub"] = [
                    {"hub": r[0], "alloc_qty": int(r[1] or 0), "hold_qty": int(r[2] or 0)}
                    for r in rows
                ]
            except Exception:
                summary["by_hub"] = []

    return {"success": True, "data": summary}


@router.get("/store-by-majcat")
def store_by_majcat(
    maj_cat: str,
    rdc: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """
    Per-store breakdown for ONE MAJ_CAT (optionally filtered to one RDC).
    Powers the click-to-drill from the MAJ_CAT modal in the listing UI.

    Returns one row per WERKS with: store_stk, mbq, req, alloc, hold,
    fnl_q (residual at the store grain), req_pct (= alloc/req), and
    fill_pct (= (store_stk + alloc) / mbq) — same columns the parent
    modal shows, but at the store grain.
    """
    if not (maj_cat or "").strip():
        return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc}
    A_TBL = "ARS_ALLOC_WORKING"
    L_TBL = "ARS_LISTING_WORKING"
    de = get_data_engine()
    with de.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        if not _table_exists(conn, A_TBL):
            return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc}
        ac = _get_columns(conn, A_TBL)
        if not all(k in ac for k in ("WERKS", "MAJ_CAT", "RDC", "ALLOC_QTY")):
            return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc}
        lw_exists = _table_exists(conn, L_TBL)
        lc = _get_columns(conn, L_TBL) if lw_exists else []
        lw_ok = lw_exists and all(k in lc for k in ("WERKS", "MAJ_CAT", "RDC"))
        has_req = lw_ok and "MJ_REQ" in lc
        has_mbq = lw_ok and "MJ_MBQ" in lc
        has_stk = lw_ok and "MJ_STK_TTL" in lc
        hold_sel = ("ROUND(ISNULL(SUM(TRY_CAST(A.[HOLD_QTY] AS FLOAT)),0),0)"
                    if "HOLD_QTY" in ac else "0")
        # Source per (WERKS, MAJ_CAT, RDC) — MAX dedups OPT rows that share
        # the same MAJ_CAT-level value.
        src_cte = ""
        src_join = ""
        req_sel = "0"
        mbq_sel = "0"
        stk_sel = "0"
        params: Dict[str, Any] = {"mc": maj_cat}
        rdc_filter_lw = ""
        if rdc:
            params["rdc"] = rdc
            rdc_filter_lw = "AND [RDC] = :rdc"
        if lw_ok and (has_req or has_mbq or has_stk):
            req_inner = ("MAX(ISNULL(TRY_CAST([MJ_REQ] AS FLOAT),0))"
                         if has_req else "0")
            mbq_inner = ("MAX(ISNULL(TRY_CAST([MJ_MBQ] AS FLOAT),0))"
                         if has_mbq else "0")
            stk_inner = ("MAX(ISNULL(TRY_CAST([MJ_STK_TTL] AS FLOAT),0))"
                         if has_stk else "0")
            src_cte = f""";WITH Src AS (
                SELECT [WERKS],
                       {req_inner} AS req_q,
                       {mbq_inner} AS mbq_q,
                       {stk_inner} AS stk_q
                FROM [{L_TBL}] WITH (NOLOCK)
                WHERE [MAJ_CAT] = :mc {rdc_filter_lw}{_scope_and(rls, lc)}
                GROUP BY [WERKS]
            )"""
            src_join = "LEFT JOIN Src R ON R.[WERKS] = A.[WERKS]"
            if has_req:
                req_sel = "ROUND(ISNULL(MAX(R.req_q),0),0)"
            if has_mbq:
                mbq_sel = "ROUND(ISNULL(MAX(R.mbq_q),0),0)"
            if has_stk:
                stk_sel = "ROUND(ISNULL(MAX(R.stk_q),0),0)"
        rdc_filter_a = "AND A.[RDC] = :rdc" if rdc else ""
        sql = f"""
            {src_cte}
            SELECT A.[WERKS],
                   ROUND(ISNULL(SUM(TRY_CAST(A.[ALLOC_QTY] AS FLOAT)),0),0) AS aq,
                   {hold_sel} AS hq,
                   {req_sel} AS req_q,
                   {mbq_sel} AS mbq_q,
                   {stk_sel} AS stk_q
            FROM [{A_TBL}] A WITH (NOLOCK)
            {src_join}
            WHERE A.[MAJ_CAT] = :mc {rdc_filter_a}{_scope_and(rls, ac, 'A')}
            GROUP BY A.[WERKS]
            ORDER BY aq DESC
        """
        rows = conn.execute(text(sql), params).fetchall()
        data = []
        for r in rows:
            werks = r[0]
            if not werks:
                continue
            alloc = int(r[1] or 0)
            hold  = int(r[2] or 0)
            req   = int(r[3] or 0)
            mbq   = int(r[4] or 0)
            stk   = int(r[5] or 0)
            data.append({
                "werks": werks,
                "alloc_qty": alloc,
                "hold_qty":  hold,
                "req_qty":   req,
                "mbq_qty":   mbq,
                "store_stk": stk,
            })
        return {"success": True, "data": data,
                "maj_cat": maj_cat, "rdc": rdc}


@router.get("/opt-summary")
def opt_summary(
    maj_cat: str,
    rdc: Optional[str] = None,
    werks: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Per-OPT drill for a MAJ_CAT (optionally filtered by RDC and/or WERKS).

    Returns one row per (WERKS, GEN_ART_NUMBER, CLR) with the OPT-grain
    columns (OPT_MBQ, OPT_REQ, STK_TTL, EXCESS_STK, ALLOC_QTY, HOLD_QTY,
    MSA_FNL_Q_REM, OPT_TYPE, OPT_STATUS, ALLOC_STATUS, ALLOC_REMARKS,
    OPT_PRIORITY_RANK, ST_RANK). Sourced from ARS_LISTING_WORKING (OPT
    grain) joined with aggregated ARS_ALLOC_WORKING (size grain rolled
    to OPT).
    """
    if not (maj_cat or "").strip():
        return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc, "werks": werks}
    L_TBL = "ARS_LISTING_WORKING"
    A_TBL = "ARS_ALLOC_WORKING"
    de = get_data_engine()
    with de.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        if not _table_exists(conn, L_TBL):
            return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc, "werks": werks}
        lc = _get_columns(conn, L_TBL)
        if not all(k in lc for k in ("WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR")):
            return {"success": True, "data": [], "maj_cat": maj_cat, "rdc": rdc, "werks": werks}
        # Optional columns — selected only when present.
        opt_cols = {
            "RDC", "GEN_ART_DESC", "OPT_TYPE", "OPT_STATUS", "FINAL_OPT_TYPE",
            # MIX lines: one per range segment (MAJ + RNG) and their MIX factor
            "RNG_SEG", "MIX_F",
            "IS_NEW", "I_ROD", "ACS_D", "ALC_D", "MAX_DAILY_SALE",
            "STK_TTL", "EXCESS_STK", "MSA_FNL_Q", "MSA_FNL_Q_REM",
            "OPT_MBQ", "OPT_REQ", "OPT_REQ_WH", "OPT_REQ_ROD",
            "MJ_REQ", "MJ_MBQ", "MJ_STK_TTL", "MJ_REQ_REM",
            "PRI_CT%", "PRI_CT_REM", "SEC_CT%",
            "ALLOC_QTY", "HOLD_QTY", "ALLOC_STATUS", "ALLOC_REMARKS",
            "ST_RANK", "OPT_PRIORITY_RANK", "OPT_PRIORITY_TIER",
            "LISTED_FLAG", "LISTED_REASON",
            # Plain-language result (alloc_notes.py, Part 8.38)
            "ALLOC_RESULT", "ALLOC_WHY", "ALLOC_NOTE", "ALLOC_STEPS",
        }
        present = [c for c in opt_cols if c in lc]
        sel_list = ", ".join(f"L.[{c}]" for c in present)

        params: Dict[str, Any] = {"mc": maj_cat}
        rdc_filter = ""
        if rdc:
            params["rdc"] = rdc
            rdc_filter = " AND L.[RDC] = :rdc"
        werks_filter = ""
        if werks:
            params["werks"] = werks
            werks_filter = " AND L.[WERKS] = :werks"

        # Pull alloc-side totals at OPT grain from ARS_ALLOC_WORKING so the
        # numbers match the size-grain source of truth (Stage D rollup can lag
        # if anything in the pipeline interrupted).
        alloc_join_sel = "0 AS alloc_qty_a, 0 AS hold_qty_a"
        alloc_join_cte = ""
        alloc_join_clause = ""
        if _table_exists(conn, A_TBL):
            ac = _get_columns(conn, A_TBL)
            if all(k in ac for k in ("WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "ALLOC_QTY")):
                hold_sel = ("ROUND(ISNULL(SUM(TRY_CAST([HOLD_QTY] AS FLOAT)),0),0)"
                            if "HOLD_QTY" in ac else "0")
                alloc_join_cte = f""", AggAlloc AS (
                    SELECT [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], ISNULL([CLR],'') AS CLR,
                           ROUND(ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)),0),0) AS aq,
                           {hold_sel} AS hq
                    FROM [{A_TBL}] WITH (NOLOCK)
                    WHERE [MAJ_CAT] = :mc {('AND [RDC] = :rdc' if rdc else '')}{_scope_and(rls, ac)}
                    GROUP BY [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], ISNULL([CLR],'')
                )"""
                alloc_join_sel = "ISNULL(AA.aq, 0) AS alloc_qty_a, ISNULL(AA.hq, 0) AS hold_qty_a"
                alloc_join_clause = ("LEFT JOIN AggAlloc AA "
                                     "ON AA.[WERKS] = L.[WERKS] "
                                     "AND AA.[MAJ_CAT] = L.[MAJ_CAT] "
                                     "AND AA.[GEN_ART_NUMBER] = L.[GEN_ART_NUMBER] "
                                     "AND AA.[CLR] = ISNULL(L.[CLR],'')")

        sql = f"""
            ;WITH Listed AS (
                SELECT L.[WERKS], L.[MAJ_CAT], L.[GEN_ART_NUMBER], L.[CLR]
                FROM [{L_TBL}] L WITH (NOLOCK)
                WHERE L.[MAJ_CAT] = :mc {rdc_filter}{werks_filter}{_scope_and(rls, lc, 'L')}
            ){alloc_join_cte}
            SELECT L.[WERKS], L.[MAJ_CAT], L.[GEN_ART_NUMBER], L.[CLR],
                   {sel_list},
                   {alloc_join_sel}
            FROM [{L_TBL}] L WITH (NOLOCK)
            {alloc_join_clause}
            WHERE L.[MAJ_CAT] = :mc {rdc_filter}{werks_filter}{_scope_and(rls, lc, 'L')}
            ORDER BY ISNULL(L.[OPT_PRIORITY_RANK], 999999) ASC,
                     L.[WERKS], L.[GEN_ART_NUMBER], L.[CLR]
        """
        rows = conn.execute(text(sql), params).fetchall()
        # Column index map: 4 keys + present cols + 2 alloc-join cols
        keys = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR"]
        all_cols = keys + present + ["alloc_qty_a", "hold_qty_a"]
        data = []
        for r in rows:
            rec: Dict[str, Any] = {}
            for i, c in enumerate(all_cols):
                v = r[i]
                rec[c] = v if not isinstance(v, bytes) else v.decode("utf-8", "ignore")
            # Convert BIGINT to int safely
            if rec.get("GEN_ART_NUMBER") is not None:
                try: rec["GEN_ART_NUMBER"] = int(rec["GEN_ART_NUMBER"])
                except Exception: pass
            # Prefer alloc-side totals when available; falls back to working
            # table values when alloc table isn't present.
            if rec.get("alloc_qty_a") is not None and "ALLOC_QTY" in rec:
                rec["ALLOC_QTY"] = rec["alloc_qty_a"]
            if rec.get("hold_qty_a") is not None and "HOLD_QTY" in rec:
                rec["HOLD_QTY"] = rec["hold_qty_a"]
            rec.pop("alloc_qty_a", None)
            rec.pop("hold_qty_a", None)
            data.append(rec)
        return {"success": True, "data": data, "columns": keys + present,
                "maj_cat": maj_cat, "rdc": rdc, "werks": werks}


@router.get("/var-summary")
def var_summary(
    maj_cat: str,
    werks: str,
    gen_art: int,
    clr: str = "",
    rdc: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """Per-VAR_ART × SZ drill for ONE OPT (WERKS, MAJ_CAT, GEN_ART, CLR).

    Returns one row per (VAR_ART, SZ) from ARS_ALLOC_WORKING with:
    VAR_DESC, MRP, SZ_MBQ, SZ_STK, SZ_REQ, ALLOC_QTY, HOLD_QTY, FNL_Q,
    FNL_Q_REM, ALLOC_STATUS, SKIP_REASON, ALLOC_WAVE, ALLOC_ROUND,
    ALLOC_REMARKS, FROM_HOLD_QTY.
    """
    A_TBL = "ARS_ALLOC_WORKING"
    de = get_data_engine()
    with de.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        if not _table_exists(conn, A_TBL):
            return {"success": True, "data": [], "maj_cat": maj_cat,
                    "werks": werks, "gen_art": gen_art, "clr": clr, "rdc": rdc}
        ac = _get_columns(conn, A_TBL)
        if not all(k in ac for k in ("WERKS", "MAJ_CAT", "GEN_ART_NUMBER",
                                       "VAR_ART", "SZ")):
            return {"success": True, "data": [], "maj_cat": maj_cat,
                    "werks": werks, "gen_art": gen_art, "clr": clr, "rdc": rdc}
        # Optional columns
        var_cols = {
            "RDC", "VAR_DESC", "MRP", "PAK_SZ", "OPT_TYPE",
            "OPT_PRIORITY_RANK", "ST_RANK", "IS_NEW", "I_ROD",
            "CONT", "SZ_MBQ", "SZ_MBQ_WH", "SZ_STK", "SZ_REQ", "SZ_REQ_WH",
            "FNL_Q", "FNL_Q_REM",
            "POOL_CONSUMED", "SHIP_QTY", "HOLD_QTY", "ALLOC_QTY",
            "FROM_HOLD_QTY",
            "ALLOC_STATUS", "SKIP_REASON", "ALLOC_REMARKS",
            "ALLOC_WAVE", "ALLOC_ROUND",
            # Plain-language result (alloc_notes.py, Part 8.38)
            "ALLOC_RESULT", "ALLOC_WHY", "ALLOC_NOTE", "ALLOC_STEPS",
        }
        present = [c for c in var_cols if c in ac]
        sel_list = ", ".join(f"[{c}]" for c in present)

        params: Dict[str, Any] = {"mc": maj_cat, "werks": werks,
                                    "ga": int(gen_art), "clr": clr or ""}
        rdc_filter = ""
        if rdc:
            params["rdc"] = rdc
            rdc_filter = " AND [RDC] = :rdc"
        sql = f"""
            SELECT [WERKS], [MAJ_CAT], [GEN_ART_NUMBER], [CLR],
                   [VAR_ART], [SZ], {sel_list}
            FROM [{A_TBL}] WITH (NOLOCK)
            WHERE [MAJ_CAT] = :mc
              AND [WERKS] = :werks
              AND TRY_CAST([GEN_ART_NUMBER] AS BIGINT) = :ga
              AND ISNULL([CLR],'') = :clr
              {rdc_filter}{_scope_and(rls, ac)}
            ORDER BY [VAR_ART], [SZ]
        """
        rows = conn.execute(text(sql), params).fetchall()
        keys = ["WERKS", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "VAR_ART", "SZ"]
        all_cols = keys + present
        data = []
        for r in rows:
            rec: Dict[str, Any] = {}
            for i, c in enumerate(all_cols):
                v = r[i]
                rec[c] = v if not isinstance(v, bytes) else v.decode("utf-8", "ignore")
            if rec.get("GEN_ART_NUMBER") is not None:
                try: rec["GEN_ART_NUMBER"] = int(rec["GEN_ART_NUMBER"])
                except Exception: pass
            if rec.get("VAR_ART") is not None:
                try: rec["VAR_ART"] = int(rec["VAR_ART"])
                except Exception: pass
            data.append(rec)
        return {"success": True, "data": data, "columns": keys + present,
                "maj_cat": maj_cat, "werks": werks, "gen_art": gen_art,
                "clr": clr, "rdc": rdc}


@router.get("/sloc-breakdown")
def sloc_breakdown(
    maj_cat: str,
    rdc: Optional[str] = None,
    werks: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """SLOC-wise inventory breakdown for STORE_STOCK drill.

    The SLOC columns on ARS_LISTING are dynamic (discovered from the
    grid table at generate time). Returns the SUM of each SLOC column
    for the selected (MAJ_CAT [, RDC] [, WERKS]) — one entry per SLOC.
    Plus STK_TTL grand-total for sanity.
    """
    if not (maj_cat or "").strip():
        return {"success": True, "data": [], "maj_cat": maj_cat,
                "rdc": rdc, "werks": werks}
    de = get_data_engine()
    with de.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        if not _table_exists(conn, LISTING_TABLE):
            return {"success": True, "data": [], "maj_cat": maj_cat,
                    "rdc": rdc, "werks": werks}
        cols = _get_columns(conn, LISTING_TABLE)
        # Identity / known calc columns — everything else that's numeric is
        # treated as a SLOC. This mirrors how Part 1 builds the table:
        # SLOC cols = grid stock cols not in the skip set.
        non_sloc = {
            "WERKS", "RDC", "MAJ_CAT", "GEN_ART_NUMBER", "CLR", "GEN_ART_DESC",
            "STK_TTL", "STR", "IS_NEW", "OPT_TYPE", "ACS_D", "ALC_D",
            "ACS_D_BASE", "ACS_GR", "MIX_F",
            "AUTO_GEN_ART_SALE", "AGE", "LISTING", "I_ROD",
            "CLR_MIN", "CLR_MAX", "FOCUS_W_CAP", "FOCUS_WO_CAP",
            "RL_HOLD_QTY", "MSA_FNL_Q", "VAR_COUNT", "VAR_FNL_COUNT",
            "PER_OPT_SALE", "OPT_MBQ", "OPT_REQ",
            "OPT_MBQ_WH", "OPT_REQ_WH", "OPT_REQ_ROD", "EXCESS_STK",
            "ST_RANK", "MAX_DAILY_SALE",
            "FINAL_OPT_TYPE", "ALLOC_BATCH_ID", "ALLOC_TYPE",
            "OPT_TYPE_REASON", "FOCUS_FLAG", "CLR_CAP_MODE", "STR_BOOST_PCT",
            "MJ_MBQ", "MJ_STK_TTL", "MJ_REQ",
            "M_VND_CD", "RNG_SEG", "MACRO_MVGR", "MICRO_MVGR", "FAB",
        }
        # SLOC candidates: numeric (FLOAT-typed) columns not in the non_sloc set,
        # not ending in _REQ / _MBQ / _CONT / _STK_TTL / _STR / _OPT_CNT
        # / _DISP_Q / _WEIGHTAGE / _PER_OPT_SALE / _GRID_GROUP / _GROUP / _REM
        # (all of which are grid-prefix calc columns, not SLOC stock).
        bad_suffixes = ("_REQ", "_MBQ", "_CONT", "_STK_TTL", "_STR",
                        "_OPT_CNT", "_DISP_Q", "_WEIGHTAGE", "_PER_OPT_SALE",
                        "_GRID_GROUP", "_GROUP", "_REM", "_REASON")
        # We need data-type info to skip non-numeric — re-query INFORMATION_SCHEMA.
        type_rows = conn.execute(text(
            "SELECT COLUMN_NAME, DATA_TYPE FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME = :t"
        ), {"t": LISTING_TABLE}).fetchall()
        type_map = {r[0]: (r[1] or "").lower() for r in type_rows}
        numeric_types = {"float", "real", "int", "bigint", "smallint",
                         "tinyint", "decimal", "numeric", "money", "smallmoney"}
        sloc_cols = []
        for c in cols:
            if c in non_sloc:
                continue
            if type_map.get(c, "") not in numeric_types:
                continue
            if any(c.upper().endswith(s) for s in bad_suffixes):
                continue
            if c.upper().startswith("H_") or c.upper().startswith("GH_"):
                continue
            sloc_cols.append(c)

        params: Dict[str, Any] = {"mc": maj_cat}
        where_parts = ["[MAJ_CAT] = :mc"]
        if rdc:
            params["rdc"] = rdc
            where_parts.append("[RDC] = :rdc")
        if werks:
            params["werks"] = werks
            where_parts.append("[WERKS] = :werks")
        where_sql = " AND ".join(where_parts + _scope_parts(rls, cols))   # + data scope

        # Single roundtrip — sum every SLOC + STK_TTL together.
        agg_exprs = [f"ISNULL(SUM(TRY_CAST([{c}] AS FLOAT)), 0) AS [{c}]"
                     for c in sloc_cols]
        agg_exprs.append("ISNULL(SUM(TRY_CAST([STK_TTL] AS FLOAT)), 0) AS [STK_TTL]")
        sql = f"""
            SELECT {', '.join(agg_exprs)}, COUNT(*) AS row_count
            FROM [{LISTING_TABLE}] WITH (NOLOCK)
            WHERE {where_sql}
        """
        row = conn.execute(text(sql), params).fetchone()
        if row is None:
            return {"success": True, "data": [], "stk_ttl": 0, "row_count": 0,
                    "maj_cat": maj_cat, "rdc": rdc, "werks": werks}

        data = []
        for i, c in enumerate(sloc_cols):
            qty = float(row[i] or 0)
            if qty > 0:
                data.append({"sloc": c, "qty": int(round(qty))})
        # Sort descending by qty
        data.sort(key=lambda x: x["qty"], reverse=True)
        stk_ttl  = int(round(float(row[len(sloc_cols)] or 0)))
        row_cnt  = int(row[len(sloc_cols) + 1] or 0)
        return {"success": True, "data": data, "stk_ttl": stk_ttl,
                "row_count": row_cnt, "sloc_count": len(sloc_cols),
                "maj_cat": maj_cat, "rdc": rdc, "werks": werks}


@router.get("/contribution")
def listing_contribution(
    maj_cats: Optional[str] = None,
    current_user: User = Depends(get_current_user), rls: Scope = Depends(get_data_scope),
):
    """
    Per-RDC contribution: total stock vs allocated qty for the selected
    MAJ_CAT(s). Drives the live "RDC Stock vs Alloc" chart on the listing
    page. When `maj_cats` is empty, returns the all-MAJ_CAT view.
    """
    mc_list = [m.strip() for m in (maj_cats or "").split(",") if m.strip()]
    de = get_data_engine()
    with de.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED")
        if not _table_exists(conn, FINAL_TABLE):
            return {"success": True, "data": [], "maj_cats": mc_list}
        fc = _get_columns(conn, FINAL_TABLE)
        if "ALLOC_QTY" not in fc or "RDC" not in fc:
            return {"success": True, "data": [], "maj_cats": mc_list}
        stk_col = next((c for c in ("STK_TTL", "STK", "STOCK_QTY") if c in fc), None)
        params: Dict[str, Any] = {}
        where = ""
        if mc_list and "MAJ_CAT" in fc:
            keys = ", ".join(f":mc_{i}" for i in range(len(mc_list)))
            where = f"WHERE [MAJ_CAT] IN ({keys})"
            for i, m in enumerate(mc_list):
                params[f"mc_{i}"] = m
        scope_and = _scope_and(rls, fc)                                      # data scope
        if scope_and:
            where = (where or "WHERE 1=1") + scope_and
        stk_sel = (f"ROUND(ISNULL(SUM(TRY_CAST([{stk_col}] AS FLOAT)),0),0)"
                   if stk_col else "0")
        rows = conn.execute(text(f"""
            SELECT [RDC],
                   {stk_sel} AS stock,
                   ROUND(ISNULL(SUM(TRY_CAST([ALLOC_QTY] AS FLOAT)),0),0) AS alloc
            FROM [{FINAL_TABLE}]
            {where}
            GROUP BY [RDC]
            ORDER BY [RDC]
        """), params).fetchall()
        return {
            "success": True,
            "maj_cats": mc_list,
            "data": [
                {"rdc": r[0], "stock": int(r[1] or 0), "alloc": int(r[2] or 0)}
                for r in rows if r[0]
            ],
        }


# One-off schema migration (sp_rename across every table), no screen calls it —
# super admin only (was open to any logged-in user).
@router.post("/migrate-columns")
def migrate_dpn_sald_columns(current_user: User = Depends(RequireRoles(["SUPER_ADMIN"]))):
    """
    Rename DPN → ACS_D and SAL_D → ALC_D in ALL database tables.
    Scans every user table for these columns and renames them using sp_rename.
    Safe to run multiple times — skips tables that already have the new names.
    """
    de = get_data_engine()
    results = {"renamed": [], "skipped": [], "errors": []}

    with de.connect() as conn:
        # Find ALL tables that have DPN or SAL_D columns
        col_rows = conn.execute(text("""
            SELECT TABLE_NAME, COLUMN_NAME
            FROM INFORMATION_SCHEMA.COLUMNS
            WHERE COLUMN_NAME IN ('DPN', 'SAL_D')
              AND TABLE_SCHEMA = 'dbo'
            ORDER BY TABLE_NAME, COLUMN_NAME
        """)).fetchall()

        rename_map = {"DPN": "ACS_D", "SAL_D": "ALC_D"}

        for tbl, col in col_rows:
            new_col = rename_map.get(col)
            if not new_col:
                continue

            # Check if new column already exists (don't rename if it does)
            existing = conn.execute(text("""
                SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_NAME = :tbl AND COLUMN_NAME = :new_col AND TABLE_SCHEMA = 'dbo'
            """), {"tbl": tbl, "new_col": new_col}).scalar()

            if existing:
                results["skipped"].append(f"{tbl}.{col} (already has {new_col})")
                continue

            try:
                conn.execute(text(
                    f"EXEC sp_rename '[{tbl}].[{col}]', '{new_col}', 'COLUMN'"
                ))
                conn.commit()
                results["renamed"].append(f"{tbl}.{col} → {new_col}")
                logger.info(f"Renamed {tbl}.{col} → {new_col}")
            except Exception as e:
                results["errors"].append(f"{tbl}.{col}: {str(e)[:100]}")
                logger.warning(f"Failed to rename {tbl}.{col}: {e}")

        # Verify: count remaining DPN/SAL_D columns
        remaining = conn.execute(text("""
            SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS
            WHERE COLUMN_NAME IN ('DPN', 'SAL_D') AND TABLE_SCHEMA = 'dbo'
        """)).scalar()
        results["remaining_old_columns"] = remaining

    total = len(results["renamed"])
    return {
        "success": True,
        "message": f"Renamed {total} columns. {len(results['skipped'])} skipped, {len(results['errors'])} errors, {remaining} remaining.",
        "data": results
    }


@router.get("/export")
def export_listing(
    filters: Optional[str] = None,
    table: str = Query("working", pattern="^(listing|working|alloc)$"),
    current_user: User = Depends(ACC_EXPORT), rls: Scope = Depends(get_data_scope),
):
    """Export active table (Working, Full Listing, or Alloc) to Excel."""
    import pandas as pd

    tbl = {"working": FINAL_TABLE, "alloc": ALLOC_TABLE}.get(table, LISTING_TABLE)
    de = get_data_engine()
    with de.connect() as conn:
        if not _table_exists(conn, tbl):
            raise HTTPException(404, f"{tbl} not found.")

        cols = _get_columns(conn, tbl)
        where_parts, params = _build_filter_where(filters, set(cols))
        where_parts += _scope_parts(rls, cols)          # data scope (stores / MAJ_CATs)
        where_sql = (" WHERE " + " AND ".join(where_parts)) if where_parts else ""

        col_list = ", ".join(f"[{c}]" for c in cols)
        order = _safe_order(cols, table)
        sql = f"SELECT {col_list} FROM [{tbl}]{where_sql} ORDER BY {order}"
        df = pd.read_sql(text(sql), conn, params=params)

    sheet = {"working": "ARS_LISTING_WORKING", "alloc": "ARS_ALLOC_WORKING"}.get(table, "ARS_LISTING")
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet)
    buf.seek(0)

    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=ARS_LISTING_{len(df)}_rows.xlsx"}
    )
