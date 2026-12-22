/**
 * Reports › MSA Option Status — what every column is, how it is worked out and where it
 * is read from (backend services/msa_option_status.py). One place: the page builds its
 * header tips and the Help window from it, so keep it in step with the service.
 *
 * Tokens in `src`, filled with the tables the report read for the run shown:
 *   {STOCK}    the stock source — the run's own MSA snapshot (ARS_MSA_TOTAL_HISTORY /
 *              _PARKED, by SESSION_ID) or, with Live stock, ARS_MSA_TOTAL (latest sequence)
 *   {LISTING}  the run's listing (ARS_LISTING_WORKING, or ARS_LISTING_WORKING_HISTORY / _PARKED)
 *   {ALLOC}    the run's allocator rows (ARS_ALLOC_WORKING, or ARS_ALLOC_HISTORY / _PARKED)
 */

export const OPTION = 'Option = MAJ_CAT × GEN_ART_NUMBER × CLR (all RDCs and FRESH / GRT together — company level)'
const REQ1 = 'OPT_REQ_ROD (requirement over the run’s I_ROD rounds), else OPT_REQ; below 0 counts as 0'
const SENT1 = 'ALLOC_QTY + HOLD_QTY (shipped + held for the store)'
const LISTED = 'listed store = a store × option row of the run whose store has a display planned for the MAJ_CAT (MJ_DISP_Q > 0)'

// column groups of the Options table (GhTable bands; the whole group can be moved)
export const GROUPS = {
  OPT: { label: 'OPTION', head: 'bg-slate-200 text-slate-700', th: 'bg-slate-100', line: 'border-l-slate-300', tip: OPTION },
  RESULT: { label: 'DISPATCH & WHY', head: 'bg-rose-100 text-rose-800', th: 'bg-rose-50', line: 'border-l-rose-300', tip: 'What happened to the option in the run, and the main reason requirement was not sent' },
  STOCK: { label: 'RDC STOCK', head: 'bg-indigo-100 text-indigo-800', th: 'bg-indigo-50', line: 'border-l-indigo-300', tip: 'RDC stock of the option, every RDC together' },
  STORES: { label: 'STORES', head: 'bg-teal-100 text-teal-800', th: 'bg-teal-50', line: 'border-l-teal-300', tip: 'Store counts of the run — listed stores have a display planned for the MAJ_CAT; stores with no display are counted apart' },
  QTY: { label: 'REQUIREMENT & DISPATCH', head: 'bg-amber-100 text-amber-800', th: 'bg-amber-50', line: 'border-l-amber-300', tip: 'Pieces over the listed stores of the run' },
  OS: { label: 'STORES BY STATUS AFTER ALLOC', head: 'bg-emerald-100 text-emerald-800', th: 'bg-emerald-50', line: 'border-l-emerald-300', tip: 'OPT_STATUS of each listed store × option after allocation (listing Part 8.5). A kept run has none — the listing stamps it after keeping the rows — so the report works it out from the row by the same rule' },
  OT: { label: 'STORES BY TYPE BEFORE ALLOC', head: 'bg-sky-100 text-sky-800', th: 'bg-sky-50', line: 'border-l-sky-300', tip: 'OPT_TYPE of each listed store × option the run worked with' },
  SS: { label: 'STORES BY STORE STATUS', head: 'bg-violet-100 text-violet-800', th: 'bg-violet-50', line: 'border-l-violet-300', tip: 'Listed stores by the store’s own status at the run (ST_STATUS from the store master, on the listing row): OLD / NEW / UPC — click a figure for those stores' },
  ATTR: { label: 'ATTRIBUTES', head: 'bg-gray-200 text-gray-700', th: 'bg-gray-100', line: 'border-l-gray-300', tip: 'Article attributes and hierarchy' },
}
export const bandsFor = (stockLabel) => Object.entries(GROUPS).map(([key, g]) => ({ key, ...g, label: key === 'STOCK' ? stockLabel : g.label }))

const OS_WHAT = {
  NL: 'Newly listed — new option (TBL) sent and its display covered',
  RL: 'Repeat listed — live option refilled, or TBC sent to full cover',
  WRL: 'Waiting RL — live option (RL), nothing sent this run',
  UNQ: 'Unqualified — new option (TBL), nothing sent this run (an old snapshot’s ‘TBL’ status counts here)',
  MIX: 'Mixed — sent something but the display is still under threshold (also TBC that got nothing), or MIX before allocation',
  L: 'Covered — store already covered, no RDC stock or hold for it; never allocated',
}
// OPT_STATUS after allocation: the listing stamps it in Part 8.5, after Part 8.4 has kept the run's rows
// (ARS_LISTING_WORKING_HISTORY / _PARKED) — a kept run has none, so the report works it out from the row
// by the same rule, first match (the service's opt_status_expr); g = the run's threshold × ACS_D
export const OS_RULE_STEPS = [
  ['OPT_TYPE L', 'L'], ['OPT_TYPE MIX', 'MIX'],
  ['RL, nothing sent (ALLOC_QTY 0)', 'WRL'], ['TBL, nothing sent (ALLOC_QTY 0)', 'UNQ'],
  ['Store stock after the run (STK_TTL + ALLOC_QTY) under g', 'MIX'],
  ['TBL', 'NL'], ['TBC or RL', 'RL'], ['Anything else: sent → RL, nothing sent → L', 'RL / L'],
]
export const osRuleG = (rule) => `g = ${Math.round((rule?.THR ?? 0.6) * 1000) / 10}% × ACS_D (${rule?.ACS ?? 18} when ACS_D is 0 or blank)`
const OS_STAMPED = "the listing's stamp, else worked out by its rule (Part 8.5 — a kept run has none)"
// the same in SQL, to check a store's status in SSMS
export const osCaseSql = (rule) => `CASE WHEN UPPER(LTRIM(RTRIM(OPT_STATUS))) = 'TBL' THEN 'UNQ'
         WHEN OPT_STATUS IN ('NL', 'RL', 'WRL', 'UNQ', 'MIX', 'L') THEN OPT_STATUS   -- the listing's stamp (a kept run has none)
         WHEN OPT_TYPE = 'L' THEN 'L' WHEN OPT_TYPE = 'MIX' THEN 'MIX'
         WHEN OPT_TYPE = 'RL' AND ISNULL(ALLOC_QTY, 0) = 0 THEN 'WRL'
         WHEN OPT_TYPE = 'TBL' AND ISNULL(ALLOC_QTY, 0) = 0 THEN 'UNQ'
         WHEN ISNULL(STK_TTL, 0) + ISNULL(ALLOC_QTY, 0) < ${rule?.THR ?? 0.6} * ISNULL(NULLIF(ACS_D, 0), ${rule?.ACS ?? 18}) THEN 'MIX'
         WHEN OPT_TYPE = 'TBL' THEN 'NL' WHEN OPT_TYPE IN ('TBC', 'RL') THEN 'RL'
         WHEN ISNULL(ALLOC_QTY, 0) > 0 THEN 'RL' ELSE 'L' END`
