"""
Data Dictionary API
===================
CRUD on ARS_DATA_DICTIONARY — a reference of every important column:
its abbreviation/full form, purpose in plain words, the tables it lives in,
and the algorithm/formula behind it. Backs the Data Dictionary UI page so
any user can look up what a column means.

Endpoints:
  GET    /data-dictionary            – list entries (optional ?q= search)
  POST   /data-dictionary            – create one entry
  PUT    /data-dictionary/{entry_id} – update one entry
  DELETE /data-dictionary/{entry_id} – delete one entry
"""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import text
from loguru import logger

from app.database.session import get_data_engine
from app.schemas.common import APIResponse
from app.security.dependencies import get_current_user, RequireAccess
from app.models.rbac import User


router = APIRouter(prefix="/data-dictionary", tags=["Data Dictionary"])

CREATE = RequireAccess("PAGE_DATA_DICTIONARY", "CREATE")
EDIT = RequireAccess("PAGE_DATA_DICTIONARY", "EDIT")
DELETE = RequireAccess("PAGE_DATA_DICTIONARY", "DELETE")
EXPORT = RequireAccess("PAGE_DATA_DICTIONARY", "EXPORT")

TABLE = "ARS_DATA_DICTIONARY"


# ── Schemas ─────────────────────────────────────────────────────────────────
class DictEntryPayload(BaseModel):
    column_name:    str
    abbreviation:   Optional[str] = None   # full form / expansion of the name
    purpose:        Optional[str] = None   # what it means, in plain words
    related_tables: Optional[str] = None   # comma-separated table names
    formula:        Optional[str] = None   # algorithm / formula, if derived
    module:         Optional[str] = None   # pipeline area: MSA, Grid, Listing…


class DictEntryUpdate(BaseModel):
    column_name:    Optional[str] = None
    abbreviation:   Optional[str] = None
    purpose:        Optional[str] = None
    related_tables: Optional[str] = None
    formula:        Optional[str] = None
    module:         Optional[str] = None