const OT_WHAT = {
  RL: 'Regular listed — live at the store', TBC: 'To be continued — live, under cover', TBL: 'To be listed — new to the store',
  MIX: 'MIX — store stock under the display threshold, no RDC stock or hold', L: 'L — store covered, no RDC stock or hold',
}

// ── Options table ───────────────────────────────────────────────────────────
export const OPTIONS_HELP = {
  MAJ_CAT: { label: 'MAJ_CAT', what: 'Category of the option', algo: OPTION, src: '{STOCK}.MAJ_CAT, else {LISTING}.MAJ_CAT' },
  GEN_ART_NUMBER: { label: 'GEN_ART', what: 'Generic article of the option', algo: OPTION, src: '{STOCK}.GEN_ART_NUMBER / {LISTING}.GEN_ART_NUMBER' },
  CLR: { label: 'CLR', what: 'Colour of the option', algo: OPTION, src: '{STOCK}.CLR / {LISTING}.CLR' },
  DESC: { label: 'DESCRIPTION', what: 'Article description', algo: 'MAX(GEN_ART_DESC)', src: '{STOCK}.GEN_ART_DESC, else {LISTING}.GEN_ART_DESC' },
  STATUS: { label: 'DISPATCH', what: 'What the run did with the option over its listed stores',
    algo: 'First match: no row in the run → Not in the run · rows but no listed store (no display anywhere) → No display · REQUIREMENT = 0 → No store need · SENT = 0 → Needed, nothing sent · REQ LEFT ≥ 0.5 → Part sent, need left · else All need sent',
    src: '{LISTING} (see REQUIREMENT, SENT, REQ LEFT)' },
  WHY: { label: 'MAIN REASON NOT SENT', what: 'The reason that held back the most requirement over the listed stores (hover: every reason)',
    algo: 'Per listed store × option with requirement left, first match: the listing gate that kept it from the allocator (ELIG_REASON when ELIG_FLAG = 0, else the LISTED_REASON gates) → the allocator’s code on its size rows (SKIP_REASON: a code with requirement not sent first, then a code on any row) → the code the allocator wrote on the listing row’s ALLOC_REMARKS (option-level skips: SKIP_STORE_BROKEN, SKIP_PRI_BROKEN, sec-cap …) → NO_REASON (short, no rule) → Allocator sent its full size target → No RDC stock at the run. Reason qty = Σ requirement left of its stores; the reasons add up to REQ LEFT',
    src: '{LISTING}.ELIG_FLAG / ELIG_REASON / LISTED_FLAG / LISTED_REASON / ALLOC_REMARKS + {ALLOC}.SKIP_REASON / SZ_REQ / SHIP_QTY / ALLOC_STATUS' },
  SIZE_SET: { label: 'SIZE SET', what: 'Whether every size of the option has free RDC stock: Full · Broken · No free',
    algo: 'FREE SZ = SIZES → Full · FREE SZ > 0 → Broken · else No free', src: '{STOCK} + Master_CONT_SZ (see FREE SZ / SIZES)' },
  SZ: { label: 'SIZES', what: 'Sizes of the option: the planned sizes of its MAJ_CAT plus any size with free stock that is not planned (5 planned + 1 more with stock = 6)',
    algo: 'Planned = the company CONT % plan (Master_CONT_SZ, ST_CD = CO, CONT > 0; A / NA left out). SIZES = planned ∪ free sizes. An option whose sizes are only A / NA is one size (its own) — so is one with free stock in an A / NA size, or whose only stock is A / NA: the A / NA article is the whole option in one, so 1 / 1 and complete (real sizes free beside it are listed in the hover, not counted). A MAJ_CAT with no company plan: the option’s sizes in the MSA (every variant, zero-stock ones as placeholders)',
    src: 'Master_CONT_SZ.SZ, CONT (CO) + {STOCK}.SZ, FNL_Q' },
  SZ_FREE: { label: 'FREE SZ / SIZES', what: 'Free sizes / sizes of the option (hover: planned sizes, sizes with no free stock, free sizes not planned)',
    algo: 'FREE SZ = sizes whose Σ FNL_Q (> 0 rows) over every RDC and type is above 0 · SIZES as above (planned ∪ free). Sorted by FREE SZ ÷ SIZES',
    src: '{STOCK}.SZ, FNL_Q + Master_CONT_SZ (CO)' },
  SZ_FREE_CONT: { label: 'FREE SZ CONT %', what: 'How much of the MAJ_CAT’s company size plan the free sizes cover — FREE SZ 4 / 5 → the CONT % of those 4 sizes added up (100 % = every planned size free)',
    algo: 'Σ CONT × 100 of the planned sizes with free stock (Σ FNL_Q of the size over every RDC > 0). A free size not in the plan adds 0. One-size option (A / NA — also an option with free A / NA stock, even when its planned sizes have none): 100 % when free, else 0. A MAJ_CAT with no company plan: blank. The plan adds up to 100 % for 299 of 301 MAJ_CATs (hover says when it does not). TOTAL row: the average over the options shown',
    src: 'Master_CONT_SZ.CONT (ST_CD = CO) + {STOCK}.SZ, FNL_Q' },
  SZ_MISS_CONT: { label: 'NO STOCK SZ CONT %', what: 'The planned CONT % of the sizes with no free stock, added up — what the option misses of its size plan (hover: size by size)',
    algo: 'Σ CONT × 100 of the planned sizes whose Σ FNL_Q over every RDC is 0 = plan total − FREE SZ CONT %. 0 when every planned size is free; one-size option: 100 when not free; a MAJ_CAT with no company plan: blank. TOTAL row: the average over the options shown',
    src: 'Master_CONT_SZ.CONT (ST_CD = CO) + {STOCK}.SZ, FNL_Q' },
  SZ_MISSING: { label: 'SIZES WITHOUT STOCK', what: 'The sizes with no free stock (Broken options only) — a planned size the option has no article in counts too', algo: 'SIZES − FREE SZ, in wearing order', src: '{STOCK}.SZ, FNL_Q + Master_CONT_SZ (CO)' },
  SZ_OFF_PLAN: { label: 'FREE, NOT PLANNED', what: 'Sizes with free stock that the MAJ_CAT’s company plan does not have — counted in SIZES', algo: 'FREE SZ − planned sizes', src: '{STOCK}.SZ, FNL_Q + Master_CONT_SZ (CO)' },
  STK: { label: 'RDC STOCK', what: 'RDC stock of the option (hover: per RDC)', algo: 'Σ STK_QTY over every RDC, variant and type', src: '{STOCK}.STK_QTY' },
  PEND: { label: 'PENDING', what: 'Pending allocation held against the stock: approved, no delivery order yet — on the sizes × RDCs that hold stock',
    algo: 'Σ PEND_QTY over the MSA rows (variant × RDC × type) with STK_QTY > 0 — pending on a row with no stock holds nothing back and is in PENDING, NO STOCK. Of the run: as it was when the run started. Live: re-synced from the open ledger (ARS_PEND_ALC, PEND_QTY = ALLOC_QTY − DO_QTY, by COALESCE(NULLIF(SRC_RDC,\'\'), RDC)) after every approve / DO, while STK_QTY stays at the MSA’s stock date',
    src: '{STOCK}.PEND_QTY' },
  PEND_NO_STK: { label: 'PENDING, NO STOCK', what: 'Pending allocation on sizes × RDCs where the option has no stock — not taken off any stock (the stock already left the MSA stock, the DO not yet closed in the ledger)',
    algo: 'Σ PEND_QTY over the MSA rows with STK_QTY ≤ 0 or blank. PENDING + PENDING, NO STOCK = Σ PEND_QTY of every row', src: '{STOCK}.PEND_QTY, STK_QTY' },
  HOLD: { label: 'HOLD', what: 'Stock held for stores (TBL hold)', algo: 'Σ HOLD_QTY', src: '{STOCK}.HOLD_QTY' },
  FREE: { label: 'FREE BEFORE ALC', what: 'Free stock before the run allocated (the opening MSA) — what allocation could send (hover: per RDC). With Live stock: free stock now', algo: 'Σ FNL_Q > 0; FNL_Q = MAX(STK_QTY − PEND_QTY − HOLD_QTY, 0) per variant × RDC × type. RDC STOCK − PENDING − HOLD = FREE, except where a row’s pending is above its stock (FNL_Q stops at 0, the extra pending takes nothing more)', src: '{STOCK}.FNL_Q' },
  ALC_Q: { label: 'ALC_Q', what: 'Last allocation qty: what the run allocated out of this RDC stock (ALLOC_QTY, every store) — hover for the split, click for the stores that got it',
    algo: 'Σ ALLOC_QTY of every store row of the run (listed and no-display stores; the no-display part should be 0). Held qty (HOLD_QTY) is not in it — SENT in the run’s columns is ALC_Q + held for listed stores',
    src: '{LISTING}.ALLOC_QTY' },
  FREE_AFT: { label: 'FREE AFTER ALC', what: 'Free stock left after the run: FREE BEFORE ALC − ALC_Q − held for stores (hover: the sum). The run’s own stock only — blank with Live stock, whose pending already takes off an approved run. Stays the option’s (every store) when store statuses are picked',
    algo: 'MAX(FREE BEFORE ALC − Σ ALLOC_QTY − Σ HOLD_QTY, 0) over every store row of the run (listed and no-display stores; a warehouse hold reserves pieces, so it comes off too)',
    src: '{STOCK}.FNL_Q, {LISTING}.ALLOC_QTY, HOLD_QTY' },
  RUN_STORES: { label: 'STORES IN RUN', what: 'Every store × option row the run made for the option', algo: 'COUNT(*) of its listing rows (one per store)', src: '{LISTING}' },
  NO_DISP_STORES: { label: 'NO DISPLAY (NOT LISTED)', what: 'Stores with no display planned for the MAJ_CAT — not counted as listed stores; the listing marks them NO_DISPLAY and the allocator never sends there',
    algo: 'COUNT of rows with MJ_DISP_Q ≤ 0 (or blank)', src: '{LISTING}.MJ_DISP_Q' },
  NO_DISP_STK_STORES: { label: 'NO DISPLAY, WITH STOCK', what: 'Stores with no display that still hold stock of the option (not aligned)', algo: 'COUNT of rows with MJ_DISP_Q ≤ 0 and STK_TTL > 0', src: '{LISTING}.MJ_DISP_Q, STK_TTL' },
  NO_DISP_STK: { label: 'STOCK AT NO-DISPLAY STORES', what: 'Store stock of the option where no display is planned — stock not aligned with the plan', algo: 'Σ STK_TTL of rows with MJ_DISP_Q ≤ 0', src: '{LISTING}.STK_TTL' },
  NO_DISP_SENT: { label: 'SENT TO NO-DISPLAY STORES', what: 'Anything the run sent to stores with no display (should be 0)', algo: `Σ ${SENT1} of rows with MJ_DISP_Q ≤ 0`, src: '{LISTING}.ALLOC_QTY, HOLD_QTY' },
  STORES: { label: 'STORES LISTED', what: `Listed stores — ${LISTED}`, algo: 'COUNT of rows with MJ_DISP_Q > 0 (= STORES IN RUN − NO DISPLAY)', src: '{LISTING}.MJ_DISP_Q' },
  REQ_STORES: { label: 'STORES WITH NEED', what: 'Listed stores with requirement', algo: `COUNT of listed rows with ${REQ1} > 0`, src: '{LISTING}.OPT_REQ_ROD / OPT_REQ' },
  NO_REQ_STORES: { label: 'STORES NO NEED', what: 'Listed stores with no requirement (store stock covers the target)', algo: 'STORES LISTED − STORES WITH NEED', src: '{LISTING}' },
  SENT_STORES: { label: 'STORES SENT', what: 'Listed stores that got something', algo: `COUNT of listed rows with ${SENT1} > 0`, src: '{LISTING}.ALLOC_QTY, HOLD_QTY' },
  LEFT_STORES: { label: 'STORES STILL SHORT', what: 'Listed stores with requirement left after the run', algo: 'COUNT of listed rows with requirement > sent', src: '{LISTING}' },
  NONE_STORES: { label: 'STORES GOT NOTHING', what: 'Listed stores with requirement that got nothing', algo: 'COUNT of listed rows with requirement > 0 and sent = 0', src: '{LISTING}' },
  IN_ALLOC: { label: 'STORES IN ALLOCATOR', what: 'Listed stores where the option reached the allocator', algo: 'COUNT of listed rows with LISTED_FLAG = 1 and ELIG_FLAG = 1', src: '{LISTING}.LISTED_FLAG, ELIG_FLAG' },
  ST_STK_STORES: { label: 'LISTED STORES WITH STOCK', what: 'Listed stores holding stock of the option', algo: 'COUNT of listed rows with STK_TTL > 0', src: '{LISTING}.STK_TTL' },
  ST_STK: { label: 'STOCK AT LISTED STORES', what: 'Store stock of the option at the listed stores, at the run', algo: 'Σ STK_TTL of listed rows', src: '{LISTING}.STK_TTL' },
  MSA_RUN: { label: 'RDC AT RUN (LISTING)', what: 'Free RDC stock of the option the run’s listing carried — equals FREE of the run in an All-RDC run',
    algo: 'All-RDC run (pooled): MAX(MSA_FNL_Q) over its rows (every row carries the national pool); Own / Cross run: Σ per RDC of MAX(MSA_FNL_Q)', src: '{LISTING}.MSA_FNL_Q' },
  REQ: { label: 'REQUIREMENT', what: 'Requirement of the listed stores', algo: `Σ ${REQ1} over listed stores`, src: '{LISTING}.OPT_REQ_ROD / OPT_REQ' },
  SENT: { label: 'SENT', what: 'Sent in the run to the listed stores', algo: `Σ ${SENT1} over listed stores (= Σ SHIP_QTY + HOLD_QTY of the option’s allocator rows)`, src: '{LISTING}.ALLOC_QTY, HOLD_QTY' },
  REQ_LEFT: { label: 'REQ LEFT (NOT SENT)', what: 'Requirement still not dispatched', algo: 'Σ MAX(requirement − sent, 0) over listed stores', src: '{LISTING}' },
  MSA_LEFT: { label: 'LEFT AT RUN END', what: 'Free RDC stock of the option the run left', algo: 'RDC AT RUN − everything the run sent (listed and no-display stores). Not the listing’s MSA_FNL_Q_REM, which is not kept up to date with every store’s draw (the allocator rows’ MIN(FNL_Q_REM) per variant agrees with this)', src: '{LISTING}.MSA_FNL_Q, ALLOC_QTY, HOLD_QTY' },
  VAR_RUN: { label: 'SIZES AT RUN', what: 'Sizes with stock / sizes, as the listing saw them', algo: 'MAX(VAR_FNL_COUNT) / MAX(VAR_COUNT)', src: '{LISTING}.VAR_FNL_COUNT, VAR_COUNT' },
  ...Object.fromEntries(Object.entries(OS_WHAT).map(([k, w]) => [`OS_${k}`, { label: k, what: w, algo: `COUNT of listed rows with OPT_STATUS = '${k}' — ${OS_STAMPED}`,
    src: '{LISTING}.OPT_STATUS, else OPT_TYPE, ALLOC_QTY, STK_TTL, ACS_D' }])),
  OS_TOTAL: { label: 'TOTAL', what: 'Listed stores (every status)', algo: 'Σ of the statuses = STORES LISTED', src: '{LISTING}.OPT_STATUS, else OPT_TYPE, ALLOC_QTY, STK_TTL, ACS_D' },
  ...Object.fromEntries(Object.entries(OT_WHAT).map(([k, w]) => [`OT_${k}`, { label: k, what: w, algo: `COUNT of listed rows with OPT_TYPE = '${k}'`, src: '{LISTING}.OPT_TYPE' }])),
  OT_TOTAL: { label: 'TOTAL', what: 'Listed stores (every type)', algo: 'Σ of the types = STORES LISTED', src: '{LISTING}.OPT_TYPE' },
  SS_OLD: { label: 'OLD', what: 'Listed stores whose store status at the run is OLD (running store)', algo: "COUNT of listed rows with ST_STATUS = 'OLD'", src: '{LISTING}.ST_STATUS' },
  SS_NEW: { label: 'NEW', what: 'Listed stores whose store status at the run is NEW', algo: "COUNT of listed rows with ST_STATUS = 'NEW'", src: '{LISTING}.ST_STATUS' },
  SS_UPC: { label: 'UPC', what: 'Listed stores whose store status at the run is UPC (upcoming store)', algo: "COUNT of listed rows with ST_STATUS = 'UPC'", src: '{LISTING}.ST_STATUS' },
  SS_OTHER: { label: 'OTHER / BLANK', what: 'Listed stores with a blank or any other store status', algo: 'STORES LISTED − OLD − NEW − UPC', src: '{LISTING}.ST_STATUS' },
  SS_TOTAL: { label: 'TOTAL', what: 'Listed stores (every store status)', algo: 'Σ of the statuses = STORES LISTED', src: '{LISTING}.ST_STATUS' },
  MRP: { label: 'MRP', what: 'MRP', algo: 'MAX(MRP)', src: '{STOCK}.MRP' },
  RNG_SEG: { label: 'RNG_SEG', what: 'Price range segment', algo: 'MAX(RNG_SEG)', src: '{STOCK}.RNG_SEG' },
  FAB: { label: 'FAB', what: 'Fabric', algo: 'MAX(FAB)', src: '{STOCK}.FAB' },
  VENDOR: { label: 'VENDOR', what: 'Vendor name', algo: 'MAX(M_VND_NM)', src: '{STOCK}.M_VND_NM' },
  SSN: { label: 'SSN', what: 'Season', algo: 'MAX(SSN)', src: '{STOCK}.SSN' },
  SEG: { label: 'SEG', what: 'Segment', algo: 'MAX(SEG) of the option, else of its MAJ_CAT, else the listing’s', src: '{STOCK}.SEG / {LISTING}.SEG' },
  DIV: { label: 'DIV', what: 'Division', algo: 'MAX(DIV) of the option, else of its MAJ_CAT', src: '{STOCK}.DIV' },
  SUB_DIV: { label: 'SUB_DIV', what: 'Sub-division', algo: 'MAX(SUB_DIV) of the option, else of its MAJ_CAT', src: '{STOCK}.SUB_DIV' },
}
export const OPTION_GROUP = {
  GEN_ART_NUMBER: 'OPT', CLR: 'OPT', DESC: 'OPT', STATUS: 'RESULT', WHY: 'RESULT',
  SIZE_SET: 'STOCK', SZ: 'STOCK', SZ_FREE: 'STOCK', SZ_FREE_CONT: 'STOCK', SZ_MISS_CONT: 'STOCK', SZ_MISSING: 'STOCK', SZ_OFF_PLAN: 'STOCK', STK: 'STOCK', PEND: 'STOCK', PEND_NO_STK: 'STOCK', HOLD: 'STOCK', FREE: 'STOCK', ALC_Q: 'STOCK', FREE_AFT: 'STOCK',
  RUN_STORES: 'STORES', NO_DISP_STORES: 'STORES', NO_DISP_STK_STORES: 'STORES', NO_DISP_STK: 'STORES', NO_DISP_SENT: 'STORES',
  STORES: 'STORES', REQ_STORES: 'STORES', NO_REQ_STORES: 'STORES', SENT_STORES: 'STORES', LEFT_STORES: 'STORES', NONE_STORES: 'STORES',
  IN_ALLOC: 'STORES', ST_STK_STORES: 'STORES', ST_STK: 'STORES',
  MSA_RUN: 'QTY', REQ: 'QTY', SENT: 'QTY', REQ_LEFT: 'QTY', MSA_LEFT: 'QTY', VAR_RUN: 'QTY',
  MRP: 'ATTR', RNG_SEG: 'ATTR', FAB: 'ATTR', VENDOR: 'ATTR', SSN: 'ATTR', SEG: 'ATTR', DIV: 'ATTR', SUB_DIV: 'ATTR',
}

// ── By MAJ_CAT ──────────────────────────────────────────────────────────────
export const MAJCAT_HELP = {
  MAJ_CAT: { label: 'MAJ_CAT', what: 'Category', algo: 'The options shown (after every filter), added up per MAJ_CAT', src: 'the Options rows' },
  OPTIONS: { label: 'OPTIONS', what: 'Options of the MAJ_CAT shown', algo: 'COUNT of option rows', src: 'the Options rows' },
  _STATUS: { label: '(dispatch columns)', what: 'Options by DISPATCH', algo: 'COUNT of options with that DISPATCH', src: 'Options.DISPATCH' },
  _SIZE: { label: '(size set columns)', what: 'Options by SIZE SET', algo: 'COUNT of options with that SIZE SET', src: 'Options.SIZE SET' },
  _SUM: { label: 'RDC STOCK, FREE, PENDING, PENDING NO STOCK, RDC AT RUN, STORE × OPTIONS, NO DISPLAY, REQUIREMENT, SENT, REQ LEFT, STILL SHORT, status columns', what: 'Totals of the options', algo: 'Σ of the same column over the MAJ_CAT’s options (store counts become store × option counts)', src: 'Options' },
  WHY: { label: 'MAIN REASON NOT SENT', what: 'The reason with the most requirement not sent over the MAJ_CAT’s options', algo: 'Σ QTY per reason over the options’ REASONS, largest first', src: 'Options.MAIN REASON (all reasons)' },
}