# ── Seed rows — the core ARS vocabulary, loaded once on first use ───────────
SEED = [
    # (column, abbreviation/full form, purpose, related tables, formula, module)
    ("FNL_Q", "Final Quantity", "Free-to-allocate stock per option per RDC. The single number every later step splits.",
     "ARS_MSA_GEN_ART, ARS_MSA_TOTAL, ARS_MSA_VAR_ART", "Free stock = warehouse stock minus what's already promised, never below zero:  FNL_Q = MAX(STK_QTY − PEND_QTY, 0).", "MSA"),
    ("STK_QTY", "Stock Quantity", "Raw warehouse stock counted from allowed SLOCs before pending is subtracted.",
     "et_msa_stk, ARS_MSA_GEN_ART", "Add up warehouse stock across the allowed storage locations (SLOCs), per article × RDC. Source view: VW_ET_MSA_STK_WITH_MASTER.", "MSA"),
    ("PEND_QTY", "Pending Quantity", "Pieces already promised to stores by earlier runs but not yet delivered.",
     "MASTER_ALC_PEND, ARS_MSA_GEN_ART", "Add up every open (not-yet-delivered) pending for the article × RDC.", "MSA"),
    ("ARS_PEND", "ARS Pending", "Pending created by ARS runs themselves (subset of PEND_QTY).",
     "MASTER_ALC_PEND", "The slice of PEND_QTY whose open delivery orders were raised by ARS runs (not other systems).", "MSA"),
    ("SEG", "Segment", "Top split of merchandise: APP (apparel) or GM (general merchandise).",
     "ARS_MSA_GEN_ART, vw_master_product", "Read from the product master — no calculation.", "Master"),
    ("DIV", "Division", "Merchandise division, e.g. MENS, LADIES, HH.",
     "ARS_MSA_GEN_ART, vw_master_product", "Read from the product master — no calculation.", "Master"),
    ("SUB_DIV", "Sub-Division", "Division subdivision, e.g. MU (mens upper).",
     "ARS_MSA_GEN_ART, vw_master_product", "Read from the product master — no calculation.", "Master"),
    ("MAJ_CAT", "Major Category", "The planning unit — budgets, grids and runs are per MAJ_CAT (e.g. M_TEES_HS).",
     "ARS_MSA_GEN_ART, ARS_GRID_HIERARCHY, ARS_LISTING", "Read from the product master — no calculation.", "Master"),
    ("SSN", "Season", "Season tag of the article: A, NA, OC, PW, S, SSNL, W.",
     "ARS_MSA_GEN_ART, vw_master_product", "Read from the product master — no calculation.", "Master"),
    ("GEN_ART_NUMBER", "Generic Article Number", "Style-level article id before colour/size split.",
     "ARS_MSA_GEN_ART, retail_gen_article", "Read from the article master — no calculation.", "Master"),
    ("CLR", "Colour", "Colour of the generic article. One OPT = GEN_ART × CLR at one store.",
     "ARS_MSA_GEN_ART, ARS_LISTING", "Read from the article master — no calculation.", "Master"),
    ("WERKS", "Plant / Store code (SAP term)", "The store the row belongs to. Same as ST_CD in master tables.",
     "ARS_LISTING, ARS_ALLOC_WORKING, Master_ALC_INPUT_ST_MASTER", "Read from the store master — no calculation (SAP plant code = ST_CD).", "Master"),
    ("RDC", "Regional Distribution Centre", "The STORE's own warehouse, on every table: store master, MSA (where the output ST_CD column is renamed RDC and names the warehouse whose stock the row is), LISTING, ALLOC, and — since 2026-10-14 — ARS_PEND_ALC, ARS_BDC_HISTORY and ARS_NL_TBL_HOLD_TRACKING too. The warehouse a line ships FROM is SRC_RDC; MSA deducts pending and holds by SRC_RDC, never by the ledgers' RDC.",
     "Master_ALC_INPUT_ST_MASTER, ARS_MSA_GEN_ART, ARS_LISTING, ARS_ALLOC_WORKING, ARS_PEND_ALC, ARS_BDC_HISTORY, ARS_NL_TBL_HOLD_TRACKING",
     "Read from the store master (store→RDC mapping) — no calculation. History: between 2026-10-05 and 2026-10-14 RDC on the pending and hold ledgers held the dispatch warehouse; rows from that window keep it there until scripts/041_src_rdc_concept.py re-stamps them, and every reader falls back to RDC when SRC_RDC is blank, which is exact for them.", "Master"),
    ("HUB", "Hub", "Delivery hub between RDC and stores; used for grouping and truck planning.",
     "Master_ALC_INPUT_ST_MASTER", "Read from the store master — no calculation.", "Master"),
    ("LISTING", "Store Listed", "1 = the store takes part in allocation; anything else = it is left out everywhere. VW_MASTER_STORE shows only LISTING = 1 stores.",
     "Master_ALC_INPUT_ST_MASTER, VW_MASTER_STORE", "Read from the store master — no calculation.", "Master"),
    ("IS_ACTIVE", "Store Active (plant master)", "VW_MASTER_STORE: 0 when the Snowflake plant master says the store is closed or inactive, else 1. A store with no plant-master row counts as active.",
     "VW_MASTER_STORE", "0 when GD_SF_STORE_PLANT_MASTER.ST_STAT = 'IN-ACT', or OLD_NEW = 'CLOSED', or ST_CL_DT ≤ today; else 1.", "Master"),
    ("HAS_PLANT", "In Plant Master", "VW_MASTER_STORE: 1 when the store has a row in the Snowflake store plant master (GD_SF_STORE_PLANT_MASTER), so its zone, region, state and status are known; 0 = those show 'NA'.",
     "VW_MASTER_STORE", "1 if a plant-master row matches ST_CD (trimmed, upper case), else 0. Two rows for one code: the ACT row is used, then the latest opening date.", "Master"),
    ("ST_CL_DT", "Store Close Date", "The date the store closed (or will close), from the Snowflake store plant master. Empty = no close date.",
     "GD_SF_STORE_PLANT_MASTER (date since 20-Nov-2026, text before), VW_MASTER_STORE (date)", "A date as it is, or parsed from text: '15-Jan-23' / '15-Jan-2023' / '1/24/2026' (US month/day/year) / '2023-01-15'. 'NA', '0.00', blanks and dates before 1901 (Excel's zero date 30-12-1899) → empty. PLANT_OP_DT (opening date) is read the same way.", "Master"),
    ("MANUAL_ST_PRIORITY", "Manual Store Priority", "Optional manual pin for a store's ST_RANK. Positive integer P forces the store to ST_RANK=P inside every MAJ_CAT it is listed in; blank/0/negative = ranked by W_SCORE. Non-manual stores keep score order but skip pinned slots (per MAJ_CAT).",
     "Master_ALC_INPUT_ST_MASTER", "If a positive number P is entered, force this store to rank P in every MAJ_CAT it appears in. If blank, 0 or negative, rank it automatically by W_SCORE instead.", "Listing"),
    ("AUTO_ST_RANK", "Auto Store Rank (score-only)", "The store's rank by W_SCORE alone, ignoring manual pins — the ST_RANK it would get with no override. Audit column for comparing against the final ST_RANK; never read by the allocation engine.",
     "ARS_STORE_RANKING", "Rank the stores in each MAJ_CAT by W_SCORE (highest first; ties broken by store code). Manual pins are ignored here.", "Listing"),
    ("RANK_DELTA", "Rank Delta", "AUTO_ST_RANK − ST_RANK. Positive = the pin promoted the store; negative = pushed down by another store's pin; 0 = unaffected.",
     "ARS_STORE_RANKING", "RANK_DELTA = AUTO_ST_RANK − ST_RANK.  Positive = a pin promoted this store; negative = a pin pushed it down; 0 = unchanged.", "Listing"),
    ("OPT_TYPE", "Option Type", "For one option (one colour of an article) at one store, the decision this run made and whether it will ship. Set once during Listing; every option gets exactly one value. Only RL/TBC/TBL are actually allocated stock — L and MIX are review-only (they fail the eligibility stock-gate). RL = Repeated Listed (already carried, refill). TBC = To Be Continued (below shelf-need, replenish). TBL = To Be Listed (sold-out with fresh supply). L = Listed/Covered (enough stock, nothing to add). MIX = nothing to send. After the tagging, the MIX options of a store × MAJ_CAT are rolled into MIX lines (GEN_ART_NUMBER 0, CLR 'MIX') at the grain MIX_MODE picks; MIX lines are never allocated.",
     "ARS_LISTING, ARS_ALLOC_WORKING", "First set the shelf-need  g = Stock% (0.60) × ACS_D  (if ACS_D is blank use 18). Then check the option in this order and STOP at the first match: "
     "(1) MIX — stock < g AND no fresh supply AND no hold (nothing to send). "
     "(2) L — stock ≥ g AND no fresh supply AND no hold (already covered → NOT shipped). "
     "(3) RL — stock ≥ g AND (supply OR hold), OR a sold-out option (stock ≤ 0) that has only a hold and no supply (refill / release the hold). "
     "(4) TBC — 0 < stock < g AND (supply OR hold) (below shelf-need, replenish). "
     "(5) TBL — sold-out (stock ≤ 0) AND fresh supply > 0 (send a first listing). "
     "Anything left over → MIX (safety net; with the rules above it is never reached). "
     "Inputs: stock = STK_TTL, supply = MSA_FNL_Q, hold = RL_HOLD_QTY.", "Listing"),
    ("OPT_STATUS", "Option Status (post-allocation)", "The AFTER-allocation verdict per option — what the option became once the run shipped (or didn't). Complements OPT_TYPE (the BEFORE-allocation decision) and ALLOC_STATUS (the mechanical row result). Values: NL = Newly Listed (TBL that shipped and reached cover), RL = Repeated Listed (refilled, or TBC graduated), WRL = Waiting RL (live option, nothing allocated this run), UNQ = UNQualified this run (new/TBL option, nothing allocated — symmetric with WRL; renamed from 'TBL' 2026-07-31 to avoid colliding with the OPT_TYPE value), L = Listed/Covered (passthrough / covered leftover), MIX = shipped something but the display is still under threshold. Every option gets one of these six — there is no 'NA'.",
     "ARS_LISTING_WORKING → _PARKED → _HISTORY (in history from runs of 2026-12-03 on; NULL there for runs approved up to 2026-12-02)", "Computed after allocation on post-alloc stock  post = STK_TTL + ALLOC_QTY  against the shelf-need  g = Stock% (0.60) × ACS_D  (18 if blank). Check in order, STOP at first match: "
     "(1) OPT_TYPE L → L.  (2) OPT_TYPE MIX → MIX.  "
     "(3) RL with nothing allocated → WRL (waiting).  (4) TBL with nothing allocated → UNQ (unqualified this run). "
     "(5) post < g → MIX — shipped but still under the display threshold (also catches TBC that got 0). "
     "(6) TBL → NL (shipped and covered).  (7) TBC → RL (shipped to full cover, graduated). "
     "(8) RL → RL (refilled).  (9) any covered leftover: shipped → RL, untouched → L.", "Listing"),
    ("ACS_D", "Accessories Density (display quantity)", "How many pieces ONE option occupies on the store floor (default 18). Used as the classification yardstick — it is NOT a daily sales number (velocity uses MAX_DAILY_SALE).",
     "ARS_LISTING settings", "A fixed shelf display quantity per option (18 if blank). Used only to set the 'enough stock' line  g = Stock% × ACS_D  that OPT_TYPE checks against. With business rule LST_ONE_GROWTH on, listing grows it once by the display growth: ACS_D = ACS_D × DISP_GR_DGR (original kept in ACS_D_BASE).", "Listing"),
    ("ACS_D_BASE", "Accessories Density before growth", "The store × MAJ_CAT ACS_D as maintained in the display master, before the one growth number (business rule LST_ONE_GROWTH) multiplies it. Same as ACS_D when the rule is off.",
     "ARS_LISTING, ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Copied from ARS_CALC_ST_MAJ_CAT.ACS_D in listing Part 3.5 (and Part 3.7 for MIX lines), in the same step that loads ACS_D. The per-option sale rate (PER_OPT_SALE) counts options with this value when the rule is on. Blank when the store × MAJ_CAT has no master row.", "Listing"),
    ("ACS_GR", "Growth used on ACS_D", "The display growth (DISP_GR_DGR) the run multiplied ACS_D by; 1 when the one growth number (business rule LST_ONE_GROWTH) is off or GR is blank / 0.",
     "ARS_LISTING, ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Rule on: ACS_GR = DISP_GR_DGR of the store × MAJ_CAT (blank, 0 or negative → 1) and ACS_D = ACS_D_BASE × ACS_GR. Rule off: ACS_GR = 1. A MANUAL_DENSITY override replaces ACS_D as typed and leaves ACS_GR as it was.", "Listing"),
    ("MIX_MODE", "MIX-line aggregation", "Run setting (mix_mode, Listing page › MIX-LINE AGGREGATION; honoured since 2026-12-04, option slot plan Phase 2): how the MIX options of a store × MAJ_CAT are rolled into MIX lines. MAJ + RNG (st_maj_rng, default) = one MIX line per store × MAJ_CAT × range segment; MAJ only (st_maj) = one MIX line per store × MAJ_CAT (the lines before 4-Dec, segment blank); Each = no merge. MIX lines are never allocated, so the choice changes how many MIX lines show, never what ships. Picking MAJ only gives back the old lines.",
     "ARS_LISTING_SESSIONS.REQUEST_JSON, AppSettings listing.mix_mode, ARS_RUN_PARAMS_AUDIT", "MIX line = GEN_ART_NUMBER 0, CLR / GEN_ART_DESC / OPT_TYPE 'MIX', the stock and sale columns summed over its MIX options, ACS_D / ALC_D from ARS_CALC_ST_MAJ_CAT. Segment of a MIX option = product master RNG_SEG, trimmed, 'NA' when blank; article not in the master → segment blank.", "Listing"),
    ("MIX_FACTOR", "MIX factor (setting)", "How many more pieces a MIX slot holds than a normal option slot. Page value on Listing › MIX-LINE AGGREGATION (default 1.2, 0.5–5) plus optional values per MAJ_CAT (Per category… window, table ARS_MIX_FACTOR, every change in ARS_MIX_FACTOR_LOG with who and when, IST). Read once at run start and stamped on MIX lines as MIX_F. From the slot counter (option slot plan Phase 3): MIX slots = MIX pieces ÷ (ACS_D × MIX factor). Example: 34 MIX pieces, ACS_D 12, factor 1.2 → 34 ÷ 14.4 = 2.4 slots.",
     "ARS_MIX_FACTOR, ARS_MIX_FACTOR_LOG, AppSettings listing.mix_factor, ARS_RUN_PARAMS_AUDIT (LISTING / mix_factor and MIX_FACTOR / <MAJ_CAT>)", "MIX factor of a MAJ_CAT = its ARS_MIX_FACTOR row, else the page value.", "Listing"),
    ("MIX_F", "MIX factor used", "The MIX factor the run used for this MIX line (its MAJ_CAT's own value, else the page value). Blank on every row that is not a MIX line. The slot counter reads it (MIX slots).",
     "ARS_LISTING, ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "MIX_F = ARS_MIX_FACTOR.MIX_FACTOR of the MAJ_CAT, else the run's mix_factor (default 1.2); only where OPT_TYPE = 'MIX'.", "Listing"),
    ("SLOT_COUNTER", "Slot counter (setting)", "Listing page › Slot counter (Off by default). When On, every store × MAJ_CAT wall's slots are counted step by step — MIX, live options, TBC, new options round by round, NO_SLOT, OPEN — before allocation (steps 1–2) and after it (every step). Report only: nothing it writes changes what ships. Results: Reports › Slot Board.",
     "AppSettings listing.slot_counter (+ slot_plan_basis, slot_plan_zero, slot_option_growth, slot_live_rule, slot_half_from), ARS_RUN_PARAMS_AUDIT (SLOTS / …)", "Off = no count, no slot tables (an Off run drops the last run's).", "Listing"),
    ("SLOT_STAGE", "Count stage", "LISTING = the count before allocation (steps 1–2: MIX and live options; ROOM1 = free slots); END = the final count after allocation.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Part 7.5 writes LISTING; Part 8.45 replaces it with END.", "Listing"),
    ("MJ_SLOT_PLAN", "Slots on the wall", "Option slots the store × MAJ_CAT wall has.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "ROUND_HALF_UP(MJ_OPT_CNT).", "Listing"),
    ("MJ_SLOT_MIX1", "MIX slots (step 1)", "Slots the MIX pieces take before anything else.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Σ per bag ROUND_HALF_UP(bag pieces ÷ (ACS_D × MIX_F)); bag = range segment (MAJ + RNG), one bag (MAJ only), each option (Each).", "Listing"),
    ("MJ_SLOT_L", "Live option slots (step 2)", "Slots the live options (L / RL) fill with their store pieces.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Σ MAX(displays(STK_TTL), 1); displays = whole ACS_D + 1 when the rest ≥ Stock % × ACS_D, at most I_ROD (I_ROD rule: I_ROD slots).", "Listing"),
    ("MJ_SLOT_ROOM1", "Free before allocation", "Slots still free after MIX and live options — what new options and TBC can use.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MJ_SLOT_PLAN − slots used after step 2 (0 when over).", "Listing"),
    ("MJ_SLOT_RLX", "RL refill slots", "More slots: RL refills that complete another display.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Σ displays(STK + sent) − slots already held, RL sent only (Fill rule).", "Listing"),
    ("MJ_SLOT_TBC", "TBC slots (step 3)", "Slots TBC options take when stock + sent reaches display (they count as RL).",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Σ displays(STK + sent) of TBC at display; a ½-slot TBC takes ½.", "Listing"),
    ("MJ_SLOT_MIX2", "More MIX slots (step 3)", "More MIX slots after TBC below display join their MIX bag.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MIX slots now − MIX slots before.", "Listing"),
    ("MJ_SLOT_ROOM2", "Free before new options", "Slots free when new options (TBL) start.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MJ_SLOT_PLAN − slots used after step 3.", "Listing"),
    ("MJ_SLOT_NL", "New option slots (step 4)", "Slots new options (NL) take, round by round in sending order.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "One slot per display per round while slots are free (grids basis: and the grid value has room).", "Listing"),
    ("MJ_SLOT_FILL", "Open-slot fill slots", "Of the NL slots: the ones the open-slot fill filled — new options sent after the category need was used up, because the wall still had open slots (Listing › Open-Slot Fill On).",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Count of round-1 NL slots of designs whose listing row carries the fill's trace (ALLOC_REMARKS LIKE '%.SLOT_FILL.rk%').", "Listing"),
    ("MJ_SLOT_NOSLOT", "NO_SLOT designs (step 5)", "New options sent to the wall with no free slot (or their grid value full) — the store places them itself.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Count of round-1 TBL sent with no slot.", "Listing"),
    ("MJ_SLOT_HALF", "Half slots", "Slots shared by two half-slot designs (½ slot setting on).",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Designs between ½-from × ACS_D and the display share pair up on one slot.", "Listing"),
    ("MJ_SLOT_MIX3", "More MIX slots (end)", "More MIX slots after new options sent below display join their MIX bag.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MIX slots at the end − MIX slots after step 3.", "Listing"),
    ("MJ_SLOT_MIX", "MIX slots at the end", "MIX slots after every step.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Σ per bag ROUND_HALF_UP(bag pieces ÷ (ACS_D × MIX_F)) at the end.", "Listing"),
    ("MJ_MIX_STK", "MIX pieces at the end", "Pieces in the MIX bags after every step.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MIX lines + TBC / TBL below display (stock + sent).", "Listing"),
    ("MJ_SLOT_USED", "Slots used", "Slots handed out (over the plan included).",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "Highest slot number given.", "Listing"),
    ("MJ_SLOT_OVER", "Slots over the plan", "Slots handed out past the plan (live options and TBC can go over; new options cannot).",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MAX(0, MJ_SLOT_USED − MJ_SLOT_PLAN).", "Listing"),
    ("MJ_SLOT_OPEN", "Open slots", "Slots left free at the end.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "MJ_SLOT_PLAN − MJ_SLOT_USED (0 when over).", "Listing"),
    ("MJ_SLOT_OPEN_WHY", "Why open", "NO_NEED = the MAJ_CAT needed nothing; NEED_USED = sent covered the need; NOTHING_SENT = need left, nothing sent; NO_STOCK = need left, sent less.",
     "ARS_OPT_SLOT_WALL (+ _PARKED, _HISTORY)", "need = MJ_MBQ − MJ_STK_TTL_ORIG (else MJ_REQ); compared with Σ ALLOC_QTY of the wall.", "Listing"),
    ("SLOT_NO", "Slot number", "The slot on the wall, 1 → last (empty on a NO_SLOT line).",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY)", "Handed out in step order.", "Listing"),
    ("SLOT_STEP", "Slot step", "The step that gave the slot (1 MIX, 2 L, 2 RL, 3 TBC, 3 MIX, 4 TBL, 5 NO_SLOT, END MIX, END); on a design, the step of its first slot.",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY), ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("SLOT_TAG", "Slot tag", "What sits on the slot: MIX, the design's final status (L / RL / WRL / NL … from OPT_STATUS), NO_SLOT or OPEN.",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY), ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "OPT_STATUS of the design, except NO_SLOT and ½-slot designs.", "Listing"),
    ("SLOT_HOOKS", "Slots held", "Slots the design holds on its wall.",
     "ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("SLOT_NO_FIRST", "First slot", "The design's first slot number.",
     "ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("SLOT_NO_LAST", "Last slot", "The design's last slot number.",
     "ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("SLOT_OVER", "Over the plan", "1 = the slot (or one of the design's slots) is past the plan; on a NO_SLOT line always 1.",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY), ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("SLOT_HALF", "Half slot", "1 = a half slot (two designs share one).",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY), ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "½ slot setting.", "Listing"),
    ("SLOT_BLOCK_GRID", "Full grid", "Grids basis: the grid whose value was full and gave the design NO_SLOT.",
     "ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter, grids basis.", "Listing"),
    ("SLOT_NOTE", "Slot note", "Plain note: pieces and rounds, why NO_SLOT, why OPEN.",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY), ARS_LISTING_WORKING (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("MIX_BAG", "MIX bag", "The MIX bag a MIX slot belongs to (range segment with MAJ + RNG).",
     "ARS_OPT_SLOT_LINE (+ _PARKED, _HISTORY)", "Slot counter.", "Listing"),
    ("RNG_SEG", "Range Segment (MRP tier)", "Price tier of the option: E (economy), V (value), P (premium), SP (special). The primary grid MJ_RNG_SEG budgets per tier. On a MIX line in Listing it is the segment of the MIX options the line holds (MIX_MODE MAJ + RNG: one MIX line per store × MAJ_CAT × segment); blank with MAJ only.",
     "ARS_GRID_HIERARCHY, ARS_GRID_MJ_*, ARS_LISTING", "Read from the product master / grid hierarchy (price tier) — no calculation. Listing: ISNULL(TRIM(master RNG_SEG), 'NA').", "Grid"),
    ("MERGE_RNG_SEG", "Merged Range Segment", "Combined tier after Merge Rules (e.g. E+V → EV) so budgets are checked on one bucket.",
     "ARS_GRID_HIERARCHY, ARS_MERGE_RULES", "A lookup, not a formula: the Merge Rules screen maps two or more tiers into one bucket (e.g. E+V → EV) so their budgets are checked together.", "Grid"),
    ("MJ_MBQ", "Major-category Minimum Budget Quantity", "How many pieces a store should hold for a MAJ_CAT (per grid key). 0 = no budget set = no constraint, never 'ship zero'.",
     "ARS_GRID_MJ_GEN_ART", "Built in Grid Builder from sales history + display capacity (see MBQ). 0 means 'no budget set' = no constraint, NOT 'ship zero'.", "Grid"),
    ("MJ_REQ", "Major-category Requirement", "Pieces the store still needs today. The allocation walk consumes this per store × MAJ_CAT.",
     "ARS_GRID_MJ_GEN_ART, ARS_ALLOC_WORKING", "What the store still needs = budget minus what it already holds, never below zero:  MJ_REQ = MAX(MJ_MBQ − store stock, 0).", "Grid"),
    ("MBQ_REV / REQ_REV", "Revised MBQ / Requirement", "Growth-lifted budget used by the run. Reads *_MBQ_ORIG so re-runs never compound growth.",
     "ARS_GRID_* tables", "Grow the budget by the growth %:  MBQ_REV = MBQ_ORIG × Growth%.  Remaining need:  REQ_REV = MAX(0, MBQ_REV − STK_TTL).  Always reads the ORIGINAL MBQ so re-runs don't compound growth.", "Grid"),
    ("OPT_MBQ", "Option MBQ", "Pieces one option needs to make a complete display/ratio at a store.",
     "ARS_LISTING", "Add up the size needs of the option:  OPT_MBQ = sum of SZ_MBQ over all its sizes.", "Listing"),
    ("SZ_MBQ", "Size MBQ", "Pieces per size within an option's display ratio (e.g. S3-M2-L2-XL1).",
     "ARS_LISTING, ARS_ALLOC_WORKING", "Split the option's need across sizes by each size's contribution share:  SZ_MBQ = round(CONT × OPT_MBQ), at least 1 when CONT > 0 — per variant article row (a size with 2+ variant articles shares its CONT over them).", "Listing"),
    ("PAK_SZ", "Pak Size", "Warehouse pack multiple — shipments round to whole paks.",
     "ARS_MSA_GEN_ART", "Warehouse pack multiple: the shipped quantity is rounded to whole paks (n × PAK_SZ), capped at SZ_MBQ × I_ROD.", "Allocation"),
    ("STOCK_CONSIDER_DT", "Stock Consider Date", "Information-only run date: the business date the stock figures the run was based on reflect (mandatory; UI defaults to D-1 / yesterday). Stamped on every allocation output row; does NOT enter any stock/MSA/allocation calculation.",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "User-entered at run time; constant across the run's rows", "Allocation"),
    ("PICKING_DT", "Picking Date", "Information-only run date: the planned warehouse picking / dispatch date (mandatory since 2026-07-18; UI leaves it blank so the user picks it consciously each run). Stamped on every allocation output row; does NOT enter any calculation.",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "User-entered at run time; constant across the run's rows", "Allocation"),
    ("CONT", "Contribution %", "Share of each size within an option, from the store's own size plan when it has one (its real sizes, not A / NA, sum above 0 — decided once per store × MAJ_CAT on the whole plan since 2026-11-04; a size missing from it = 0), else the CO plan for every size (sums to 1 over the curve; an option with fewer sizes gets only its sizes' share). For SZ_APPLICABLE='N' categories the fallback fill is Uniform 1/N or stock-based, renormalised to 1. A size held by 2+ variant articles of one option shares its CONT over them by warehouse stock (FNL_Q) since 2026-10-28. Size A / NA is a single-size option: in SZ_APPLICABLE='Y' categories the A / NA rows of an option take CONT 100 % together since 2026-11-03, and real sizes beside them keep their curve (the master keeps A / NA at 0, so a store × MAJ_CAT curve never sums above 100 %). Stored/rounded to 4 decimals (2026-07-18).",
     "Master_CONT_SZ (uploaded Master_CONT_*), ARS_ALLOC_WORKING", "CONT ladder: store plan when its real sizes sum > 0 (CONT_SRC 'ST'), else CO for every size (CONT_SRC 'CO') → fallback (P4_UNIFORM / P3_FNL_Q); ROUND(…, 4); then a shared size split by FNL_Q; then each option's A / NA rows = 1 (split by FNL_Q over 2+ variants)", "Allocation"),
    ("CONT_SRC", "CONT Source", "Which size plan the row's CONT came from: 'ST' = the store's own plan, 'CO' = the company plan (the store has no plan of its own for the MAJ_CAT). One answer per store × MAJ_CAT (since 2026-11-04).",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "'ST' when Σ Master_CONT_SZ CONT of the store's real sizes (not A / NA) for the MAJ_CAT > 0, else 'CO'", "Allocation"),
    ("OPT_CONT_BASE", "Option CONT Base", "Size CONT% cap: the 100 % of a new option (TBL) — the store's whole size plan for the MAJ_CAT (Σ CONT of its real sizes; CO's plan when the store has none), the same plan as CONT. Sizes the article lacks or that had no stock count as missing. Written only when Size CONT % is on; NULL for SZ_APPLICABLE='N' categories (not judged).",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "Σ Master_CONT_SZ CONT of the plan's real sizes (not A / NA, CONT > 0) for the store (CONT_SRC ST) or CO (CONT_SRC CO) × MAJ_CAT", "Allocation"),
    ("OPT_SZ_CNT", "Option Size Count", "Size CONT% cap: how many real sizes the store's size plan has (the sizes behind OPT_CONT_BASE).",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "COUNT of the plan's real sizes with CONT > 0", "Allocation"),
    ("OPT_SZ_NOT_IN_WH", "Sizes Not In Warehouse", "Size CONT% cap: the sizes of the store's size plan the option has no alloc row for (no free warehouse stock at run start, or the article is not made in them), comma separated.",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "Plan sizes with no TBL alloc row for the option", "Allocation"),
    ("FULL_OPT", "Full Option Row", "1 = the row is a full option of its own (size A / NA in an SZ_APPLICABLE='Y' MAJ_CAT, or a VAR_ART on the Size A list); the size CONT% cap passes an option whose full-option row has stock.",
     "ARS_ALLOC_WORKING, ARS_ALLOC_PARKED, ARS_ALLOC_HISTORY", "Same test as the A / NA 100 % rule in Stage B", "Allocation"),
    ("SIZE_CONT_THRESHOLD", "Size CONT % (TBL)", "Run setting (size_cont_threshold, 0–1; default 0.4 since 2026-11-10; 0 = off): a new option (TBL) is skipped with SKIP_REASON R07_SIZE_CONT_LIVE — 'Size CONT% below cap — not dispatched' — when the sizes still in the warehouse at its turn cover less than this share of OPT_CONT_BASE (the store's whole size plan). Judged once, before the option's first piece.",
     "ARS_LISTING_SESSIONS.REQUEST_JSON, AppSettings listing.size_cont_threshold", "share = Σ CONT of the option's real sizes with live pool (each size once) ÷ OPT_CONT_BASE; skip when share < size_cont_threshold", "Allocation"),
    ("MJ_NEED_BASIS", "MJ need check", "Run setting (mj_need_basis, since 2026-11-12; default DISPLAY = the rule so far): what the MAJ_CAT need left is compared with in listing R09, store-broken (before each type and after each round), the MAJ_CAT part of the PRI check (H_MJ_REM) and the TBL MJ_REQ gate. DISPLAY = half the option's display ACS_D (TBL gate: half its OPT_MBQ); OPT_NEED = half the option's own need for its next shipment — send the option when its need is at most 2 × the MAJ_CAT need left, else skip. The COMPLETE send-all step already works this way; the MERGE_RNG_SEG grid and the secondary-grid override keep their own bases.",
     "ARS_LISTING_SESSIONS.REQUEST_JSON, AppSettings listing.mj_need_basis, ARS_RUN_PARAMS_AUDIT", "OPT_NEED: skip when MJ_REQ_REM < 0.5 × need (need = Σ sizes MAX(ROUND(r × OPT_MBQ × CONT), SZ_MBQ) − SZ_STK − SHIP, ≥ 0; listing R09 uses OPT_REQ)", "Allocation"),
    ("SIZE_UPLIFT", "Size uplift (setting)", "Listing page › Size Uplift (Off by default; option slot plan Phase 4). When On, ONE pass after allocation's TBL step (and its hold-release retry) lifts a design whose sizes cover 40–99 % of the store's size plan (OPT_AVAIL_SHARE) to its band's 'lift to' share — 40→60, 60→80, 80→100 by default, never above share × max factor (1.5) — in the sizes it has, using only warehouse pieces nobody else gets, within the category need left (MJ_REQ_REM), sec-cap (any breach = no uplift) and pack size. Ticks: RL, TBC, TBL (default TBL). Only designs that already got pieces; size A / NA full options and categories without a size plan are never touched. No store or design loses a piece it gets with the setting Off.",
     "AppSettings listing.size_uplift (+ size_uplift_types, size_uplift_bands, size_uplift_max_factor), ARS_LISTING_SESSIONS.REQUEST_JSON, ARS_RUN_PARAMS_AUDIT (SIZE_UPLIFT / SIZE_UPLIFT_CAT)", "new total = CEIL(OPT_MBQ × target share × rounds); extra = new total − (STK_TTL [RL / TBC] + pieces sent), capped by MJ_REQ_REM and pool left per size; spread over sizes with pool by CONT (largest remainder), packs half-up", "Allocation"),
    ("SIZE_UPLIFT_BANDS", "Size uplift bands", "The band rows of the size uplift: 'from share-lift to' pairs (default 0.4-0.6,0.6-0.8,0.8-1). A design whose share is from one row's 'from' up to the next row's 'from' is lifted to that row's 'lift to'; below the first row or at 100 %: no change. A MAJ_CAT can have its own rows (Listing › Size Uplift › Per category…, table ARS_SIZE_UPLIFT_BAND; every change in ARS_SIZE_UPLIFT_BAND_LOG with who and when, IST).",
     "AppSettings listing.size_uplift_bands, ARS_SIZE_UPLIFT_BAND (MAJ_CAT, FROM_SHARE, LIFT_TO), ARS_SIZE_UPLIFT_BAND_LOG", "target = MIN(lift to, share × size_uplift_max_factor); none when target ≤ share", "Allocation"),
    ("OPT_AVAIL_SHARE", "Available size share", "Size uplift: the share of the store's size plan this design has — Σ CONT of its available sizes (TBL: sizes it got pieces in or that still had warehouse stock; RL / TBC: also sizes the store holds) ÷ OPT_CONT_BASE, at most 1. Written on every size row of a design the pass looked at (only when the size uplift was On).",
     "ARS_ALLOC_WORKING (+ _PARKED, _HISTORY)", "MIN(Σ CONT of available sizes (each size once) ÷ OPT_CONT_BASE, 1)", "Allocation"),
    ("UPLIFT_TARGET", "Uplift target", "Size uplift: the design's lifted total — the pieces it should have with the store's stock after the uplift (on every size row of a design that fell in a band).",
     "ARS_ALLOC_WORKING (+ _PARKED, _HISTORY)", "CEIL(OPT_MBQ × MIN(lift to, share × max factor) × rounds), rounds = the highest round the design was sent in (≥ 1)", "Allocation"),
    ("UPLIFT_QTY", "Uplift quantity", "Size uplift: extra pieces this size row got from the uplift pass (already inside SHIP_QTY, so the BDC and reports carry them). ALLOC_REMARKS has ';SIZE_UPLIFT(qty=n,share=s%,to=t%,total=T)' and the allocation note says how many came from the uplift. 0 / blank = none.",
     "ARS_ALLOC_WORKING (+ _PARKED, _HISTORY)", "the row's part of (UPLIFT_TARGET − store pieces − pieces sent), limited by need left, pool left, sec-cap and pack", "Allocation"),
    ("SLOT_FILL", "Open-slot fill", "Run setting (Listing › Open-Slot Fill, default Off; option slot plan point 6). Allocation is unchanged while the category need is left. When a store × MAJ_CAT wall's need is used up but it still has open slots (counted with the Slot counter settings), one pass at the end of the MAJ_CAT's allocation sends one display round per open slot to the next new designs in rank that the need stopped (TBL_MJ_REQ_GATE_FAIL, MBQ_CAP_TBL, SKIP_STORE_BROKEN, SKIP_MJ_EXHAUSTED), from warehouse stock nobody else gets. Size checks, pool, pack and — with grid checks on — range-segment need and sec-cap (all grids but the MAJ_CAT one) still apply; the design must get a slot on the wall. Rows it sends: ALLOC_WAVE 'SLOT_FILL', ALLOC_ROUND = last round + 1, ALLOC_REMARKS ';SLOT_FILL(qty=,was=,open=,plan=,total=)'.",
     "AppSettings listing.slot_fill (+ slot_fill_max_x, slot_fill_grid_checks), ARS_LISTING_SESSIONS.REQUEST_JSON, ARS_RUN_PARAMS_AUDIT (SLOT_FILL)", "per size MAX(ROUND(OPT_MBQ × CONT), SZ_MBQ) − size stock, pack half-up, ≤ pool; design total ≤ slot_fill_max_x × ACS_D (0 = no cap); not sent when stock + pieces < display % × ACS_D", "Allocation"),
    ("TBL_SIZE_CHECK", "Size check (TBL)", "Run setting (tbl_size_check, since 2026-11-10): the ONE size check new options (TBL) get — CONT (default) = Size CONT % only (R07_SIZE_CONT_LIVE; the size count checks are off); COUNT = the size count checks only (listing TBL_SIZE_LT_60 on Stock % / Min sizes, Stage A R07_VAR_RATIO_TBL and live R07_SIZE_RATIO_LIVE on Size Cov % / Min sizes; the cap is off). The other check's numbers stay saved but are not used. Runs made before the switch used the count checks (and the cap if their request had one).",
     "ARS_LISTING_SESSIONS.REQUEST_JSON, AppSettings listing.tbl_size_check", "CONT → size_threshold 0, min_size_count 0, no TBL_SIZE_LT_60; COUNT → size_cont_threshold 0", "Allocation"),
    ("SHIP_QTY", "Ship Quantity", "Pieces the run decided to send to the store (per size / rolled up).",
     "ARS_ALLOC_WORKING, alloc detail history", "The final quantity to send, after the allocation waterfall applies budgets, the sec-cap fences, and pak rounding.", "Allocation"),
    ("HOLD_QTY", "Hold Quantity", "Pieces reserved at the RDC instead of shipped (NL/TBL ramp-up, hold window). Subtracted from free stock but no delivery order yet. Released (zeroed) when the option ends the run NOT covered (OPT_STATUS=MIX) — see HOLD_RELEASED_QTY.",
     "ARS_ALLOC_WORKING, hold reports", "Pieces kept back at the RDC (for NL/TBL ramp-up or the hold window) instead of shipped. They reduce free stock but no delivery order is raised yet — not a formula, an outcome of the hold rules. If the option's post-alloc OPT_STATUS is MIX (display still under threshold), the hold is released back to the pool and this becomes 0.", "Allocation"),
    ("HOLD_RELEASED_QTY", "Hold Released Quantity", "Audit of the warehouse hold that was RELEASED because the option ended the run not covered (OPT_STATUS=MIX after allocation). Holding RDC stock for a display that is not viable would strand it, so the reservation is cancelled and the pieces stay in the free pool for the next run. Covered (NL) options keep their holds.",
     "ARS_LISTING_WORKING", "When OPT_STATUS = MIX and the option had HOLD_QTY > 0: HOLD_RELEASED_QTY = that hold, then HOLD_QTY is set to 0 on the option row, its size rows (ARS_ALLOC_WORKING) and this session's ARS_ALLOC_PARKED copy, with ';HOLD_RELEASED_NOT_COVERED(n)' stamped in ALLOC_REMARKS. Blank/0 = nothing was released.", "Listing"),
    ("ALLOC_STATUS", "Allocation Status", "Outcome per row: ALLOCATED, PARTIAL, NOT_ALLOCATED, INELIGIBLE — with honest skip reasons (MBQ_CAP_*, POOL_EMPTY, R07_SIZE_RATIO_LIVE, R07_SIZE_CONT_LIVE, SZ_NOT_IN_PLAN = size with 0 % in the store's size plan …).",
     "ARS_ALLOC_WORKING", "Set from the row's result: ALLOCATED (fully shipped), PARTIAL (some shipped), NOT_ALLOCATED (nothing shipped, with a skip reason), or INELIGIBLE (failed the gates before the walk).", "Allocation"),
    ("PRI_CT", "Priority Count coverage %", "How complete the store's priority assortment is. PRI ≥ 100% toggles gate RL/TBC listing on full coverage.",
     "ARS_LISTING", "PRI_CT% = priority items the store already covers ÷ priority items required, as a %.  100% (full coverage) opens the RL/TBC listing gate.", "Listing"),
    ("FAB / MICRO_MVGR / M_VND_CD", "Fabric / Micro merchandise group / Vendor code", "Secondary-grid (sec-cap) dimensions — fences so one fabric/group/vendor cannot eat the whole MAJ_CAT budget. Must flow listing → alloc or the fence silently disappears.",
     "ARS_GRID_FAB, ARS_GRID_MICRO_MVGR, ARS_GRID_M_VND_CD", "Each acts as a spending fence:  cap = MAX(0, that grid's original MBQ × cap% − current stock).  A cap value of 0 means 'no fence for this key'.", "Grid"),
    # ── Grid pre-calc + budget columns (audit fill 2026-07-18) ──
    ("ALC_D", "Allocation / sale-cover Days", "Number of days the grid budget should cover. SAL_PD is averaged over this window and MBQ multiplies by it.",
     "ARS_CALC_ST_MAJ_CAT, ARS_CALC_ST_ART", "ALC_D = ISNULL(INT_DAYS,0)+ISNULL(PRD_DAYS,0)+ISNULL(SL_CVR,0); SL_CVR priority ST_MAJ_CAT > CO_MAJ_CAT > ST_MASTER", "Grid"),
    ("SAL_PD", "Sale Per Day", "Blended per-day sale rate over the ALC_D window: current-month actuals, extended by the next-month daily rate for the remaining days. A 0 sale is a planned zero; a blank (NULL) month has no plan, so the other month's daily rate covers its days (2026-10-27). Rounded to 2 decimals (2026-07-18).",
     "ARS_CALC_ST_MAJ_CAT, ARS_CALC_ST_ART, MASTER_GEN_ART_SALE", "if CM_REM_D=0→0; elif CM_REM_D≥ALC_D→CM_SAL_Q/CM_REM_D (CM NULL→NM_SAL_Q/NM_REM_D, else 0); elif ALC_D=0→0; elif NM_REM_D=0 or NM_SAL_Q NULL→CM_SAL_Q/CM_REM_D (CM NULL→0); elif CM_SAL_Q NULL→NM_SAL_Q/NM_REM_D; else (CM_SAL_Q + (NM_SAL_Q/NM_REM_D)×(ALC_D−CM_REM_D))/ALC_D — ROUND(…, 2)", "Grid"),
    ("DISP_Q", "Display Quantity", "Fixture display capacity at the grid grain. 0/NULL ⇒ no minimum buy (MBQ = 0). Feeds both MBQ and OPT_CNT.",
     "ARS_CALC_ST_MAJ_CAT, ARS_GRID_*", "Fixture display capacity at the grid grain, read from ARS_CALC_ST_MAJ_CAT. If 0 or blank the budget is forced to 0 (MBQ = 0). Feeds both MBQ and OPT_CNT.", "Grid"),
    ("MBQ", "Minimum Buy Quantity (grid)", "Per-grid target stock for the store: demand over the cover window plus display capacity, scaled by contribution.",
     "ARS_GRID_MJ_*, ARS_GRID_<grid>", "MBQ = (SAL_PD×BGT_SL_GR_DGR)×ALC_D + DISP_Q×DISP_GR_DGR; then ROUND(MBQ×CONT, 0); 0 if DISP_Q=0 or CONT=0", "Grid"),
    ("OPT_CNT", "Option Count", "How many options the fixture can hold at the grid grain (display ÷ accessories density). With the one growth number (business rule LST_ONE_GROWTH) on, GR grows the pieces per option instead of the count, so OPT_CNT has no GR.",
     "ARS_GRID_*", "OPT_CNT = ROUND(DISP_Q×DISP_GR_DGR×CONT / ACS_D, 0); rule LST_ONE_GROWTH on: OPT_CNT = ROUND(DISP_Q×CONT / ACS_D, 0)", "Grid"),
    ("BGT_SL_GR_DGR / DISP_GR_DGR", "Budget-sale / Display growth degree", "Grid-level growth multipliers baked into MBQ. Growth lives at MAJ_CAT + grid only — never per OPT_TYPE.",
     "ARS_CALC_ST_MAJ_CAT, ARS_GRID_*", "Growth multipliers (×) applied inside MBQ: BGT_SL_GR_DGR lifts the sales part, DISP_GR_DGR lifts the display part. 1.00 = no growth. Set per MAJ_CAT + grid only — never per OPT_TYPE. With business rule LST_ONE_GROWTH on, DISP_GR_DGR also grows the pieces per option (listing ACS_D × DISP_GR_DGR) and OPT_CNT drops it, so the option count stays DISP_Q ÷ ACS_D.", "Grid"),
    ("LW_ACT_SL_GR_DGR", "Last-week actual sale growth degree", "Growth multiplier on the last-7-days sale, per store × MAJ_CAT. Applied on EVERY grid — MAJ-grain and article-grain (MJ_GEN_ART / MJ_SZ / MJ_VAR_ART) — so STR and listing's daily sale rate use the grown L-7. Defaults to 1.",
     "ARS_CALC_ST_MAJ_CAT, ARS_GRID_*", "[L-7 DAYS SALE-Q] = ROUND([L-7 DAYS SALE-Q] × LW_ACT_SL_GR_DGR, 2), in place on the grid after its lookups; NULL/0 → 1 (unchanged). E.g. L-7 184 × 0.1 = 18.4 → listing rate 2.63/day.", "Grid"),
    ("I_ROD", "Items per Rod", "Pack/rod multiple; per-size ship is capped at SZ_MBQ × I_ROD and the engine gives the option one allocation round per I_ROD. Defaults to 1. Assorted colours (CLR 'A'/'A_MIX') are floored to 2 — a maintained higher value is kept.",
     "ARS_CALC_ST_MAJ_CAT, ARS_CALC_ST_ART", "Pack/rod multiple (defaults to 1). Caps how much one size can ship: per-size ship ≤ SZ_MBQ × I_ROD, and the option participates in allocation rounds 1..I_ROD. For CLR 'A'/'A_MIX' the listing run applies a FLOOR of 2 (MAX semantics, 2026-07-31): NULL/0/1 is lifted to 2, a maintained 3/4 stays as maintained.", "Grid"),
    # ── Listing columns ──
    ("STK_TTL", "Total Store Stock", "Store on-hand at the grain (clamped ≥ 0 at article grain before rollup). Basis for OPT_TYPE classification and REQ.",
     "ARS_LISTING, ARS_GRID_*", "Add up the store's on-hand at the grain (each article floored at 0 before rollup). This is the main input to OPT_TYPE and to the requirement (REQ).", "Listing"),
    ("MSA_FNL_Q", "MSA Free Quantity (listing copy)", "The MSA free-to-allocate quantity joined onto listing; > 0 is required for RL / TBC / TBL.",
     "ARS_LISTING ← ARS_MSA_GEN_ART.FNL_Q", "The MSA free stock (FNL_Q) copied onto the listing row. Must be > 0 for an option to become RL, TBC or TBL (this is the 'fresh supply' in OPT_TYPE).", "Listing"),
    ("ELIG_FLAG", "Eligibility Flag", "1 = option passes eligibility (E1–E7) and projects into ARS_LISTING_WORKING; 0 = excluded from the run.",
     "ARS_LISTING, ARS_LISTING_WORKING", "1 only if the option passes ALL gates: listed, has supply-or-hold, has demand, display > 0, and (for TBL) enough size coverage. Otherwise 0. Only the 1s are copied into ARS_LISTING_WORKING and allocated — so L and MIX get 0.", "Listing"),
    ("RL_HOLD_QTY", "Refill Hold Quantity", "Prior-run NL/TBL hold carried into this run (pool-scoped). Lets a held option list as RL/TBC.",
     "ARS_NL_TBL_HOLD_TRACKING → ARS_LISTING", "Warehouse stock held for this option by an earlier NL/TBL run (same pool), carried into this run. If > 0 the option can list as RL/TBC even with no fresh MSA (this is the 'hold' in OPT_TYPE).", "Listing"),
    ("VAR_COUNT / VAR_FNL_COUNT", "Variant count / with-stock count", "Distinct sizes of the option, and how many have free stock. Drive the R07 size-coverage gate for TBL.",
     "ARS_LISTING", "R07: skip TBL when VAR_FNL_COUNT/VAR_COUNT < Size Cov% AND VAR_FNL_COUNT < Min size #", "Listing"),
    ("AGE", "Article age (days)", "Effective age of the option; when < the AGE threshold, PER_OPT_SALE may drive the demand rate. 0 when STK_TTL ≤ 0 and L-7 ≤ 0.",
     "ARS_LISTING", "Effective days since the option went live. If AGE < the age threshold, the demand rate can come from PER_OPT_SALE instead of the usual velocity. Set to 0 when STK_TTL ≤ 0 and last-7-day sale ≤ 0.", "Listing"),
    ("MAX_DAILY_SALE", "Max daily sale (velocity)", "Velocity term for OPT_MBQ demand (NOT ACS_D). Part of the rate_expr ladder (PER_OPT / L-7 / AUTO).",
     "ARS_LISTING", "Sales velocity (pieces/day) that feeds the OPT_MBQ demand — this is the true sales-rate term, NOT ACS_D. Picked from the rate ladder: PER_OPT_SALE → last-7-day → AUTO.", "Listing"),
    ("OPT_MBQ_WH / OPT_REQ_WH", "Option MBQ / REQ with warehouse hold", "TBL variant that adds hold_days lookback so the first dispatch parks a warehouse buffer. For RL/TBC the WH value equals the base.",
     "ARS_LISTING", "OPT_MBQ_WH = ROUND(ACS_D + rate×(ALC_D + hold_days_if_TBL), 0); OPT_REQ_WH = MAX(0, OPT_MBQ_WH − STK_TTL)", "Listing"),
    ("OPT_REQ_ROD", "Option REQ across I_ROD rounds", "FS-10 requirement over the FULL I_ROD entitlement, not one round. Drives the demand gate (ELIG_REASON NO_DEMAND / Stage A R05_REQ_POS) when Use I_ROD eligibility is on. OPT_REQ / OPT_REQ_WH stay single-round.",
     "ARS_LISTING", "OPT_REQ_ROD = MAX(0, ROUND(CASE WHEN OPT_TYPE='TBL' THEN OPT_MBQ_WH + (I_ROD−1)×OPT_MBQ ELSE I_ROD×OPT_MBQ END − STK_TTL, 0)); I_ROD of 0/NULL counts as 1 round; TBL counts the hold buffer once", "Listing"),
    ("ART_EXCESS", "Article Excess", "Stock above the excess ceiling — surfaced for pull / cross-RDC. 0 for MIX options.",
     "ARS_LISTING", "ART_EXCESS = MAX(0, STK_TTL − excess_multiplier × OPT_MBQ)", "Listing"),
    ("ST_RANK / W_SCORE", "Store Rank / Weighted Score", "Per-MAJ_CAT store priority. W_SCORE blends the REQ and FILL ranks; ST_RANK orders stores by it (manual pins override). Also the cross-MAJ_CAT allocation tiebreaker.",
     "ARS_STORE_RANKING, ARS_LISTING", "W_SCORE = ROUND(REQ_RANK×req_wt + FILL_RANK×fill_wt, 2); ST_RANK = ROW_NUMBER by W_SCORE DESC, WERKS ASC", "Listing"),
    # ── Allocation columns ──
    ("ALLOC_TYPE", "Allocation Pool Type", "FRESH or GRT — which warehouse SLOC pool the run allocated from. Stamped on every alloc output row; pend/hold deductions are typed to the pool. On ARS_PEND_ALC, FA / CONS marks an FA & CONS line (its own pool) — clothing MSA, grid and dashboards never count it (2026-11-30); FA / CONS are also Generate BDC, DO upload and Manual Entry types (FA & CONS Store Master + MBQ checks).",
     "ARS_ALLOC_WORKING, ARS_PEND_ALC, ARS_SLOC_SETTINGS", "Chosen at run start: FRESH or GRT — which warehouse SLOC pool to ship from. Stamped on every output row; pending and hold deductions are kept separate per pool. Not a calculation.", "Allocation"),
    # ── Manual Entry upload batches + DO preview (2026-12-14, DEV hand-off A-extra) ──
    ("MANUAL_UPLOAD_BATCH", "Manual upload batch", "One part (up to 10,000 lines) of a Manual Entry upload. Every batch of an upload has the same SESSION_ID; the server records each saved batch by number, so a batch sent again is never saved twice and the page shows each batch Saved / Refused / Not sent.",
     "ARS_PEND_ALC (SESSION_ID), ARS_PEND_ALC_OPERATIONS (OP_TYPE MANUAL, OP_KEY = SESSION_ID, PAYLOAD.batches, PAYLOAD.adjust_pending)", "The session's one MANUAL operations row is written in the same commit as the batch's rows, before the MSA / Grid adjustment; PAYLOAD.batches lists the batch numbers saved; PAYLOAD.adjust_pending lists batches whose adjustment skipped a table (batch, skipped tables, error, time IST) until Re-apply re-seeds MSA and every grid's PEND_ALC from the open lines.", "Pending Allocation"),
    ("MANUAL_UPLOAD_LEASE", "One manual upload at a time", "While one Manual Entry upload sends its batches, another upload waits: its batch is refused as Not sent and goes again with Send the remaining batches.",
     "ARS_PEND_ALC_MANUAL_LEASE (LEASE_ID, SESSION_ID, USERNAME, BATCHES, TAKEN_AT, RENEWED_AT)", "One row (LEASE_ID 1) = the upload holding the lease, taken by its first batch, renewed by each batch, deleted by its last batch or when the page ends the upload. Idle 180 seconds (no batch) = free for the next upload.", "Pending Allocation"),
    ("MANUAL_DUPLICATE_LINE", "Line already saved today (manual)", "A manual line equal to an open manual line saved today in another upload — usually the same file sent twice. Check shows them; the upload refuses them unless the user picks Upload again anyway.",
     "ARS_PEND_ALC (SOURCE, ST_CD, ARTICLE_NUMBER, ALLOC_QTY, ALLOC_TYPE, IS_CLOSED, APPROVED_AT, SESSION_ID)", "Same ST_CD, ARTICLE_NUMBER, ALLOC_QTY and type (blank = FRESH) as a row with SOURCE MANUAL, IS_CLOSED 0, APPROVED_AT today (IST) and another SESSION_ID.", "Pending Allocation"),
    ("DO_PREVIEW", "DO preview", "What a DO upload will do, shown before it is saved: DO qty with no pending line to deduct from (overflow), pending rows closed, open BDC lines confirmed / closed short / cancelled (no DO qty).",
     "ARS_PEND_ALC (DO_QTY, IS_CLOSED), ARS_BDC_HISTORY (STATUS, DO_RECEIVED)", "The server runs the real DO steps on one transaction and rolls it back, so the figures equal the upload's. The page asks before Submit when there is overflow or 1,000 or more cancelled BDC lines.", "Pending Allocation"),
    ("BDC_DO_RECEIVED", "DO received on a BDC line", "How much SAP delivered on one BDC line (BDC NO + SRC_RDC + store + article), and the status that follows: full = CONFIRMED, short = CLOSED_PARTIAL, none = CANCELLED.",
     "ARS_BDC_HISTORY (DO_RECEIVED, STATUS, LAST_DO_AT), ARS_PEND_ALC_OPERATIONS (OP_TYPE DO)", "Written by the DO upload for the file's own store only; at most BDC_QTY, the rest is the upload's overflow. BDC_QTY - DO_RECEIVED = short. Lines before 2026-12-15 were corrected from the logged uploads; their old values are in ARS_BDC_HISTORY_DO_FIX.", "Pending Allocation"),
    ("RPT_REVIEW_SNAP_TABLES", "MSA vs Alloc Review copy of a run", "With Business Rule RPT_REVIEW_SNAP active, the review build copies the run's listing, allocation and MSA rows once into its own tables, and every review screen reads that copy.",
     "ARS_RPT_MSA_ALLOC_SNAP (BATCH_ID, STATUS, LISTING_/ALLOC_/MSA_ TBL / SRC / ROWS, SECONDS, COPIED_AT), ARS_RPT_MSA_ALLOC_SNAP_LISTING__<batch>, _ALLOC__<batch>, _MSA__<batch>", "Copies sorted by MAJ_CAT (clustered, page-compressed); marker STATUS COPYING → READY; read only when READY and the sources still match; the newest N runs kept (N = the rule's value); no copy under 40 GB free.", "Reports"),
    # ── Generate BDC (2026-11-23) ──
    ("BDC_TYPE", "BDC Type (FRESH / GRT)", "Which pending a Generate BDC run sends, and the file layout it writes. One run = one type.",
     "ARS_PEND_ALC, ARS_BDC_HISTORY (ALLOC_TYPE)", "FRESH = ARS_PEND_ALC.ALLOC_TYPE 'FRESH' or blank (rows from before Fresh / GRT count as FRESH); GRT = ALLOC_TYPE 'GRT'. Stored on each BDC history row as ALLOC_TYPE (blank on rows before 2026-11-23 = FRESH).", "Pending Allocation"),
    ("BDC_NO", "BDC NO", "The number of one BDC: one per dispatch warehouse (SRC RDC) per Generate BDC run. Printed in the file's BDC NO column (called Allocation Number before 2026-11-23).",
     "ARS_BDC_HISTORY (ALLOCATION_NUMBER), ARS_PEND_ALC_OPERATIONS (OP_KEY of op BDC), ARS_BDC_HISTORY_BIN", "<FY>-<SRC RDC>-<NNN>, e.g. 2627-DH24-015: FY April–March; NNN = the highest serial of that FY + warehouse in ARS_ALLOCATION_MASTER, ARS_BDC_HISTORY and the operations log, + 1 (taken inside the one-at-a-time Generate BDC lock).", "Pending Allocation"),
    ("BDC_DATE_FILE", "BDC DATE", "The date printed in the BDC file (BDC DATE; FRESH also Picking Date) — the date picked on Generate BDC, any day including Sunday.",
     "ARS_BDC_HISTORY (FILE_DATE)", "The date the user picks (default tomorrow). ARS_BDC_HISTORY.BDC_DATE stays the time the BDC was made; FILE_DATE holds the printed date (blank on rows before 2026-11-23 → the re-download prints BDC_DATE).", "Pending Allocation"),
    ("BDC_HOLD_PERIOD", "Hold period (VALID_FROM / VALID_TO)", "When a BDC hold rule holds: blank = no limit, both blank = permanent. Outside the period the rule holds nothing (UPCOMING / EXPIRED).",
     "ARS_HOLD_ARTICLE_BDC, ARS_DIVISION_DELETE_BDC, ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC, ARS_BDC_HOLD_AUDIT", "ACTIVE when (VALID_FROM blank or <= today) and (VALID_TO blank or >= today), today = the server's IST date. Set on Pending Allocation › BDC Hold; added to the tables on its first write (rules before that are permanent).", "Pending Allocation"),
    ("BDC_HOLD_ALL_STORES", "ALL (store in a hold rule)", "STORE = ALL in ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC / ARS_DIVISION_DELETE_BDC holds the MAJ_CAT / division for every store, new stores too.",
     "ARS_DIVISION_DELETE_ON_MAJ_CAT_BDC, ARS_DIVISION_DELETE_BDC", "Match: rule.STORE IN (pending ST_CD, ALL). Used by Generate BDC, the gap reports, BDC Hold and SAP › BDC Creation.", "Pending Allocation"),
    ("BDC_CLOSE", "Close open BDC", "An OPEN BDC line SAP will not make a DO for, closed by hand on the Open BDC Report so the next Generate BDC sends its pending again with the other lines.",
     "ARS_BDC_HISTORY (STATUS, CLOSED_AT, CLOSED_BY, CLOSE_NOTE, CLOSE_OP_ID), ARS_PEND_ALC_OPERATIONS (OP_TYPE BDC_CLOSE)", "Picked OPEN lines (BDC NOs, ticked lines, filters, data scope) → STATUS CANCELLED, or CLOSED_PARTIAL when DO_RECEIVED > 0; ARS_PEND_ALC untouched (PEND_QTY stays, free for the next BDC). Checked first, remarks required, under the Generate BDC lock, one transaction; revert reopens the lines unless a newer BDC holds them.", "Pending Allocation"),
    ("BDC_SEPARATE", "Separate BDC (liquid / damage-prone MAJ_CAT)", "A MAJ_CAT on BDC Hold › Separate BDC is sent in a BDC of its own: per dispatch warehouse a second BDC NO and file, FRESH and GRT alike.",
     "ARS_SEPARATE_BDC_MAJ_CAT (STORE, MAJ_CAT, VALID_FROM, VALID_TO, ADDED_BY, ADDED_AT, NOTE), ARS_PEND_ALC_OPERATIONS (payload bdc_part)", "A pending line is separate when an ACTIVE rule has rule.STORE IN (ST_CD, ALL) and rule.MAJ_CAT = MAJ_CAT. Its BDC NO = the main BDC's number + 1; file ARS_BDC_<TYPE>_<SRC RDC>_SEPARATE_<date>_<BDC NO>.csv. First list (26-Nov-2026, every store): CLN_TOILET CLEANER, CLN_GLASS CLEANER, CLN_FLOOR CLEANER, LS_BODY LOTION, LS_BODY_MOISTURIZER, LS_FACE WASH, CLN_DISH_WASH, HAND WASH.", "Pending Allocation"),
    ("BDC_BIN", "BIN (GRT BDC)", "The warehouse bin a GRT BDC line is picked from — the GRT file's BIN column (PTL format).",
     "ARS_BDC_HISTORY_BIN, ARS_BBA_ALIGNED", "For pending from a BIN2BIN session ('BBA-<id>'): that session's bins for the store × article (ARS_BBA_ALIGNED, bin code without the '<RDC>-' prefix), in bin order, capped at the open pending; qty no bin covers → a line with BIN blank (also every GRT line not from BIN2BIN). One ARS_BDC_HISTORY_BIN row per file line, deleted with its history on revert.", "Pending Allocation"),
    # ── Central RDC Pool ────────────────────────────────────────────────────
    # The split pass runs only under RDC Scope = All RDCs; Own / Cross runs
    # leave ARS_ALLOC_WORKING.SRC_RDC / SRC_SPLIT_CNT NULL and write no split
    # rows (the ledgers still get SRC_RDC = the store's own warehouse).
    ("SRC_RDC", "Source RDC (dispatch warehouse)", "The warehouse that PHYSICALLY ships (or, on the hold ledger, reserves) the pieces — which need not be the store's own. It is the MSA pool PEND_QTY / HOLD_QTY are deducted from, the BDC file's VENDOR (one allocation number per SRC_RDC), the key DO uploads match on, and the adhoc-close key. 'MULTI' on ARS_ALLOC_WORKING / ARS_ALLOC_HISTORY means the line was split — read ARS_ALLOC_RDC_SPLIT for the per-warehouse breakdown; the ledgers never carry 'MULTI' (a split line becomes one pending row per warehouse).",
     "ARS_ALLOC_RDC_SPLIT, ARS_ALLOC_WORKING, ARS_ALLOC_HISTORY, ARS_PEND_ALC, ARS_BDC_HISTORY, ARS_NL_TBL_HOLD_TRACKING",
     "Split pass (Part 8.37, All RDCs): try the store's own warehouse first, then the fallback order, against one shared running balance; a hold always comes from one warehouse. At Approve the ledgers resolve it per line: split HISTORY rows → split PARKED rows → ARS_ALLOC_HISTORY.SRC_RDC (unless 'MULTI') → the RDC the run allocated from (Own / Cross runs consume the store's own warehouse) → store master. Manual upload: the uploaded warehouse. 1SZ: the 1SZ line's SRC_RDC.", "Allocation"),
    ("SRC_SPLIT_CNT", "Source Split Count", "How many warehouses supply one allocation line. 1 = single source; 2+ = the line was split and the store receives that many dispatch documents.",
     "ARS_ALLOC_WORKING", "Count of ARS_ALLOC_RDC_SPLIT rows for the line. NULL on Own/Cross runs.", "Allocation"),
    ("PREF_TIER", "Sourcing Preference Tier", "Which rule decided the warehouse order for a line: 1 = the store's own RDC first, 2 = the global fallback order (store tag blank/'ALL'/unknown), 3 = largest-available-first (no order configured). Audit only — it never changes a quantity.",
     "ARS_ALLOC_RDC_SPLIT", "Set per line by the split pass preference chain; the first tier that yields an order wins.", "Allocation"),
    ("IS_CROSS", "Cross-Ship Flag", "1 when a line is sourced from a warehouse OTHER than the store's own tag. Drives the freight-exposure report.",
     "ARS_ALLOC_RDC_SPLIT", "SRC_RDC <> STORE_RDC.", "Allocation"),
    ("OPT_PRIORITY_RANK", "Option Priority Rank", "Waterfall order within a store × MAJ_CAT (RL→TBC→TBL, then rank). Lower ships first.",
     "ARS_LISTING_WORKING, ARS_ALLOC_WORKING", "The order options ship inside a store × MAJ_CAT: first by type (RL, then TBC, then TBL), then by rank. The lower the number, the earlier it ships.", "Allocation"),
    ("MJ_REQ_REM", "MAJ_CAT Requirement Remaining", "Live remaining MJ_REQ during the per-OPT walk; each shipping OPT consumes it. Gates TBL admission and bounded overshoot.",
     "rule engine (per_opt), ARS_ALLOC_WORKING", "starts at MJ_REQ; skip an OPT when req_rem < 0.5 × OPT_MBQ", "Allocation"),
    ("ALLOC_REMARKS", "Allocation Remarks", "Per-row audit trace: band steps B[ot.rN.rkK], cap stamps (MBQ_CAP_OVERSHOOT / MBQ_CAP_SCALE / skip), and sec-cap veto/override reasons.",
     "ARS_ALLOC_WORKING, ARS_ALLOC_HISTORY", "A human-readable audit trail (not a formula): the band steps taken, any cap stamps (MBQ_CAP_OVERSHOOT / MBQ_CAP_SCALE / skip), and the sec-cap veto or override reasons for this row.", "Allocation"),
    ("ALLOC_RESULT", "Result (plain)", "What happened to the line, in plain words: Sent in full, Sent in part, Not sent, Not needed, Not in this run.",
     "ARS_LISTING_WORKING, ARS_ALLOC_WORKING (+ _PARKED / _HISTORY)", "Article: Sent in full when it got what the store needs now (OPT_REQ) and no size it needed went empty; Not in this run when it failed the listing gates. Size line: against the size's plan over all displays. Written after the run (Part 8.38, alloc_notes.py); switch ALC_PLAIN_NOTES.", "Allocation"),
    ("ALLOC_WHY", "Reason (plain)", "One label from a fixed list, e.g. Warehouse ran out, Category almost full, Too few sizes available, Plan limit reached for a type.",
     "ARS_LISTING_WORKING, ARS_ALLOC_WORKING", "The most important reason of the line: plan details missing > plan limit > type limit > budget > no room for a new article > close to target > sizes > category full / need met / no room in plan > half a pack > warehouse ran out > already has enough. Read from SKIP_REASON and the remark; never typed.", "Allocation"),
    ("ALLOC_NOTE", "Note (plain)", "One or two sentences with the numbers, e.g. 'Sent 2 of the 4 pcs the store needs: the warehouse had only 2 of this article left.'",
     "ARS_LISTING_WORKING, ARS_ALLOC_WORKING", "Built from the reason and the numbers in the row and its remark (alloc_notes.py). ALLOC_REMARKS is unchanged.", "Allocation"),
    ("ALLOC_STEPS", "Steps (plain)", "ALLOC_REMARKS read out step by step, one numbered line per round or stop.",
     "ARS_LISTING_WORKING (listed articles), ARS_ALLOC_WORKING", "Each B[..] round, stop, check and end tag of the remark in words; on the article line also one line per group of sizes and a total. Empty for articles left out at listing.", "Allocation"),
    ("FROM_HOLD", "From Hold", "Units drawn from the RDC hold buffer (consumed before pool stock) for RL/TBC rows.",
     "ARS_ALLOC_WORKING", "Pieces taken from the RDC hold buffer first, before touching pool stock, for RL/TBC rows. It is the amount consumed from RL_HOLD_QTY on this row.", "Allocation"),
    # ── GRT ALC · Bin-to-Bin (bin_alloc.md) ─────────────────────────────────
    ("BIN", "Bin Code", "A warehouse bin holding GRT stock; one Bin Master row per article × bin. Stored WITH its warehouse, e.g. DH24-A2-0101-B1, so equal codes in two warehouses never merge.",
     "ARS_B2B_BIN_MASTER, ARS_B2B_BIN_PLAN", "Read from the workbook. A code without a warehouse-shaped prefix (two letters + two digits, then '-') gets the workbook's declared warehouse in front: A2-0101-B1 → DH24-A2-0101-B1.", "GRT ALC"),
    ("BIN_RDC", "Bin Warehouse", "The warehouse a bin physically sits in. The warehouse rule (ALLOC_CROSS_RDC) compares it with the store's RDC.",
     "ARS_B2B_BIN_MASTER, ARS_B2B_BIN_PLAN", "The prefix of BIN. For an unprefixed workbook it is the warehouse declared at upload (pre-filled from the file name, e.g. DH24.xlsx → DH24).", "GRT ALC"),
    ("STORE_RDC", "Store Warehouse", "The receiving store's home warehouse on a pick-list line. STORE_RDC ≠ BIN_RDC means the line ships across warehouses.",
     "ARS_B2B_BIN_PLAN", "Copied from ARS_B2B_STORE_MASTER.RDC for the line's store. Not a calculation.", "GRT ALC"),
    ("OLD_NEW", "Old / New Store Flag", "Store age flag from the workbook's OLD\\NEW column: OLD, NEW or UPC (upcoming).",
     "ARS_B2B_STORE_MASTER", "Read from the workbook. If this column holds warehouse codes and RDC holds OLD/NEW/UPC, the two were swapped in the file; the upload blocks until the user chooses to swap them back.", "GRT ALC"),
    ("ACC_D", "Category Display Quantity (B2B)", "The store's base quantity for a whole category, the same on every size line. The Bin-to-Bin demand build splits it by size share. Workbooks may label it ACS_D.",
     "ARS_B2B_REQ, ARS_B2B_ART_MBQ", "Read from the REQ sheet. Blank → that store and category get a target of zero (the upload warns). Article level: ACC_D_EFF = ACC_D × CONT_EFF.", "GRT ALC"),
    ("NORM_DAYS", "Norm Days", "How many days of sales ACC_D stands for: fewer for fast-moving sizes, more for the rest.",
     "ARS_B2B_ART_MBQ", "SHORT_DAYS (60) when the size is in SHORT_SZ_LIST or the category is a MIX category; otherwise LONG_DAYS (90).", "GRT ALC"),
    ("SALE_COVER_DAYS", "Sale Cover Days", "Extra days of sales a store should hold on top of the base quantity.",
     "ARS_B2B_REQ, ARS_B2B_ART_MBQ", "Taken from the REQ line; where it has none, DEFAULT_SALE_COVER_DAYS. Used as MBQ = ACC_D_EFF + (ACC_D_EFF ÷ NORM_DAYS) × SALE_COVER_DAYS.", "GRT ALC"),
    ("SHORTFALL", "Shortfall", "How many units a store is below its target for one article: the most allocation may send it.",
     "ARS_B2B_ART_MBQ, ARS_B2B_ALLOC", "SHORTFALL = MAX(MBQ_ROUNDED − STK_TTL, 0) — off the rounded target, because stock moves in whole units. Example: MBQ 18.67 → 19, stock 1 → 18. Blank when the stock is unknown (no grid row and TREAT_MISSING_STK_AS_ZERO off).", "GRT ALC"),
    ("MBQ_ROUNDED", "Rounded Target (B2B)", "What a store should hold of one article, in whole units. SHORTFALL and EXCESS are measured from it.",
     "ARS_B2B_ART_MBQ, ARS_B2B_ALLOC", "ROUND(MBQ, 0), where MBQ = ACC_D_EFF + ACC_D_EFF ÷ NORM_DAYS × SALE_COVER_DAYS, lifted to MBQ_MIN_WHEN_CONT when the size share is above 0. Example: 16 + 16 ÷ 60 × 10 = 18.67 → 19.", "GRT ALC"),
    ("CONT_RULE", "Size Share Rule", "Which rule set the size share (CONT_EFF) on a demand row, so a zero or odd target can be traced.",
     "ARS_B2B_ART_MBQ", "HYBRID mode: MASTER_NORM (the store's or company's Master_CONT_SZ curve, rescaled to 100%), REQ_FB_NORM (the master had none, so the store's own REQ mix, rescaled), NO_REQ_SZ (the store asks for none of this size → 0). REQ mode: REQ_SHARE. MASTER mode: CONT, FULL_SZ, FALLBACK. OFF when CONT_APPLY is off.", "GRT ALC"),
    ("STILL_SENDABLE", "Still Sendable", "What could actually still ship to a store for an article after the run. The only column that answers 'can more ship?'.",
     "ARS_B2B_ALLOC", "MIN(RESIDUAL_SHORT, REQ_CAP_LEFT). A row can be 8 short of its own target and still be 0 here, because other articles already filled the store's category + size requirement.", "GRT ALC"),
    ("LEFT_REASON", "Leftover Reason", "Why stock stayed in a bin, so a planner knows whether to act.",
     "ARS_B2B_BIN_PLAN", "NO_STORE_MASTER (stores asked but none is in Store Master — reload it), NO_SEASON_REQ (every store asked for zero), NOT_IN_REQ (category not in REQ, e.g. carry bags), NO_SHORTFALL (no store below target), REQ_CAP_FULL (requirement filled by other articles), PARTIAL (demand ran out first), NO_STORE_NEED (catch-all).", "GRT ALC"),
    ("UPLOAD_ID", "Upload Id", "The upload that loaded a row. Links Bin Master, Store Master and REQ rows back to the file, mode, checks and user in ARS_B2B_UPLOAD.",
     "ARS_B2B_UPLOAD, ARS_B2B_BIN_MASTER, ARS_B2B_STORE_MASTER, ARS_B2B_REQ, ARS_B2B_MBQ_BUILD", "Identity number given when a file is checked; stamped on every row the load writes.", "GRT ALC"),
    ("BUILD_ID", "MBQ Build Id", "The demand build a target row, or an allocation session, came from.",
     "ARS_B2B_MBQ_BUILD, ARS_B2B_ART_MBQ, ARS_B2B_SESSION", "Identity number of the build run; a session records the build it allocated against.", "GRT ALC"),
    ("SEED_SOURCE", "Setting Source", "Where a Bin-to-Bin setting's value came from: LEGACY (copied from the Streamlit tool), DEFAULT (code default — the tool never saved it), or USER (saved on the Settings page). The Settings page shows UPGRADE (never stored) for an untouched DEFAULT that the code reads as a newer default, e.g. 25-Nov-2026 Own RDC first + Open bin first.",
     "ARS_B2B_SETTING", "Set once when settings are seeded; becomes USER when the value is saved or reset on the page.", "GRT ALC"),
    ("ALLOC_SEQ", "Allocation Order (B2B)", "Who was served first across a whole Bin-to-Bin session: 1 is the line the priority rule reached first. Copied onto every pick of the line.",
     "ARS_B2B_ALLOC, ARS_B2B_BIN_PLAN", "Numbered once over every line of the session, after all categories finish: the priority signal descending, then SHORTFALL, CONT, STORE_CODE, ART.", "GRT ALC"),
    ("REQ_CAP", "REQ Cap", "The most a store may receive for one category + size in a session — its REQ, shared by every article of that category + size.",
     "ARS_B2B_ALLOC", "FLOOR(SUM(REQ)) per store × MAJ_CAT × SIZE. REQ_CAP_LEFT is what remains after the line (under sharing, at the end of the run). Example: REQ 50, three articles get 12, 20 and 18 → full.", "GRT ALC"),
    ("PICK_SEQ", "Pick Sequence", "The order a bin is picked in across stores, so BIN_QTY_LEFT can be read as the bin counting down.",
     "ARS_B2B_BIN_PLAN", "1, 2, 3 … per bin + article in session order. Sort by BIN, ART, PICK_SEQ and BIN_QTY_LEFT falls to the bin's final balance.", "GRT ALC"),
    ("CROSS_RDC_UNITS", "Cross-Warehouse Units", "Units a session sends from one RDC's bins to another RDC's stores.",
     "ARS_B2B_SESSION", "Σ units drawn from a warehouse other than the store's own (BIN_RDC ≠ STORE_RDC). Always 0 under Own RDC only; under Own RDC first it is what the home warehouse could not cover.", "GRT ALC"),
    # ── 1SZ ALC · Size allocation (sz1_alloc.md) ───────────────────────────
    ("OPT_KEY", "Option Key (1SZ)", "One option inside one warehouse: MAJ_CAT + GEN_ART_NUMBER + CLR. The unit the broken-size rules look at.",
     "ARS_SZ1_MSA_SZ_BASE", "MAJ_CAT + '|' + GEN_ART_NUMBER + '|' + CLR. Example: M_BRIEF|1114094526|A_MIX.", "1SZ ALC"),
    ("BAL_FNL_Q", "Live Free Stock (1SZ)", "Warehouse free stock a 1SZ run may still use for an article: live MSA free stock less what every PARKED 1SZ session holds. Every run allocates from it (live netting — there is no Full / Remaining choice).",
     "ARS_SZ1_MSA_SZ_BASE", "MAX(Σ ARS_MSA_TOTAL.FNL_Q now for (RDC, ARTICLE_NUMBER) − Σ ALLOC_QTY of all PARKED sessions (legacy DONE counts as parked) for (SRC_RDC = RDC, ARTICLE_NUMBER), 0). FNL_Q is already net of every approved pending (listing and 1SZ approvals alike), so approved sessions are not subtracted again. Rewritten by push_balances after every build, run, approve, revert, discard, re-fit, store removal and delete; preview / simulate compute it in the SELECT. Example: FNL_Q 36, parked 12 → 24.", "1SZ ALC"),
    ("VAR_COUNT", "Live Variant Count", "How many articles (sizes) of an option still carry free stock in the warehouse. R1 picks options down to 1 or 2.",
     "ARS_SZ1_MSA_SZ_BASE", "COUNT(DISTINCT ARTICLE_NUMBER) over ARS_MSA_TOTAL rows with FNL_Q > 0, per RDC + option. A size whose stock is all pending does not count.", "1SZ ALC"),
    ("RULES", "Rules Fired (1SZ)", "Which broken-size rules admitted an article into the 1SZ base, e.g. R1,R3,R4.",
     "ARS_SZ1_MSA_SZ_BASE", "Values from ARS_SZ1_SETTING (defaults shown): R1 OPT_CONT_PCT ≤ 40 and SZ not A/NA · R2 single A/NA size and OPT_FNL ≤ X · R3 category FNL_Q ≤ 200 in the RDC · R4 option FNL_Q ≤ X (R2 and R4 share X = 20). Each rule can be switched off. Size-applicable categories only.", "1SZ ALC"),
    ("ART_CONT_PCT", "Article CONT % (1SZ)", "An article's company size share — Master_CONT_SZ holds stores and CO, not RDCs, so Step 1 uses the company figure.",
     "ARS_SZ1_MSA_SZ_BASE", "First match: CO CONT of MAJ_CAT + size > 0 → × 100 (CONT_SRC CO) · else AVG of the store rows' CONT (blank = 0) > 0 → × 100 (STORE_AVG) · else 0: rows exist but all 0 (ZERO_IN_MASTER) or no row (NOT_IN_MASTER). Examples: M_BRIEF size 100 = 11.27 (CO); YBW_SHACKET 14-15Y = 10.20 (STORE_AVG, CO lacks the size).", "1SZ ALC"),
    ("GAP_TYPE", "CONT Gap Type (1SZ)", "Why a size-applicable article is in the 1SZ CONT gap: no size of the option has any CONT % in Master_CONT_SZ (CO or store), or this size has none.",
     "ARS_SZ1_GAP", "OPT_NO_CONT when OPT_CONT_PCT = 0; SZ_NO_CONT when ART_CONT_PCT = 0 and OPT_CONT_PCT > 0. A / NA options exempt unless GAP_INCL_FULL_OPT. EXCLUDED = 1 when a rule would have admitted it and GAP_EXCLUDE kept it out.", "1SZ ALC"),
    ("OPT_CONT_PCT", "Option CONT % (1SZ)", "How much of the company size curve an option's live sizes still cover in the RDC. R1 admits options at or below its value.",
     "ARS_SZ1_MSA_SZ_BASE", "Σ ART_CONT_PCT of the option's sizes with FNL_Q > 0. Example: M_BRIEF 1114094526 at DH24 = 11.27 + 2.00 = 13.27.", "1SZ ALC"),
    ("CONT_PCT_SZ", "Size Share % (1SZ)", "A size's share of the store's MAJ_CAT need, in percent (Listing Level 2 ladder, scaled to 100 %). A store's real-size shares add to 100 % or 0. Template column CONT_%_SZ.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE", "First match wins (CONT_SRC in brackets): SZ A/NA → 100 (FULL_OPT) · category not size-applicable → 100 ÷ SZ_COUNT (EVEN_N) · store has a curve (real sizes with CONT > 0) and this size → store CONT ÷ store real-size total × 100 (STORE) · store has a curve but not this size, or it is 0 → 0 (STORE_SIZE_MISSING) · no store curve, CO has the size → CO CONT ÷ CO real-size total × 100 (CO) · no store curve, CO lacks the size → 0 (CO_SIZE_MISSING) · no store or CO curve → 0 (NO_CURVE). A / NA never count in a divisor. Example: HC02 JGW_SKEEVY 4-5Y = 0.3882 ÷ 1.0 × 100 = 38.82 (A = 1.0 left out).", "1SZ ALC"),
    ("CONT_PCT_SZ_REV", "Size Share % Used (1SZ)", "The size share the size measures use. Since 2026-10-12 it equals CONT_PCT_SZ; kept for the BGT template. A 0 share gives no size budget.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE, ARS_SZ1_ST_ART_REQ", "= CONT_PCT_SZ (no 9.99 default).", "1SZ ALC"),
    ("MJ_SZ_SRT", "Size Shortage (1SZ)", "How many pieces of one size a store is short in a category: the size budget no 1SZ run may exceed.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE, ARS_SZ1_ST_ART_REQ", "MAX(MJ_SZ_MBQ − MJ_SZ_STK, 0). MJ_SZ_MBQ = 0 when MJ_DISP × share = 0, else ROUND(MJ_DISP × share + MJ_SAL_PD × share × ALC_D) on unrounded values (share = CONT_PCT_SZ ÷ 100; MJ_SZ_DISP / MJ_SZ_SAL_PD are stored rounded for display only). Example HC02 JGW_SKEEVY 4-5Y: 25 × 0.3882 + 0.03 × 0.3882 × 11 = 9.83 → 10; 10 − 3 = 7.", "1SZ ALC"),
    ("REM_MJ_SZ_SRT", "Live Size Room (1SZ)", "How many pieces of one size a store can still take in a category now: its size budget less the stock it holds now (pending included) less every PARKED 1SZ session. The size budget every run uses.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE, ARS_SZ1_ST_ART_REQ", "Step 2 table (live): MAX(MJ_SZ_MBQ − the store's grid STK_TTL now (ARS_GRID_MJ_VAR_ART by store + MAJ_CAT + SZ; SZ A / NA: the category's ARS_GRID_MJ.STK_TTL) − Σ ALLOC_QTY of all PARKED sessions for the store + MAJ_CAT + size, 0). STK_TTL already includes PEND_ALC and Pend ALC adds every approval to it at once, so pending is never subtracted again. Rewritten by push_balances; preview / simulate compute it in the SELECT. On a session's lines (ARS_SZ1_ST_ART_REQ) it is the room left after that run's own packs: MAX(MJ_SZ_SRT − Σ ALLOC_QTY of the run, 0).", "1SZ ALC"),
    ("MJ_PEND", "Open Pending to Store · Category (1SZ)", "The store's open pending in a MAJ_CAT at Step 2 build time. Information only — never subtracted.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE", "Σ open ARS_PEND_ALC qty (IS_CLOSED = 0) to the store for the MAJ_CAT, all sizes, when Step 2 was built. The grid's STK_TTL (used for MJ_STK / MJ_SZ_STK and the live room) already includes PEND_ALC, so it is never subtracted a second time. 0 in the tool rule (sz1_parity.py).", "1SZ ALC"),
    ("MJ_SZ_PEND", "Open Pending to Store · Size (1SZ)", "The store's open pending in one MAJ_CAT + size at Step 2 build time. Information only — never subtracted.",
     "ARS_SZ1_ST_MJ_SZ_REQ_BASE", "Σ open ARS_PEND_ALC qty (IS_CLOSED = 0) to the store for the MAJ_CAT + size at build time; SZ A / NA rows carry the category's (MJ_PEND). Already inside STK_TTL, so the shortage stays MJ_SZ_MBQ − MJ_SZ_STK.", "1SZ ALC"),
    ("PEND_SESSION_ID", "Pend ALC Session Id (1SZ, BIN2BIN)", "The SESSION_ID an approved 1SZ or BIN2BIN session's rows carry in ARS_PEND_ALC (and the OP_KEY of its APPROVE_1SZ / APPROVE_BBA operation).",
     "ARS_SZ1_SESSION, ARS_BBA_SESSION, ARS_PEND_ALC, ARS_PEND_ALC_OPERATIONS", "'1SZ-' + the 1SZ SESSION_ID, e.g. 1SZ-1210261430 (SOURCE / ALLOC_MODE 1SZ); 'BBA-' + the BIN2BIN SESSION_ID, e.g. BBA-42 (SOURCE / ALLOC_MODE BIN2BIN). Set on approve; cleared on revert.", "1SZ ALC"),
    ("REFIT_OF", "Re-fit Of (1SZ)", "On a session made by Re-fit: the session it replaced.",
     "ARS_SZ1_SESSION", "Re-fit discards the blocked parked session (CLOSED_BY / AT) and re-runs the same stores and options on what is left now; the new session's REFIT_OF = the old SESSION_ID. Blank on ordinary runs.", "1SZ ALC"),
    ("ART_SRT_ROD", "Article Entitlement (1SZ)", "Everything a store may receive of one article across all its refill rounds, in whole packs. A line is a candidate only when this is above 0.",
     "ARS_SZ1_ST_ART_REQ", "packround(I_ROD × ART_MBQ − ART_STK); packround(q) = ROUND(q ÷ PAK_SZ) × PAK_SZ, halves up, 0 when q ≤ 0. Example: I_ROD 2, ART_MBQ 7, stock 0, pack 3 → 14 → 15.", "1SZ ALC"),
    ("ST_SEQ", "Store Priority (1SZ)", "The order stores are served in, ranked inside each MAJ_CAT + size. 1 = first.",
     "ARS_SZ1_ST_ART_REQ", "Balanced: w × rank(MJ_SRT) + (1 − w) × rank(MJ_SZ_SRT), lowest first (w = 0.5 by default) · Biggest total shortage: MJ_SRT desc, ties by MJ_SZ_SRT · My order: the given order, unlisted stores last.", "1SZ ALC"),
    ("OWN_NEED", "Home Stores' Claim (1SZ)", "Units of an article the owning warehouse's own listed stores need — all of them, not only this run's.",
     "ARS_SZ1_ST_ART_REQ", "Σ ART_SRT over the RDC's listed short stores, each store's article needs scaled down to fit its MJ_SZ_SRT; rounded to whole units.", "1SZ ALC"),
    ("SURPLUS_QTY", "Cross-RDC Surplus (1SZ)", "What stores of another RDC may take of an article: only the stock beyond the owning warehouse's own stores' claim.",
     "ARS_SZ1_ST_ART_REQ", "MAX(ART_FNL_Q − OWN_NEED, 0), whole units. Home rows ignore it. Under All RDC with 'Protect other RDC's stores' on (the default) another RDC's stock moves only up to this; with it off there is no reserve: OWN_NEED = 0 and SURPLUS_QTY = the stock.", "1SZ ALC"),
    ("SPLIT_LINES", "Split Lines (1SZ)", "Store × article lines of a session whose packs came from more than one RDC (All RDC pool).",
     "ARS_SZ1_SESSION (SUMMARY_JSON)", "Count of (ST_CD, ARTICLE_NUMBER) with ALLOC_QTY > 0 on 2+ SRC_RDC rows. Each pack comes from the store's own RDC while it holds a whole pack, else from the RDC holding the most.", "1SZ ALC"),
    ("UNMET_QTY", "Unmet Entitlement (1SZ)", "How much of a store's article entitlement the run could not fill.",
     "ARS_SZ1_ST_ART_REQ", "MAX(ART_SRT_ROD − Σ ALLOC_QTY of the store + article across source warehouses, 0). Both rows of a cross-RDC article carry the same store-level figure.", "1SZ ALC"),
    ("ALC_I_ROD", "Last Round Served (1SZ)", "The last refill round in which a store received a pack of the article. 0 = it got nothing.",
     "ARS_SZ1_ST_ART_REQ", "Every store gets round 1 before any store gets round 2; real sizes run all rounds before full options (SZ A / NA).", "1SZ ALC"),
    # ── BIN2BIN ALC · Whole-bin allocation (bin2bin_alc.md) ─────────────────
    ("CONT_PERCENT", "Eligibility % (BIN2BIN)", "How much of a whole bin a store needs. A bin goes, whole, only to a store at or above the pass's threshold; the highest wins.",
     "ARS_BBA_ALIGNED, ARS_BBA_ELIG_LOG (CONT_PCT)", "Σ over the bin's keys of MIN(units of the key in the bin, the store's remaining requirement) ÷ ALL units in the bin × 100. Example: bin of 40 (TEES 32, JEANS 8), store needs TEES 25, JEANS 10 → (25 + 8) ÷ 40 = 82.5 %.", "BIN2BIN ALC"),
    ("THRESHOLD_USED", "Threshold of the Pass (BIN2BIN)", "The eligibility threshold of the pass that placed the bin. Cascading runs step down (e.g. 80 → 75 → 70) and retry only the bins still left.",
     "ARS_BBA_ALIGNED", "One of the pass thresholds: START, START − STEP, … down to MIN (MIN exactly once).", "BIN2BIN ALC"),
    ("ALLOC_KEY", "Match Key (BIN2BIN)", "What a bin's units are matched on: the category, or category and size, depending on the phase that placed the bin.",
     "ARS_BBA_ALIGNED", "MAJ_CAT phase: UPPER(TRIM(MAJ_CAT)). SIZE phase: UPPER(TRIM(MAJ_CAT)) + '|' + UPPER(TRIM(SZ)), blank / NA size → A. The [A-Z]- prefix is not stripped.", "BIN2BIN ALC"),
    ("REV_REQ", "Requirement Before This Bin (BIN2BIN)", "The store's remaining requirement for the row's key just before this bin was placed.",
     "ARS_BBA_ALIGNED", "REQ at the session start less what bins placed earlier consumed (size key) or delivered (category key).", "BIN2BIN ALC"),
    ("MIN_BIN_QTY_OR_REV_QTY", "Units the Store Needed (BIN2BIN)", "Of the bin's units of this key, how many the store still needed.",
     "ARS_BBA_ALIGNED", "MIN(units of the key in the bin, REV_REQ).", "BIN2BIN ALC"),
    ("REQ_CONSUMED", "Requirement Filled (BIN2BIN)", "How much of the store's requirement this article row filled. Within a key, filled in article order.",
     "ARS_BBA_ALIGNED", "Spread of MIN_BIN_QTY_OR_REV_QTY over the key's article rows in ART order; EXCESS = QTY − REQ_CONSUMED.", "BIN2BIN ALC"),
    ("TOTAL_QTY_BIN_WISE", "Bin Total (BIN2BIN)", "Every unit in the bin — unmapped and unwanted ones too, because the bin moves whole.",
     "ARS_BBA_ALIGNED", "Σ QTY of the bin's rows in the inventory build.", "BIN2BIN ALC"),
    ("TOTAL_MIN_BIN_REV_QTY_BIN_WISE", "Units Needed in the Bin (BIN2BIN)", "How many of the bin's units the receiving store needed (the eligibility numerator).",
     "ARS_BBA_ALIGNED", "Σ over keys of MIN_BIN_QTY_OR_REV_QTY.", "BIN2BIN ALC"),
    ("BIN_QTY_AFTER_ALIGNMENT", "Bin Qty After (BIN2BIN)", "What stays in the bin after it is aligned. Always 0: bins are never split.",
     "ARS_BBA_ALIGNED", "0.", "BIN2BIN ALC"),
    ("REQ_MJ", "Category Requirement (BIN2BIN)", "How many units of a category a store still needs, built for the store list and the categories the bins hold.",
     "ARS_BBA_REQ_MJ", "ROUND(MAX(MJ_MBQ − MJ_STK, 0) × REQ_MULTIPLIER_PCT ÷ 100), MJ_MBQ = ROUND(MJ_DISP + MJ_SAL_PD × ALC_D) (1SZ Step 2 SQL). Stock includes open Pend ALC.", "BIN2BIN ALC"),
    ("REQ_SZ", "Size Requirement (BIN2BIN)", "How many units of one size of a category a store still needs.",
     "ARS_BBA_REQ_SZ", "ROUND(MAX(MJ_SZ_MBQ − MJ_SZ_STK, 0) × REQ_MULTIPLIER_PCT ÷ 100), size share from the Listing level-2 ladder (1SZ Step 2 SQL).", "BIN2BIN ALC"),
    ("CEILING_CONT_PCT", "Best Case % (BIN2BIN)", "For a bin that stayed: the best eligibility any allowed store could have given it before any other bin was placed.",
     "ARS_BBA_UNALIGNED", "CONT_PERCENT against the starting requirement, best store and phase. ≥ the minimum threshold → reason REQ_TAKEN, else BELOW_THRESHOLD.", "BIN2BIN ALC"),
    ("WAREHOUSE_RULE", "Warehouse Rule (BIN2BIN)", "Which stores may receive a bin of a warehouse: SAME (own RDC only), HOME_FIRST (own RDC first, others as a fallback), ANY. Required on every run — no default.",
     "ARS_BBA_SESSION", "Chosen on the Run page; the API refuses a run without it.", "BIN2BIN ALC"),
    ("STORE_ORDER", "Store Order (BIN2BIN)", "Which store gets a bin when several qualify. No store priority: the store that needs the bin most wins. REQ_DESC (default) or RANDOM (seeded, what-if only).",
     "ARS_BBA_SESSION (settings)", "Best fit: highest CONT % → highest demand for the bin's keys (Σ remaining requirement, not capped at the bin) → highest total remaining requirement → store code. First fit: highest demand for the bin's keys, same tie-breaks. Store-first: stores served from the biggest total requirement (categories the bins hold) down. No requirement = 0. A saved SCOPE_SEQ is read as REQ_DESC.", "BIN2BIN ALC"),
    ("STORE_SEQ", "Store Position (BIN2BIN)", "Store list: a stable row number only, not a priority. Session rows: the store's place in the order the run used (highest demand first).",
     "ARS_BBA_SCOPE_STORE, ARS_BBA_ALIGNED", "Store list: 1..n over included stores by RDC → HUB → ST_CD. ALIGNED / store summary: 1-based position in the run's store order (STORE_ORDER).", "BIN2BIN ALC"),
    ("EXCLUDE_REASON", "Why Left Out (BIN2BIN)", "Why a store or a bin was left out of a build (it is kept, with this reason, so the page can say why).",
     "ARS_BBA_SCOPE_STORE, ARS_BBA_BIN", "Stores: EXCLUDE_LIST, NOT_IN_INCLUDE_LIST, NO_RDC, RDC_FILTER, HUB_FILTER, STATUS_FILTER, LISTING_FILTER (blank LISTING = 0), INACTIVE, CLOSED, *_FILTER (unlisted stores are not read at all — the source is VW_MASTER_STORE). Bins: LOCKED, IN_MOTION (a putaway / pick open), GRT_PICKED, PASTE_EXCLUDE, NOT_IN_LIST, PATTERN_*, CATEGORY_*, SEASON_FILTER, UNMAPPED, NON_EA, NEGATIVE, SMALL_BIN, BIG_BIN.", "BIN2BIN ALC"),
    ("QTY_AT_LOCK", "Units Locked (BIN2BIN)", "How many units a bin held when its session was approved and the bin was locked to its store.",
     "ARS_BBA_BIN_LOCK", "Σ QTY of the bin's rows in the approved session (the whole bin). One ACTIVE lock per bin (filtered unique index); a LOCKED bin never enters a new inventory build.", "BIN2BIN ALC"),
    ("LOCK_STATUS", "Bin Lock Status (BIN2BIN)", "Where a bin's lock stands: ACTIVE (held for the store it was approved to), DISPATCHED (a newer LQUA shows the bin empty — the stock left), RELEASED (by a revert, or by hand with a reason). Shown on the transfer list; the column is ARS_BBA_BIN_LOCK.STATUS.",
     "ARS_BBA_BIN_LOCK (STATUS), transfer list", "ACTIVE on approve. → DISPATCHED when LQUA data newer than the lock has no stock for the bin (before every SAP_LQUA inventory build, or Check LQUA; never from a sample table). → RELEASED on revert or POST /locks/{id}/release.", "BIN2BIN ALC"),
    ("RELEASE_REASON", "Why the Lock Ended (BIN2BIN)", "Why a bin lock is no longer ACTIVE.",
     "ARS_BBA_BIN_LOCK", "Typed by the person who released it (3+ characters), 'approval reverted (Pend ALC op #n)', or 'LQUA <stamp>: bin empty' for DISPATCHED. RELEASED_BY / RELEASED_AT say who and when.", "BIN2BIN ALC"),
    ("EXCLUDED_BINS_JSON", "Bins Left Out (BIN2BIN)", "The bins an approver left out of an approval (\"approve without these bins\") — usually bins whose content changed in LQUA since the pack, or bins another session had locked.",
     "ARS_BBA_SESSION", "JSON list of bin codes. Those bins were neither posted to Pend ALC nor locked; they stay free for the next cycle. Cleared on revert.", "BIN2BIN ALC"),
    ("WALK_SEQ", "Walking Order (BIN2BIN)", "The order the warehouse picks the bins of a transfer list in, per RDC.",
     "transfer list (GET /bin2bin/sessions/{id}/transfer-list)", "1, 2, … per BIN_RDC over the bins sorted by LGPLA in natural order: letters as words, digit runs as numbers (A2-0101 < A2-0102 < A10-0101; E01 bins look like J4-1305-D5).", "BIN2BIN ALC"),
    # ── Second process (start.md › Second process) ──────────────────────────
    ("SERVER_KEY", "Server (Job Queue)", "The ARS installation a handed-over job belongs to: PC name and folder. Only that installation's jobs process takes it.",
     "ARS_JOB_QUEUE, ARS_JOB_SERVER", "PC name | folder of the ARS checkout. Set when the job is handed over.", "Platform"),
    ("ATTEMPTS", "Tries (Job Queue)", "How often a handed-over job was started. A Get Data load that was cut off starts again by itself, 3 tries in all; a mail only when an admin clicks Send again.",
     "ARS_JOB_QUEUE", "+1 each time the jobs process takes the row.", "Platform"),
    # ── Get Data · Snowflake → local SQL (get_data.md) ──────────────────────
    ("RUN_TYPE", "Run Trigger", "How a Get Data sync run started: AUTO (the job's IST schedule, or its automatic retry) or MANUAL (Run now, with the user's name in TRIGGERED_BY).",
     "GD_RUN", "Set when the run starts. ATTEMPT = 2 marks the automatic retry of a failed AUTO run.", "Get Data"),
    ("SOURCE_ROWS", "Snowflake Rows", "Rows Snowflake returned for the exact query that was loaded.",
     "GD_RUN", "Snowflake's row count for the data query itself (not a separate COUNT), so it matches what was fetched.", "Get Data"),
    ("ROWS_LOADED", "Rows Loaded", "Rows that reached SQL Server in a Get Data run.",
     "GD_RUN, GD_JOB (LAST_ROWS)", "COUNT(*) of the stage table after the load. Must equal SOURCE_ROWS, otherwise the run fails with 'Count mismatch' and the live table is not changed.", "Get Data"),
    ("LOAD_MODE", "Load Mode", "How a sync job writes its local table: replace (whole source, swapped in), incremental (rows with watermark ≥ last value, merged on key columns) or append (every run added).",
     "GD_JOB, GD_RUN", "Chosen on the job. Changing it clears the stored watermark.", "Get Data"),
    ("WATERMARK_VALUE", "Watermark", "The highest watermark-column value an incremental job has loaded. The next run reads rows at or above it.",
     "GD_JOB (WATERMARK_VALUE), GD_RUN (WATERMARK_FROM, WATERMARK_TO)", "MAX(watermark column) of the rows loaded by the last successful run; a timestamp is on the source's own clock. Cleared by a full reload or by changing the job's source, table, mode or watermark column.", "Get Data"),
    ("_GD_RUN_ID", "Get Data Run Id", "Audit column on every table a Get Data job loads (GD_SF_* by default): the run that wrote the row. Links to GD_RUN.",
     "Get Data job tables (GD_JOB.TARGET_TABLE), GD_RUN", "Stamped on every row at load; updated by an incremental MERGE when the row changes.", "Get Data"),
    ("_GD_LOADED_AT", "Loaded At", "Audit column on every table a Get Data job loads: when the row was written — IST once Get Data is switched to IST (Time Standard (IST).md, step 1), UTC for rows written before that (shown in IST either way; a <TABLE>__ARCH copy is always IST). In append mode it tells the daily snapshots apart.",
     "Get Data job tables", "Bulk loader: SQL Server's time when the load started, the same for every row of the run. Classic loader: the table default at insert. Both on Get Data's clock (IST after the switch). Refreshed when an incremental MERGE updates the row.", "Get Data"),
    ("LOADER", "Loader", "How a Get Data run wrote rows to SQL Server: bulk (bcp, the default, about 96,000 rows/s) or classic (parameterised inserts, the fallback).",
     "GD_RUN", "bulk unless the job is set to classic, bcp is missing or too old (no -Y / -u options), GET_DATA_FAST_LOADER=0, no bcp login works, a column is BINARY, or a text value contains 0x1E/0x1F/NUL — the run message gives the reason.", "Get Data"),
    ("LOADER_PREF", "Loader Choice", "The loader a sync job asks for: bulk (default) or classic. Chosen in the job form.",
     "GD_JOB", "Set on the job. A bulk job still runs classic when its data can't go through bcp exactly; that run's LOADER says classic and the message says why.", "Get Data"),
    ("ALLOW_EMPTY", "Allow Empty Result", "Whether a full-replace job may empty its local table when Snowflake returns 0 rows.",
     "GD_JOB", "Off (default): 0 rows from Snowflake while the local table has rows fails the run and keeps the rows. On: the empty result replaces the table.", "Get Data"),
    ("COLUMN_MAP", "Column Mapping", "Which Snowflake columns a sync job loads and the name each gets in the local table — rename or skip, set in the job's Columns section.",
     "GD_JOB (the choice: [{source, name, load}]), GD_RUN (what a run used: {source: name, or null when skipped})", "Set on the job. Empty = every column under its Snowflake name. Columns not listed load under their own name.", "Get Data"),
    ("USE_PREFIX", "Add Table Prefix", "Whether a sync job puts its prefix (TARGET_PREFIX) in front of the local table name typed on the job.",
     "GD_JOB", "1 (default, and every job saved before 2026-11-05): TARGET_TABLE = TARGET_PREFIX + name, unless the name already starts with it. 0: TARGET_TABLE = the name as typed (upper-cased; other characters become _).", "Get Data"),
    ("TARGET_PREFIX", "Table Prefix", "The prefix of a sync job's local table, e.g. GD_SF_ in GD_SF_STORE_STOCK. Each job can change it.",
     "GD_JOB", "Set on the job; a new job starts with the module default (GD_SETTING DEFAULT_PREFIX, changed on the Sync Jobs page and shared by every server; GD_SF_ when unset). Letters, digits and _, starting with a letter, ≤ 30 characters, not ARS_. Kept while USE_PREFIX is off so it comes back when ticked.", "Get Data"),
    ("TARGET_ADOPTED", "Took Over Existing Table", "1 when a sync job loads into a table that existed before and was not made by Get Data (for example an input table another server used to fill).",
     "GD_JOB", "Set on save when the chosen table exists without the _GD_RUN_ID audit column and the user ticked 'Replace this existing table'. Dropping such a table on delete needs its name typed back.", "Get Data"),
    ("MAIL_STATUS", "Failure Mail", "Whether the e-mail about a Get Data run went out: SENT, FAILED (the mail server refused it) or NOT_SENT (no addresses, no mail server, or notifications off). Set on failed runs, and on a retry that recovered.",
     "GD_RUN (MAIL_STATUS, MAIL_NOTE)", "Written by get_data_notify after the run is recorded. MAIL_NOTE = the addresses it went to, or why not. Empty on runs that needed no mail (success, stopped, skipped). Addresses: GD_SETTING FAIL_MAIL_TO.", "Get Data"),
    ("FAIL_MAIL_TO", "Failure Mail To", "Who gets an e-mail when any Get Data sync run fails, and again when the job loads again (RESOLVED) — one list for the whole module, set on the Sync Jobs page.",
     "GD_SETTING (SETTING_KEY = 'FAIL_MAIL_TO')", "Comma-separated addresses (at most 30), checked on save. Empty = no mail. An e-mail in an incident's OWNER is added for that job. Sent through Settings › Email only while Enable Notifications is ticked.", "Get Data"),
    ("FAIL_MAIL_LINK", "Mail Link Address", "The address the links in Get Data failure / resolved mails start with (e.g. http://server:3001), so a click opens the run or the incident directly.",
     "GD_SETTING (SETTING_KEY = 'FAIL_MAIL_LINK')", "Settings › Email app_url wins when set. Otherwise this: taken from the browser when the mail list is first saved on Sync Jobs, changeable there; scheme://host[:port] only. Empty = no links.", "Get Data"),
    ("INCIDENT", "Failure Incident", "A run of failed runs of one Get Data job until its next successful run, named by its first failed run (incident #376). Shown on Get Data › Failure Tracker.",
     "derived from GD_RUN (get_data_failures.streaks); review in GD_FAIL_REVIEW.FIRST_RUN_ID", "Stopped, skipped and running runs are ignored. State Failing until a successful run; then Resumed with RESUMED_AT (that run's end) and RESUMED_BY (user (Run now) / scheduler (schedule) / scheduler (automatic retry) / change or safety trigger). DOWN_MIN = first failure → resumed.", "Get Data"),
    ("FAIL_REASON", "Failure Reason", "Why a Get Data run failed, as a category read from its message: Stopped responding, Server software missing, Snowflake access / key, Snowflake connection, Snowflake query, Count / value check, Empty source, bcp / bulk load, Column / type, Table guard, SQL Server, Job setup, Other.",
     "Failure Tracker (get_data_failures.classify over GD_RUN.MESSAGE)", "First matching pattern wins (specific before general); the message itself is kept. An incident shows its last failure's reason.", "Get Data"),
    ("REVIEW_STATUS", "Incident Review", "Where the permanent fix of a Get Data failure incident stands: To review (PENDING), Working on it (IN_PROGRESS), Fixed permanently (FIXED), No action needed (NO_ACTION).",
     "GD_FAIL_REVIEW (with ROOT_CAUSE, ACTION, OWNER); every change in GD_FAIL_REVIEW_LOG", "Set on the Failure Tracker (Review incidents right). FIXED and NO_ACTION need a root cause. An incident is open while failing or not reviewed to FIXED / NO_ACTION; open incidents stay on the tracker whatever date they began.", "Get Data"),
    ("APPLIED_COLUMN_MAP", "Applied Column Names", "The local column names a sync job's table has after its last successful run, by Snowflake column.",
     "GD_JOB", "Written after each successful run. An incremental/append run renames a column in place (sp_rename) from this name to the new mapped name, so rows are kept.", "Get Data"),
    ("ARCHIVE_ON", "Keep Archive", "Whether a sync job keeps a dated copy of its local table in <TABLE>__ARCH after every successful run.",
     "GD_JOB", "Set on the job (Sync Jobs › Keep archive). Off by default. Turning it off keeps the copies already made.", "Get Data"),
    ("ARCHIVE_DAYS", "Archive Days Kept", "How many days of copies a sync job's archive keeps.",
     "GD_JOB", "1–366, default 30. After each copy, dates on or before (newest copy's date − ARCHIVE_DAYS) are deleted.", "Get Data"),
    ("ARCHIVE_DATE_COL", "Archive Date Column", "The column whose newest value dates each archive copy (e.g. DATE, the MSA stock date).",
     "GD_JOB", "Blank = the run day in IST. If the column is missing or holds no dates, the copy is filed under the run day and the run says so.", "Get Data"),
    ("_GD_SNAP_DATE", "Archive Copy Date", "The date an archived row's copy is filed under, in a job's <TABLE>__ARCH.",
     "<TABLE>__ARCH (Get Data Keep archive)", "MAX of the job's ARCHIVE_DATE_COL in the local table at copy time, else the run day (IST). One copy per date: a re-run with the same date replaces it.", "Get Data"),
    ("_GD_ARCHIVED_AT", "Archive Copy Made At (IST)", "When an archived row's copy was made, in IST, in a job's <TABLE>__ARCH.",
     "<TABLE>__ARCH (Get Data Keep archive)", "IST time of the copy at the end of the run (UTC + 5:30, written as IST since 2026-11-17; copies made earlier were converted).", "Get Data"),
    ("ARCHIVE_STATUS", "Archive Result", "What a run's archive step did: done or failed; blank when the job keeps no archive.",
     "GD_RUN (with ARCHIVE_DATE, ARCHIVE_ROWS)", "Written at the end of a successful run of a job with Keep archive on. failed = the copy failed; the load itself stands and MESSAGE says why.", "Get Data"),
    ("HISTORY_ON", "Keep Change History", "Whether a sync job records what each load changed against the load before (key, column, old value, new value).",
     "GD_JOB", "Set on the job (Sync Jobs › Keep change history). Off by default, Full replace only, needs a key column. Does not need Keep archive.", "Get Data"),
    ("HISTORY_DAYS", "Change History Days Kept", "How many days a sync job's recorded changes are kept.",
     "GD_JOB", "1–3650, default 365. Older rows of GD_CHANGE_LOG are deleted after each load of the job.", "Get Data"),
    ("HISTORY_SKIP", "Columns Not Watched", "The columns a sync job's change history leaves out. Every other column is watched, new ones too.",
     "GD_JOB", "JSON list of local column names; NULL = all columns are watched.", "Get Data"),
    ("HISTORY_STATUS", "Change History Result", "What a run's change history step did: done or failed; blank when it is off or there was nothing to compare with.",
     "GD_RUN (with HISTORY_ROWS)", "HISTORY_ROWS = rows saved in GD_CHANGE_LOG by the run. failed = the load itself stands and MESSAGE says why.", "Get Data"),
    ("CHANGE_TYPE", "Change Type", "What a load did to a value or a row: CHANGED, NEW or GONE.",
     "GD_CHANGE_LOG (with KEY_VALUE, COLUMN_NAME, OLD_VALUE, NEW_VALUE, CHANGED_AT)", "CHANGED = one row per changed value; NEW / GONE = one row per key, without a column. CHANGED_AT is IST.", "Get Data"),
    ("ARCHIVE_MS", "Archive Time", "How long a Get Data run's archive step took (copy into <TABLE>__ARCH + removing dates past the days kept), in milliseconds.",
     "GD_RUN", "Written with ARCHIVE_STATUS, also when the copy failed. Runs before 19-Nov-2026 have it only in MESSAGE ('…; 283s).'), which the screens read. Get Data time = DURATION_MS − ARCHIVE_MS − WAIT_MS.", "Get Data"),
    ("WAIT_MS", "Waited For A Slot", "How long a Get Data run waited for a free run slot before it started loading, in milliseconds.",
     "GD_RUN", "NULL / 0 = no wait. Part of DURATION_MS; shown apart so the Get Data time is the load alone.", "Get Data"),
    ("LOAD_MS", "Get Data Time", "How long a Get Data run took to load the table, without its archive step and slot wait.",
     "API (Sync Jobs › Last run, Run History), not stored", "DURATION_MS − ARCHIVE_MS − WAIT_MS (never below 0). The Sync Jobs list sends it as LAST_LOAD_MS with LAST_TOTAL_MS / LAST_ARCHIVE_MS / LAST_WAIT_MS of the job's last run.", "Get Data"),
    ("CATEGORY", "Job Category", "The group a Get Data sync job belongs to (e.g. Stock, Masters); blank = none.",
     "GD_JOB", "Free text up to 60 characters, set on the job form or with Move on Sync Jobs; one spelling per category (typing 'stock' joins 'Stock'). Sync Jobs groups and filters by it; Run History filters by it. Renaming a category renames it on every job in it.", "Get Data"),
]


# ── Helpers ─────────────────────────────────────────────────────────────────
def _ensure_table(conn) -> None:
    conn.execute(text(f"""
        IF OBJECT_ID('{TABLE}', 'U') IS NULL
        CREATE TABLE [{TABLE}] (
            id             INT IDENTITY(1,1) PRIMARY KEY,
            column_name    NVARCHAR(128)  NOT NULL,
            abbreviation   NVARCHAR(256)  NULL,
            purpose        NVARCHAR(MAX)  NULL,
            related_tables NVARCHAR(1024) NULL,
            formula        NVARCHAR(MAX)  NULL,
            module         NVARCHAR(128)  NULL,
            updated_by     NVARCHAR(128)  NULL,
            updated_at     DATETIME2      NOT NULL DEFAULT SYSDATETIME()
        )
    """))
    # Idempotent top-up: insert any SEED column that isn't already present.
    # Runs on first use (empty table) AND after the SEED list grows, so the
    # live dictionary picks up newly-documented columns without wiping any
    # user-edited rows (match is by column_name).
    existing = {
        (r[0] or "").strip().lower()
        for r in conn.execute(text(f"SELECT column_name FROM [{TABLE}]")).fetchall()
    }
    added = 0
    refreshed = 0
    for col, abbr, purpose, tables, formula, module in SEED:
        if (col or "").strip().lower() in existing:
            # Row already present — refresh it ONLY if it is still system-owned
            # (updated_by in 'seed'/'code-sweep'), so edits to the SEED list
            # propagate to the live dictionary while any USER-edited row (whose
            # updated_by is a username/email, set by the POST/PUT endpoints) is
            # left untouched. updated_by is consolidated to 'seed' on refresh.
            res = conn.execute(text(f"""
                UPDATE [{TABLE}]
                SET abbreviation = :a, purpose = :p, related_tables = :t,
                    formula = :f, module = :m, updated_by = 'seed', updated_at = SYSDATETIME()
                WHERE column_name = :c
                  AND ISNULL(updated_by, 'seed') IN ('seed', 'code-sweep')
                  AND (ISNULL(abbreviation,'') <> ISNULL(:a,'')
                    OR ISNULL(purpose,'')       <> ISNULL(:p,'')
                    OR ISNULL(related_tables,'')<> ISNULL(:t,'')
                    OR ISNULL(formula,'')       <> ISNULL(:f,'')
                    OR ISNULL(module,'')        <> ISNULL(:m,''))
            """), {"c": col, "a": abbr, "p": purpose, "t": tables, "f": formula, "m": module})
            refreshed += (res.rowcount or 0)
            continue
        conn.execute(text(f"""
            INSERT INTO [{TABLE}] (column_name, abbreviation, purpose, related_tables, formula, module, updated_by)
            VALUES (:c, :a, :p, :t, :f, :m, 'seed')
        """), {"c": col, "a": abbr, "p": purpose, "t": tables, "f": formula, "m": module})
        added += 1
    if added or refreshed:
        logger.info(f"[data-dictionary] seeded {added} new, refreshed {refreshed} seed-owned entries")
    conn.commit()


def _row_to_dict(r) -> dict:
    return {
        "id": r[0], "column_name": r[1], "abbreviation": r[2], "purpose": r[3],
        "related_tables": r[4], "formula": r[5], "module": r[6],
        "updated_by": r[7], "updated_at": str(r[8]) if r[8] else None,
    }


COLS = "id, column_name, abbreviation, purpose, related_tables, formula, module, updated_by, updated_at"


# ── Endpoints ───────────────────────────────────────────────────────────────
@router.get("", response_model=APIResponse)
def list_entries(q: Optional[str] = None, current_user: User = Depends(get_current_user)):
    de = get_data_engine()
    with de.connect() as conn:
        _ensure_table(conn)
        if q:
            rows = conn.execute(text(f"""
                SELECT {COLS} FROM [{TABLE}]
                WHERE column_name LIKE :q OR abbreviation LIKE :q OR purpose LIKE :q
                   OR related_tables LIKE :q OR formula LIKE :q OR module LIKE :q
                ORDER BY module, column_name
            """), {"q": f"%{q}%"}).fetchall()
        else:
            rows = conn.execute(text(
                f"SELECT {COLS} FROM [{TABLE}] ORDER BY module, column_name"
            )).fetchall()
    return {"success": True, "data": [_row_to_dict(r) for r in rows]}


@router.get("/export")
def export_entries(q: Optional[str] = None, current_user: User = Depends(EXPORT)):
    """Download the data dictionary as an .xlsx (honours the same ?q= filter
    as the list endpoint). One sheet, human-readable column headers."""
    import io
    import pandas as pd
    from fastapi.responses import StreamingResponse

    de = get_data_engine()
    with de.connect() as conn:
        _ensure_table(conn)
        if q:
            rows = conn.execute(text(f"""
                SELECT {COLS} FROM [{TABLE}]
                WHERE column_name LIKE :q OR abbreviation LIKE :q OR purpose LIKE :q
                   OR related_tables LIKE :q OR formula LIKE :q OR module LIKE :q
                ORDER BY module, column_name
            """), {"q": f"%{q}%"}).fetchall()
        else:
            rows = conn.execute(text(
                f"SELECT {COLS} FROM [{TABLE}] ORDER BY module, column_name"
            )).fetchall()

    df = pd.DataFrame([{
        "Module":         r[6],
        "Column":         r[1],
        "Abbreviation":   r[2],
        "Purpose":        r[3],
        "Related tables": r[4],
        "Formula":        r[5],
        "Updated by":     r[7],
        "Updated at":     str(r[8]) if r[8] else None,
    } for r in rows], columns=[
        "Module", "Column", "Abbreviation", "Purpose",
        "Related tables", "Formula", "Updated by", "Updated at",
    ])

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        df.to_excel(xw, index=False, sheet_name="Data Dictionary")
        # Widen columns for readability.
        ws = xw.sheets["Data Dictionary"]
        widths = {"A": 16, "B": 26, "C": 30, "D": 70, "E": 40, "F": 55, "G": 14, "H": 20}
        for col, w in widths.items():
            ws.column_dimensions[col].width = w
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=ars_data_dictionary.xlsx"},
    )


@router.post("", response_model=APIResponse)
def create_entry(payload: DictEntryPayload, current_user: User = Depends(CREATE)):
    if not payload.column_name.strip():
        raise HTTPException(status_code=400, detail="column_name is required")
    de = get_data_engine()
    with de.connect() as conn:
        _ensure_table(conn)
        row = conn.execute(text(f"""
            INSERT INTO [{TABLE}] (column_name, abbreviation, purpose, related_tables, formula, module, updated_by)
            OUTPUT INSERTED.{COLS.replace(', ', ', INSERTED.')}
            VALUES (:c, :a, :p, :t, :f, :m, :u)
        """), {
            "c": payload.column_name.strip(), "a": payload.abbreviation,
            "p": payload.purpose, "t": payload.related_tables,
            "f": payload.formula, "m": payload.module,
            "u": getattr(current_user, "username", None) or getattr(current_user, "email", "user"),
        }).fetchone()
        conn.commit()
    return {"success": True, "data": _row_to_dict(row)}


@router.put("/{entry_id}", response_model=APIResponse)
def update_entry(entry_id: int, payload: DictEntryUpdate,
                 current_user: User = Depends(EDIT)):
    fields = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="nothing to update")
    sets = ", ".join(f"[{k}] = :{k}" for k in fields)
    de = get_data_engine()
    with de.connect() as conn:
        _ensure_table(conn)
        result = conn.execute(text(f"""
            UPDATE [{TABLE}]
            SET {sets}, updated_by = :_user, updated_at = SYSDATETIME()
            WHERE id = :_id
        """), {**fields,
               "_user": getattr(current_user, "username", None) or getattr(current_user, "email", "user"),
               "_id": entry_id})
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="entry not found")
        row = conn.execute(text(f"SELECT {COLS} FROM [{TABLE}] WHERE id = :i"), {"i": entry_id}).fetchone()
        conn.commit()
    return {"success": True, "data": _row_to_dict(row)}


@router.delete("/{entry_id}", response_model=APIResponse)
def delete_entry(entry_id: int, current_user: User = Depends(DELETE)):
    de = get_data_engine()
    with de.connect() as conn:
        _ensure_table(conn)
        result = conn.execute(text(f"DELETE FROM [{TABLE}] WHERE id = :i"), {"i": entry_id})
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="entry not found")
        conn.commit()
    return {"success": True, "data": {"deleted": entry_id}}