// ── Why not sent ────────────────────────────────────────────────────────────
export const REASON_HELP = {
  LABEL: { label: 'REASON', what: 'Why requirement was not sent (hover: rule and fix)', algo: 'The reason code in words (labels shared with MSA vs Alloc Review and Grid Stock Validation)', src: 'see MAIN REASON NOT SENT' },
  AREA: { label: 'AREA', what: 'What a planner acts on', algo: 'The code’s area: sizes, primary grid, secondary grid, warehouse stock, size not sent, category budget, setup, covered, other', src: 'msaAllocReviewReasons.js AREA_OF' },
  GRID: { label: 'GRID BEHIND', what: 'The grid the rule named', algo: 'From the code (e.g. SEC_CAP_PRE_MJ_M_YARN_02 → M_YARN_02; R06_PRI_100 → MERGE_RNG_SEG)', src: 'the code' },
  STAGE: { label: 'STAGE', what: 'Where it stopped', algo: 'Before allocation (listing gate) · In allocation (allocator code) · Last run (no rule / target met / no stock)', src: '{LISTING} / {ALLOC}' },
  QTY: { label: 'REQ NOT SENT', what: 'Requirement not sent because of it', algo: 'Σ (requirement − sent) of the listed store × options it holds back', src: '{LISTING}' },
  SHARE: { label: 'SHARE', what: 'Its part of all requirement not sent shown', algo: 'QTY ÷ Σ QTY', src: '' },
  STORES: { label: 'STORE × OPTIONS', what: 'Listed store × options held back by it', algo: 'COUNT', src: '{LISTING}' },
  OPTIONS: { label: 'OPTIONS', what: 'Options with at least one store held back by it', algo: 'COUNT of options', src: '' },
  MAIN: { label: 'MAIN REASON OF', what: 'Options for which it is the main reason', algo: 'COUNT of options with MAIN REASON = it', src: '' },
  MAJ_CATS: { label: 'MAJ_CATS', what: 'MAJ_CATs it touches', algo: 'COUNT(DISTINCT MAJ_CAT)', src: '' },
  CODE: { label: 'CODE', what: 'The code as written by the run', algo: 'Listing: ELIG_REASON / LISTED_REASON gates joined with +; allocator: first token of SKIP_REASON / ALLOC_REMARKS with its grid', src: '{LISTING} / {ALLOC}' },
}

// ── option window: Stores ───────────────────────────────────────────────────
export const STORE_HELP = {
  WERKS: { label: 'ST_CD', what: 'Store', algo: 'One row per store × option of the run', src: '{LISTING}.WERKS' },
  ST_NAME: { label: 'STORE', what: 'Store name', algo: 'ST_FULL_NM, else ST_NM (\'NA\' = blank)', src: 'vw_master_store' },
  RDC: { label: 'RDC', what: 'The store’s RDC', algo: '', src: '{LISTING}.RDC' },
  DISPLAY: { label: 'DISPLAY', what: 'Display planned for the MAJ_CAT at the store — a store without is not a listed store', algo: 'MJ_DISP_Q > 0 → planned', src: '{LISTING}.MJ_DISP_Q' },
  OPT_TYPE: { label: 'TYPE (BEFORE)', what: 'OPT_TYPE the run worked with', algo: Object.entries(OT_WHAT).map(([k, w]) => w).join(' · '), src: '{LISTING}.OPT_TYPE' },
  OPT_STATUS: { label: 'STATUS (AFTER)', what: `OPT_STATUS after allocation — ${OS_STAMPED}`, algo: Object.values(OS_WHAT).join(' · '),
    src: '{LISTING}.OPT_STATUS, else OPT_TYPE, ALLOC_QTY, STK_TTL, ACS_D' },
  ST_STATUS: { label: 'STORE STATUS', what: 'The store’s own status at the run: OLD (running) · NEW · UPC (upcoming) — the chips above filter by it',
    algo: 'ST_STATUS the listing carried from the store master (Master_ALC_INPUT_ST_MASTER) when the run built the store pool; upper case, blank = (blank)', src: '{LISTING}.ST_STATUS' },
  ST_STK: { label: 'STORE STOCK', what: 'Store stock of the option at the run', algo: 'STK_TTL', src: '{LISTING}.STK_TTL' },
  OPT_MBQ: { label: 'OPT MBQ', what: 'Option MBQ (one round)', algo: 'OPT_MBQ', src: '{LISTING}.OPT_MBQ' },
  I_ROD: { label: 'I_ROD', what: 'Allocation rounds', algo: 'I_ROD', src: '{LISTING}.I_ROD' },
  REQ: { label: 'REQUIREMENT', what: 'Requirement of the store', algo: REQ1, src: '{LISTING}.OPT_REQ_ROD / OPT_REQ' },
  SENT: { label: 'SENT', what: 'Sent in the run', algo: SENT1, src: '{LISTING}.ALLOC_QTY, HOLD_QTY' },
  REQ_LEFT: { label: 'REQ LEFT', what: 'Requirement not sent', algo: 'MAX(requirement − sent, 0)', src: '{LISTING}' },
  WHY: { label: 'WHY (NOT) SENT', what: 'Why the requirement left was not sent', algo: 'No requirement → No requirement — store holds it · all sent → Sent · else the first match as in MAIN REASON NOT SENT (hover: the allocator codes of its size rows)', src: '{LISTING} + {ALLOC}' },
  WHY_STAGE: { label: 'STAGE', what: 'Where it stopped', algo: 'Before allocation / In allocation / Last run', src: '' },
  ALLOC_STATUS: { label: 'ALLOC STATUS', what: 'The listing row’s allocation result', algo: 'ALLOC_STATUS', src: '{LISTING}.ALLOC_STATUS' },
  MSA_RUN: { label: 'RDC AT RUN', what: 'Free RDC stock of the option the run read', algo: 'MSA_FNL_Q', src: '{LISTING}.MSA_FNL_Q' },
  MSA_LEFT: { label: 'LISTING MSA LEFT', what: 'MSA_FNL_Q_REM as the listing row carries it (may lag the allocator — see Sizes › LEFT AT RUN END)', algo: 'MSA_FNL_Q_REM', src: '{LISTING}.MSA_FNL_Q_REM' },
  VAR: { label: 'SIZES AT RUN', what: 'Sizes with stock / sizes', algo: 'VAR_FNL_COUNT / VAR_COUNT', src: '{LISTING}' },
  ST_RANK: { label: 'STORE RANK', what: 'Store priority in the run', algo: 'ST_RANK', src: '{LISTING}.ST_RANK' },
  MJ_REQ_REM: { label: 'MJ REQ LEFT', what: 'The store’s MAJ_CAT requirement left after the run', algo: 'MJ_REQ_REM', src: '{LISTING}.MJ_REQ_REM' },
  ELIG_REASON: { label: 'ELIG_REASON', what: 'Eligibility check of the listing', algo: 'ELIG_REASON', src: '{LISTING}.ELIG_REASON' },
  LISTED_REASON: { label: 'LISTED_REASON', what: 'Listing gates that failed', algo: 'LISTED_REASON', src: '{LISTING}.LISTED_REASON' },
  REMARKS: { label: 'ALLOC REMARKS', what: 'What the allocator wrote on the option row, in words', algo: 'ALLOC_REMARKS', src: '{LISTING}.ALLOC_REMARKS' },
  ALLOC_RESULT: { label: 'RESULT', what: 'Sent in full / Sent in part / Not sent / Not needed / Not in this run', algo: 'Sent in full = the store got what it needs now (OPT_REQ) and no size it needed went empty; written after the run (Part 8.38)', src: '{LISTING}.ALLOC_RESULT' },
  ALLOC_NOTE: { label: 'NOTE', what: 'Why, in plain words, with the numbers; hover for every step', algo: 'The most important reason of the option line and its sizes: plan details missing > plan limit > type limit > budget > no room for a new article > close to target > sizes > category full / need met / no room in plan > half a pack > warehouse ran out > already has enough', src: '{LISTING}.ALLOC_WHY / ALLOC_NOTE / ALLOC_STEPS' },
}

// ── option window: Sizes (every store) and one store's sizes ────────────────
export const SIZE_HELP = {
  SZ: { label: 'SIZE', what: 'Size', algo: 'Every variant of the option: master + stock source + the run’s allocator rows, plus each planned size the option has no article in (VAR_ART blank)', src: 'vw_master_product.SZ / {STOCK}.SZ / {ALLOC}.SZ / Master_CONT_SZ (CO)' },
  PLAN: { label: 'CONT % PLAN', what: 'The size’s share in the MAJ_CAT’s size plan — every store: the company plan (CO); one store picked: that store’s own plan, as the allocator uses it — blank: not planned', algo: 'Every store: CONT of the CO row for the MAJ_CAT × size (CONT > 0). One store: its own Master_CONT_SZ rows when Σ CONT of its real sizes (A / NA left out) > 0 (a size missing = not planned), else the CO row — the allocator’s rule (CONT_SRC ST / CO); the column name says which', src: 'Master_CONT_SZ.CONT (ST_CD = CO, or the store)' },
  VAR_ART: { label: 'VAR_ART', what: 'Variant article', algo: '', src: 'vw_master_product.ARTICLE_NUMBER / {ALLOC}.VAR_ART' },
  STK: { label: 'RDC STOCK', what: 'RDC stock of the variant', algo: 'Σ STK_QTY over RDCs and types', src: '{STOCK}.STK_QTY (by ARTICLE_NUMBER)' },
  PEND: { label: 'PENDING', what: 'Pending allocation on the variant’s rows with stock', algo: 'Σ PEND_QTY over its MSA rows with STK_QTY > 0', src: '{STOCK}.PEND_QTY' },
  PEND_NO_STK: { label: 'PENDING, NO STOCK', what: 'Pending allocation on the variant’s rows with no stock (takes nothing off stock)', algo: 'Σ PEND_QTY over its MSA rows with STK_QTY ≤ 0 or blank', src: '{STOCK}.PEND_QTY, STK_QTY' },
  FREE: { label: 'FREE', what: 'Free stock (hover: per RDC)', algo: 'Σ FNL_Q > 0', src: '{STOCK}.FNL_Q' },
  POOL: { label: 'RDC AT RUN', what: 'Free RDC stock of the variant when the run started', algo: 'MAX(FNL_Q) over its allocator rows (every row carries the whole pool — counted once)', src: '{ALLOC}.FNL_Q' },
  END: { label: 'LEFT AT RUN END', what: 'What the run left of it', algo: 'MIN(FNL_Q_REM) over its allocator rows', src: '{ALLOC}.FNL_Q_REM' },
  STORES: { label: 'STORES SIZED', what: 'Stores the allocator made a row for', algo: 'COUNT(DISTINCT WERKS)', src: '{ALLOC}' },
  REQ_STORES: { label: 'STORES WITH REQ', what: 'Stores with size requirement', algo: 'COUNT of stores with SZ_REQ > 0', src: '{ALLOC}.SZ_REQ' },
  REQ: { label: 'SIZE REQ', what: 'Size requirement', algo: 'Σ SZ_REQ', src: '{ALLOC}.SZ_REQ' },
  SENT_STORES: { label: 'STORES SENT', what: 'Stores that got the size', algo: 'COUNT of stores with SHIP_QTY + HOLD_QTY > 0', src: '{ALLOC}' },
  SENT: { label: 'SENT', what: 'Sent', algo: 'Σ SHIP_QTY + HOLD_QTY', src: '{ALLOC}.SHIP_QTY, HOLD_QTY' },
  HELD_STORES: { label: 'STORES HELD BACK', what: 'Stores with size requirement not sent', algo: 'COUNT of stores with a row not ALLOCATED and SZ_REQ > SHIP_QTY', src: '{ALLOC}' },
  HELD: { label: 'NOT SENT', what: 'Size requirement not sent', algo: 'Σ (SZ_REQ − SHIP_QTY) on rows not ALLOCATED', src: '{ALLOC}.SZ_REQ, SHIP_QTY, ALLOC_STATUS' },
  CODE: { label: 'WHY', what: 'Reason for the size', algo: 'The SKIP_REASON with the most not sent; else Sent / No requirement / No allocator row for the store / Not in the run — stock now / No RDC stock in the size', src: '{ALLOC}.SKIP_REASON' },
  PAK_SZ: { label: 'PAK_SZ', what: 'Pack size', algo: '', src: 'vw_master_product.PAK_SZ / {ALLOC}.PAK_SZ' },
  CONT: { label: 'CONT %', what: 'Size share of the option at the store', algo: 'CONT × 100', src: '{ALLOC}.CONT' },
  SZ_MBQ: { label: 'SIZE MBQ', what: 'Size MBQ', algo: 'SZ_MBQ', src: '{ALLOC}.SZ_MBQ' },
  SZ_STK: { label: 'STORE STOCK', what: 'Store stock of the size', algo: 'SZ_STK', src: '{ALLOC}.SZ_STK' },
  SHIP: { label: 'SHIPPED', what: 'Shipped', algo: 'SHIP_QTY', src: '{ALLOC}.SHIP_QTY' },
  HOLD: { label: 'HELD', what: 'Held for the store', algo: 'HOLD_QTY', src: '{ALLOC}.HOLD_QTY' },
  STATUS: { label: 'ALLOC STATUS', what: 'Allocator result of the size row', algo: 'ALLOC_STATUS', src: '{ALLOC}.ALLOC_STATUS' },
  LEFT: { label: 'LEFT AFTER ITS TURN', what: 'Pool after this store drew', algo: 'FNL_Q_REM', src: '{ALLOC}.FNL_Q_REM' },
  ROUND: { label: 'ROUND', what: 'Allocation round', algo: 'ALLOC_ROUND', src: '{ALLOC}.ALLOC_ROUND' },
  SRC_RDC: { label: 'FROM RDC', what: 'RDC that ships it', algo: 'SRC_RDC', src: '{ALLOC}.SRC_RDC' },
  REMARK: { label: 'REMARK', what: 'Allocator remark in words', algo: 'ALLOC_REMARKS', src: '{ALLOC}.ALLOC_REMARKS' },
  ALLOC_RESULT: { label: 'RESULT', what: 'Sent in full / Sent in part / Not sent / Not needed for this size', algo: 'Against the size’s plan over all displays (I_ROD); written after the run (Part 8.38)', src: '{ALLOC}.ALLOC_RESULT' },
  ALLOC_NOTE: { label: 'NOTE', what: 'Why, in plain words, with the numbers; hover for every step', algo: 'The size’s reason (SKIP_REASON, else its own remark) in words', src: '{ALLOC}.ALLOC_WHY / ALLOC_NOTE / ALLOC_STEPS' },
}

export const HELP_TABLES = [
  { k: 'options', label: 'Options', help: OPTIONS_HELP },
  { k: 'majcat', label: 'By MAJ_CAT', help: MAJCAT_HELP },
  { k: 'reasons', label: 'Why not sent', help: REASON_HELP },
  { k: 'stores', label: 'Option › Stores', help: STORE_HELP },
  { k: 'sizes', label: 'Option › Sizes', help: SIZE_HELP },
]

/* {STOCK} / {LISTING} / {ALLOC} → the table the report read; its filter (the run) after the text */
export function fillSrc(text, sources) {
  const used = []
  const t = String(text || '').replace(/\{(STOCK|LISTING|ALLOC)\}/g, (m, k) => {
    const s = sources?.[k]
    if (!s) return k
    if (s.FILTER && !used.includes(s.FILTER)) used.push(s.FILTER)
    return s.TABLE
  })
  return used.length ? `${t} · where ${used.join(' / ')}` : t
}

/* a column's header tip: what · how · where */
export function tipOf(h, sources) {
  if (!h) return undefined
  return [h.what, h.algo ? `= ${h.algo}` : '', h.src ? `Source: ${fillSrc(h.src, sources)}` : ''].filter(Boolean).join('\n')
}

/* SQL that gives the figures of one option, to check them in SSMS */
export function optionSql(sources, o, rule) {
  if (!sources || !o) return []
  const g = /^\d+$/.test(String(o.GEN_ART_NUMBER)) ? o.GEN_ART_NUMBER : `'${o.GEN_ART_NUMBER}'`
  const opt = `MAJ_CAT = '${o.MAJ_CAT}' AND GEN_ART_NUMBER = ${g} AND CLR = '${o.CLR}'`
  const where = (s) => `WHERE ${[s?.FILTER, opt].filter(Boolean).join('\n  AND ')}`
  const req = 'CASE WHEN ISNULL(OPT_REQ_ROD, OPT_REQ) > 0 THEN ISNULL(OPT_REQ_ROD, OPT_REQ) ELSE 0 END'
  const sent = '(ISNULL(ALLOC_QTY, 0) + ISNULL(HOLD_QTY, 0))'
  const out = []
  if (sources.STOCK) {
    out.push({ title: 'RDC stock by RDC × size (RDC STOCK, PENDING on rows with stock, PENDING NO STOCK, HOLD, FREE, SIZES)', sql:
`SELECT RDC, ALLOC_TYPE, SZ, SUM(STK_QTY) AS STK,
       SUM(CASE WHEN STK_QTY > 0 THEN PEND_QTY ELSE 0 END) AS PEND,
       SUM(CASE WHEN STK_QTY > 0 THEN 0 ELSE PEND_QTY END) AS PEND_NO_STK, SUM(HOLD_QTY) AS HOLD,
       SUM(CASE WHEN FNL_Q > 0 THEN FNL_Q ELSE 0 END) AS FREE
FROM ${sources.STOCK.TABLE}
${where(sources.STOCK)}
GROUP BY RDC, ALLOC_TYPE, SZ ORDER BY SZ, RDC` })
  }
  out.push({ title: 'Company size plan of the MAJ_CAT (planned sizes = CONT > 0; SIZES = these + free sizes not in it)', sql:
`SELECT SZ, CONT
FROM Master_CONT_SZ
WHERE ST_CD = 'CO' AND MAJ_CAT = '${o.MAJ_CAT}' AND CONT > 0
ORDER BY SZ` })
  if (sources.LISTING) {
    out.push({ title: 'Stores of the run: listed (display planned) vs no display — LEFT AT RUN END = RDC_AT_RUN − SENT of both rows', sql:
`SELECT CASE WHEN ISNULL(MJ_DISP_Q, 0) > 0 THEN 'LISTED' ELSE 'NO DISPLAY' END AS STORE_KIND,
       COUNT(*) AS STORES, SUM(CASE WHEN x.REQ > 0 THEN 1 ELSE 0 END) AS STORES_WITH_NEED,
       SUM(x.REQ) AS REQUIREMENT, SUM(x.SENT) AS SENT,
       SUM(CASE WHEN x.REQ > x.SENT THEN x.REQ - x.SENT ELSE 0 END) AS REQ_LEFT,
       SUM(STK_TTL) AS STORE_STOCK, SUM(CASE WHEN STK_TTL > 0 THEN 1 ELSE 0 END) AS STORES_WITH_STOCK,
       MAX(MSA_FNL_Q) AS RDC_AT_RUN
FROM ${sources.LISTING.TABLE}
CROSS APPLY (SELECT ${req} AS REQ, ${sent} AS SENT) x
${where(sources.LISTING)}
GROUP BY CASE WHEN ISNULL(MJ_DISP_Q, 0) > 0 THEN 'LISTED' ELSE 'NO DISPLAY' END` })
    out.push({ title: `Listed stores by status after and type before allocation (status: the listing's stamp, else its rule — ${osRuleG(rule)})`, sql:
`SELECT s.OPT_STATUS_AFTER, OPT_TYPE, COUNT(*) AS STORES
FROM ${sources.LISTING.TABLE}
CROSS APPLY (SELECT ${osCaseSql(rule)} AS OPT_STATUS_AFTER) s
${where(sources.LISTING)}
  AND ISNULL(MJ_DISP_Q, 0) > 0
GROUP BY s.OPT_STATUS_AFTER, OPT_TYPE ORDER BY s.OPT_STATUS_AFTER, OPT_TYPE` })
    out.push({ title: 'Each store × option (why not sent: listing gate, remark)', sql:
`SELECT WERKS, RDC, MJ_DISP_Q, OPT_TYPE, s.OPT_STATUS_AFTER, STK_TTL, ACS_D, ALLOC_QTY, OPT_MBQ, I_ROD, ${req} AS REQUIREMENT, ${sent} AS SENT,
       LISTED_FLAG, ELIG_FLAG, ELIG_REASON, LISTED_REASON, ALLOC_STATUS, ALLOC_REMARKS
FROM ${sources.LISTING.TABLE}
CROSS APPLY (SELECT ${osCaseSql(rule)} AS OPT_STATUS_AFTER) s
${where(sources.LISTING)}
ORDER BY WERKS` })
  }
  if (sources.ALLOC) {
    out.push({ title: 'Allocator size rows (sizes, SKIP_REASON)', sql:
`SELECT WERKS, VAR_ART, SZ, CONT, SZ_MBQ, SZ_STK, SZ_REQ, SHIP_QTY, HOLD_QTY, ALLOC_STATUS, SKIP_REASON,
       FNL_Q, FNL_Q_REM, ALLOC_ROUND, ALLOC_REMARKS
FROM ${sources.ALLOC.TABLE}
${where(sources.ALLOC)}
ORDER BY WERKS, SZ` })
  }
  out.push({ title: 'Pending allocation open now (what live PENDING follows)', sql:
`SELECT SESSION_ID, COALESCE(NULLIF(SRC_RDC, ''), RDC) AS DISPATCH_RDC, SUM(ALLOC_QTY) AS ALLOC_QTY,
       SUM(DO_QTY) AS DO_QTY, SUM(PEND_QTY) AS PEND_QTY, MIN(APPROVED_AT) AS APPROVED_AT
FROM ARS_PEND_ALC
WHERE IS_CLOSED = 0 AND GEN_ART_NUMBER = N'${o.GEN_ART_NUMBER}' AND CLR = N'${o.CLR}'
GROUP BY SESSION_ID, COALESCE(NULLIF(SRC_RDC, ''), RDC) ORDER BY SESSION_ID` })
  return out
}
