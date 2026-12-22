/**
 * Why MSA was left while stores stayed short — plain-language meaning of the
 * reason codes the review shows (backend/app/services/msa_alloc_why.py).
 *
 *   ALLOC    SKIP_REASON of a size row the allocation engine skipped or only
 *            part-filled (rule_engine_per_opt / rule_engine_new). On a PARTIAL
 *            row a code means an earlier round shipped and that rule stopped
 *            a later one.
 *   LISTING  ELIG_REASON (ineligible) or the LISTED_REASON gate list (not
 *            listed) of a store × option that never reached the engine.
 *
 * Read from the engine and listing code on 2026-10-26. Codes marked "(old
 * engine)" only appear on sessions run by the previous sequential engine.
 * Every code the per-OPT finalise writes (services/alloc_skip_reason.py) must
 * have an entry here and in AREA_OF — tests/test_alloc_skip_reason_labels.py.
 */

export const STAGE_LABEL = {
  LISTING: 'Before allocation',
  ALLOC: 'In allocation',
  RDC: 'RDC',
  MJ_LISTING: 'Before allocation',
  MJ_ALLOC: 'In allocation',
  MJ_NONE: 'No option',
  NONE: 'No option',
}
export const STAGE_TIP = {
  LISTING: 'Options with MSA and store requirement that never reached the allocator: a listing gate (LISTED_REASON) or an eligibility check (ELIG_REASON) kept them out.',
  ALLOC: 'Size rows of listed options the allocator skipped or only part-filled (SKIP_REASON).',
}

export const WHY_REASONS = {
  // ── In allocation (SKIP_REASON) ──
  R07_SIZE_RATIO_LIVE: { label: 'Too few sizes left in warehouse', why: 'New option (TBL) checked at its turn: after higher-ranked stores drew stock, fewer than Min sizes (min_size_count, default 3) still had warehouse stock or the share of sizes with stock was below Size Cov % (size_threshold, default 0.6), so the whole option was skipped.', fix: 'Lower Size Cov % / Min sizes for the run, or bring in stock for the missing sizes.' },
  R07_SIZE_CONT_LIVE: { label: 'Size CONT% below cap — not dispatched', why: 'New option (TBL) checked at its turn: the sizes still in the warehouse covered less than Size CONT % (size_cont_threshold) of the store\'s whole size plan for the MAJ_CAT (CO\'s when the store has none). Sizes that never reached the warehouse, or that the article is not made in, count as missing; size A / NA is a full option. The whole option was skipped and its stock left for the next store.', fix: 'Bring in the missing sizes (the remark lists never_in_wh and ran_out), fix the store\'s size plan in CONT% Plan if it is wrong, or lower Size CONT % for the run.' },
  TBL_MJ_REQ_GATE_FAIL: { label: 'Category budget too small for new option', why: 'A new (TBL) option is introduced only if the store\'s remaining MAJ_CAT requirement (MJ_REQ_REM, after earlier shipments this run) × TBL MJ_REQ cap % (tbl_mj_req_cap_pct, default 100) is at least half the option\'s full target (0.5 × OPT_MBQ). It was smaller. When the run\'s MJ need check is on the option\'s need (mj_need_basis = OPT_NEED, remark starts need=N), the bar is half that need instead (0.5 × need: what the option would ship this round, all sizes, hold buffer left out).', fix: 'Raise MJ growth % (mj_req_growth_pct) or TBL MJ_REQ cap %; RL/TBC refills at the store used the category budget first.' },
  SKIP_PRI_BROKEN: { label: 'Primary grid no longer needs stock', why: 'pri=N is the % of primary grids (whole MAJ_CAT and the merged price range MJ_MERGE_RNG_SEG) that still have at least half a display (0.5 × ACS_D) of requirement left after earlier shipments. When the run\'s MJ need check is on the option\'s need (mj_need_basis = OPT_NEED), the whole-MAJ_CAT grid needs half of the option\'s need instead; the price range grid stays on half a display (the remark does not say which basis ran; the run\'s settings do). It must be 100: always for TBL, for RL/TBC only when the PRI_CT gate (pri_ct_check_rl / pri_ct_check_tbc) is on.', fix: 'Raise MJ growth % or review the primary grid budget for that range segment; for RL/TBC, switch the PRI_CT gate off.' },
  SKIP_MJ_EXHAUSTED: { label: 'Category requirement already filled', why: 'After an allocation round the store\'s remaining MAJ_CAT requirement (MJ_REQ_REM) reached 0, so the remaining I_ROD rounds of this option were cancelled. Earlier rounds may have shipped.', fix: 'Raise MJ growth % if the store should carry more depth than its MAJ_CAT budget.' },
  SKIP_STORE_BROKEN: { label: 'Store category nearly full', why: 'The store\'s remaining MAJ_CAT requirement dropped below half a display (MJ_REQ_REM < 0.5 × ACS_D) — or, when the run\'s MJ need check is on the option\'s need (mj_need_basis = OPT_NEED, remark SKIP_STORE_BROKEN(mj_rem=x,need=n)), below half the option\'s need (MJ_REQ_REM < 0.5 × need) — so this option and later option types (TBC, TBL) at the store were skipped.', fix: 'Raise MJ growth %; otherwise the store is effectively full for this MAJ_CAT.' },
  SKIP_MSA_EXHAUSTED: { label: 'Option warehouse stock used up', why: 'After a round, the warehouse quantity of this option tracked for the store (MSA_FNL_Q_REM) reached 0, so its later I_ROD rounds were cancelled.', fix: 'More warehouse stock for the option is needed; check pending and hold deductions in MSA.' },
  REVALIDATION_SKIP: { label: 'Stopped on mid-run recheck', why: 'A between-round recheck (warehouse stock, MAJ_CAT requirement or primary coverage) stopped the option, with no specific trigger note on the size row.', fix: 'Read ALLOC_REMARKS on the option\'s listing row for the trigger value.' },
  SZ_NOT_IN_PLAN: { label: 'Size not in the store\'s plan — not dispatched', why: 'The size has 0% in the size plan this store uses (its own plan, or CO\'s when it has none), so its target is 0 and the allocator never sends it, even with warehouse stock.', fix: 'Add the size to the store\'s plan in CONT% Plan if it should sell there, move the stock onto a planned size with a size swap, or list the variant on Master › Size A Articles to ship it as a full option.' },
  ALREADY_STOCKED: { label: 'Store already has enough', why: 'Store stock of this size already meets its full target over all I_ROD rounds (I_ROD × SZ_MBQ; TBL: SZ_MBQ_WH + (I_ROD−1) × SZ_MBQ), or the size has no share in the store size curve (CONT = 0). With a requirement left it usually means I_ROD = 0, so the row never entered a round.', fix: 'Check the size curve (Master_CONT_SZ) and I_ROD for the store.' },
  NO_POOL_MSA: { label: 'Warehouse size ran out', why: 'The store needed this size and no rule blocked it, but nothing shipped: the size\'s stock was used up by higher-ranked stores first (remark POOL_EMPTY), or none was left. Older runs, before the allocator wrote SZ_SHARE_ROUNDED / PAK_SZ_GATE / SZ_NOT_DRAWN, used this code for every size left at 0, including a need under half a pack (remark PAK_SZ_GATE); rows of those runs left out although stock was there are shown apart as "Size not sent though stock was there".', fix: 'Check ALLOC_REMARKS; add stock or raise store priority (MANUAL_ST_PRIORITY). On older runs also review PAK_SZ.' },
  NO_POOL_MSA_UNSENT: { label: 'Size not sent though stock was there', why: 'Older runs only: the allocator wrote NO_POOL_MSA ("warehouse ran out") on this size, but the row never entered an allocation round (ALLOC_ROUND 0), its pool still had stock (FNL_Q_REM > 0) and it has no POOL_EMPTY remark — the warehouse had not run out. Mostly a small size whose share of the option rounded to 0, so the allocator never asked the warehouse for it although the listing gave it 1 piece (MW_TEES_FS 1111124834 DP_BLK at HD22: 3XL 16 × 0.029 = 0.46 → 0, 427 in stock). Split out by the review; newer runs write SZ_SHARE_ROUNDED (or PAK_SZ_GATE / SZ_NOT_DRAWN) themselves.', fix: 'Send the size by hand where stores need it. The allocator\'s size floor gives every size with a share at least 1 piece.' },
  SZ_SHARE_ROUNDED: { label: 'Size share rounded away', why: 'The allocator targets each size at its share of the option, ROUND(I_ROD × OPT_MBQ × CONT) (with the size floor, never below SZ_MBQ). Store stock already covered that target, so the size never asked the warehouse, although the listing\'s own target (I_ROD × SZ_MBQ) was higher. No rule and no stock shortage held it back. Without the size floor a small share rounds to 0 even with no store stock (MW_TEES_FS 1111124834 DP_BLK at HD22: 3XL 16 × 0.029 = 0.46 → 0, 427 in stock).', fix: 'Send the size by hand if the store needs it; a higher OPT_MBQ (ACS_D, sale rate, I_ROD) gives small sizes a bigger share.' },
  PAK_SZ_GATE: { label: 'Need under half a pack', why: 'The size\'s need was less than half its pack size (PAK_SZ), so it rounded down to 0 packs and nothing shipped, with warehouse stock still there (remark PAK_SZ_GATE(req=…, pak=…)).', fix: 'Review PAK_SZ for the article, or send loose pieces by hand.' },
  PAK_SZ_BELOW_HALF: { label: 'Need under half a pack (old engine)', why: 'Old engine only: the post-allocation pack rounding cut the size to 0 because its quantity was under half a pack (PAK_SZ).', fix: 'Review PAK_SZ for the article.' },
  SZ_NOT_DRAWN: { label: 'Stock left, size not drawn', why: 'Nothing shipped although the size still had warehouse stock after this option\'s turn (FNL_Q_REM > 0), and no known cause applies: no rule blocked it, store stock did not cover its target, the pool was not empty and no pack gate fired. A correct run has none of these; each one is an allocator gap.', fix: 'Report the store × option × size with the session ID to the ARS team; send the size by hand if the store needs it.' },
  NO_REQ: { label: 'No size requirement', why: 'Old label for a size with no requirement; the current engine assigns ALREADY_STOCKED instead.', fix: 'Treat as ALREADY_STOCKED.' },
  SEC_CAP_PRE: { label: 'Secondary grid cap reached', why: 'For the grid in the code (e.g. RNG_SEG price tier, FIT, M_YARN_02 yarn) at this store × MAJ_CAT × attribute value, stock + shipped this run + this option would exceed MBQ_ORIG × sec_cap_pct (130% unless set in Grid Builder, or the growth-matrix %) by more than half the option quantity. Only grids with sec_cap_applicable = 1, while apply_sec_cap_in_normal is on.', fix: 'Raise that grid\'s sec_cap_pct or untick sec_cap_applicable in Grid Builder, or check the grid MBQ for that value.' },
  PRIMARY_CAP_PRE: { label: 'Primary grid cap reached', why: 'Same fence on a primary grid (MJ = whole MAJ_CAT, MJ_MERGE_RNG_SEG = merged price range): stock + shipped this run + this option would exceed MBQ_ORIG × cap by more than half the option quantity. The cap is the grid\'s sec_cap_pct, else the run\'s MJ growth %.', fix: 'Raise MJ growth % for the run (or the grid\'s sec_cap_pct); review the primary grid budget for that segment.' },
  SEC_CAP_MBQ_ZERO: { label: 'Grid budget is zero', why: 'The grid named has MBQ_ORIG = 0 for this store × MAJ_CAT × attribute value (no display or sale budget for that segment). A zero budget hard-blocks any dispatch into it.', fix: 'Check the grid build for that segment (DISP_Q, CONT, sales); if it should get stock, fix the grid data or untick sec_cap_applicable.' },
  SEC_CAP_GRID_NULL: { label: 'Option attribute missing', why: 'The option has no value (blank, NA or NONE) for the attribute the grid named is keyed on (e.g. M_YARN_02, FIT), so its cap cannot be checked and dispatch is hard-blocked.', fix: 'Fill that attribute for the article in the product master (vw_master_product) and rerun.' },
  SEC_CAP_NULL: { label: 'Grid row missing', why: 'The grid named has no budget row (MBQ_ORIG is NULL) for this store × MAJ_CAT × attribute value, which hard-blocks dispatch.', fix: 'Check that the grid was built for this store and attribute value.' },
  MBQ_CAP: { label: 'Store category budget used up', why: 'RL/TBC refill: the option\'s total need (pack-rounded, all sizes) exceeded the store\'s remaining budget = MJ_REQ_REM + (MBQ cap % − 100)% × MJ_MBQ_ORIG, and that budget was 0 or covered less than half the need. Refills ship complete or not at all. Settings rl_mbq_cap_pct / tbc_mbq_cap_pct.', fix: 'Raise RL/TBC MBQ cap % above 100 or MJ growth %; higher-priority options at the store took the budget first.' },
  MBQ_CAP_TBL: { label: 'New option exceeds category need', why: 'The new option would ship more than the store\'s remaining MAJ_CAT requirement (MJ_REQ_REM) by over half its own quantity. One boundary option per store may overshoot; later ones are skipped.', fix: 'Raise MJ growth % (mj_req_growth_pct) to create category headroom.' },
  MJ_REQ_CAP: { label: 'Category requirement cap (old engine)', why: 'Old engine only: total ship of that option type per store × MAJ_CAT was trimmed to MJ_REQ cap % × MJ_REQ, and this row was cut to zero.', fix: 'Raise the matching MJ_REQ cap % or MJ growth %.' },
  // ── Article / size ALLOC_REASON written by the plain-language step (alloc_notes.py, Part 8.38) ──
  SHIPPED_FULL: { label: 'Sent in full', why: 'The store got what it needs now (OPT_REQ) and no size it needed went empty (size line: its plan over all displays).', fix: '' },
  SHIPPED_PARTIAL: { label: 'Sent in part', why: 'Some pieces went, not all: the line\'s ALLOC_WHY / ALLOC_NOTE say what held the rest back.', fix: 'Read the NOTE (hover for every step).' },
  SIZES_NOT_IN_WH: { label: 'Some sizes not in warehouse', why: 'Every size the warehouse had got all it was planned; what the store still needs is in sizes the warehouse does not hold.', fix: 'Bring in the missing sizes.' },
  POOL_EMPTY: { label: 'Warehouse size ran out', why: 'The size\'s warehouse stock was all taken before this store\'s turn (remark POOL_EMPTY).', fix: 'Add stock or raise store priority (MANUAL_ST_PRIORITY).' },
  PAK_SZ_ROUND: { label: 'Rounded to whole packs', why: 'The size ships in whole packs; its need was rounded down to the nearest pack.', fix: 'Review PAK_SZ for the article.' },
  PAK_SZ_SHIP: { label: 'Rounded to whole packs', why: 'New option: the pieces to send were rounded to whole packs (down here).', fix: 'Review PAK_SZ for the article.' },
  NO_REASON: { label: 'Partly filled, no rule hit', why: 'Some pieces shipped, fewer than the full I_ROD target, and no rule fired: the RDC stock of the size ran short, the ship was rounded down to whole packs, a TBL hold was released, or a 1-piece rounding gap on multi-round options.', fix: 'Read ALLOC_REMARKS for the size; more RDC stock or a smaller pack resolves most cases.' },
  // ── Before allocation: ELIG_REASON (not eligible) ──
  NOT_LISTED: { label: 'Not listed for this store', why: 'The LISTING flag for this store × MAJ_CAT (ARS_CALC_ST_MAJ_CAT) or store × article (ARS_CALC_ST_ART) is not 1, so the option is excluded before allocation.', fix: 'Set LISTING = 1 for the store / MAJ_CAT or store / article if it should be replenished.' },
  NO_STOCK: { label: 'No warehouse stock', why: 'The option has no free MSA stock in the run\'s pool and RDC scope (MSA_FNL_Q = 0) and no prior-run hold.', fix: 'Check MSA for the option at this RDC and pool (FRESH vs GRT, pending and hold deductions).' },
  NO_DEMAND: { label: 'Store already covered', why: 'Store stock already covers the option target: requirement below 1 piece on the eligibility test (one round, OPT_REQ_WH, unless use_irod_eligibility is on), while the all-rounds requirement (OPT_REQ_ROD) is still above 0.', fix: 'Nothing to release unless ACS_D, sale rate, ALC_D or I_ROD are understated; check use_irod_eligibility.' },
  NO_DISPLAY: { label: 'No display space set', why: 'The store\'s display quantity for this MAJ_CAT is 0 or missing (MJ_DISP_Q ≤ 0), so the category has no fixture to fill.', fix: 'Maintain DISP_Q for the store × MAJ_CAT (ARS_CALC_ST_MAJ_CAT) and rebuild the grids.' },
  TBL_SIZE_LT_60: { label: 'Too few sizes for new option', why: 'New option (TBL) where the warehouse has stock in less than Stock % (stock_threshold_pct, default 60%) of its sizes (VAR_FNL_COUNT / VAR_COUNT) and in fewer than Min sizes (min_size_count, default 3).', fix: 'Wait for more sizes in the warehouse, or lower Stock % / Min sizes for the run.' },
  // ── Before allocation: LISTED_REASON gates (not listed; one per failed rule) ──
  R01_LISTING: { label: 'Not listed for this store', why: 'The LISTING flag for the store × MAJ_CAT or store × article is not 1.', fix: 'Set LISTING = 1 in ARS_CALC_ST_MAJ_CAT / ARS_CALC_ST_ART if it should be replenished.' },
  R02_NOT_MIX: { label: 'Mixed, nothing to send', why: 'The option is classified MIX: store stock is below the display threshold and there is no warehouse stock or hold, so it is never allocated.', fix: 'None; it becomes allocatable when MSA stock arrives.' },
  R04_MSA_POS: { label: 'No warehouse stock', why: 'MSA_FNL_Q ≤ 0 and no prior-run hold: nothing in the warehouse pool for the option.', fix: 'Check MSA for the option at this RDC and pool.' },
  R05_REQ_POS: { label: 'No requirement across rounds', why: 'OPT_REQ_ROD < 1: store stock already covers the full target over all I_ROD rounds.', fix: 'Nothing to release unless ACS_D, sale rate, ALC_D or I_ROD are understated.' },
  R06_PRI_100: { label: 'Primary grid already full', why: 'For new options (TBL), and for RL/TBC only when the PRI_CT gate is on, every primary grid at the store must still need stock (PRI_CT% = 100). At least one — the whole MAJ_CAT or the merged price range (MJ_MERGE_RNG_SEG) — has requirement 0.', fix: 'Raise MJ growth % or review that primary grid budget; for RL/TBC, switch the PRI_CT gate off.' },
  R07_VAR_RATIO_TBL: { label: 'Too few sizes in warehouse', why: 'New option (TBL) with warehouse stock in fewer than Size Cov % (size_threshold, 0.6) of its sizes and in fewer than Min sizes (min_size_count, 3).', fix: 'Wait for more sizes, or lower Size Cov % / Min sizes.' },
  R09_HEADROOM_TRIVIAL: { label: 'Category already near target', why: 'The store\'s MAJ_CAT target minus its MAJ_CAT stock (MJ_MBQ − MJ_STK_TTL, the same for RL, TBC and TBL, no MBQ cap % on top) is below half a display (0.5 × ACS_D), so there is no meaningful gap to fill. When the run\'s MJ need check is on the option\'s need (mj_need_basis = OPT_NEED), the bar is half the option\'s need (0.5 × OPT_REQ) instead.', fix: 'Raise MJ growth % if the store should take more of this MAJ_CAT.' },
  UNLISTED_NO_GATE: { label: 'Not listed, no gate recorded', why: 'The option was not listed for the store and the listing recorded no gate for it (LISTED_REASON empty).', fix: 'Check the listing run for this store × option.' },
}

const FAMILIES = [
  ['SEC_CAP_PRE_MJ_', 'SEC_CAP_PRE'],
  ['PRIMARY_CAP_PRE_MJ_', 'PRIMARY_CAP_PRE'],
  ['SEC_CAP_PRE_', 'SEC_CAP_PRE'],
  ['PRIMARY_CAP_PRE_', 'PRIMARY_CAP_PRE'],
]

/* One code (possibly "SEC_CAP_MBQ_ZERO M_YARN_02" or a family member like
   "SEC_CAP_PRE_MJ_RNG_SEG") → { label, why, fix, code }. */
function one(code) {
  const raw = String(code || '').trim()
  let [base, grid] = raw.split(' ')
  // BLOCKED_<code> (alloc_notes.py): the code that stopped it, e.g. BLOCKED_SKIP_STORE_BROKEN
  if (base && base.startsWith('BLOCKED_') && base !== 'BLOCKED_NO_REQ') {
    const r = one(base.slice(8) + (grid ? ` ${grid}` : ''))
    return { ...r, code: raw }
  }
  if (base === 'BLOCKED_NO_REQ') base = 'ALREADY_STOCKED'
  if (WHY_REASONS[base]) {
    const r = WHY_REASONS[base]
    return { ...r, label: grid ? `${r.label} · ${grid}` : r.label, code: raw }
  }
  for (const [pre, key] of FAMILIES) {
    if (base.startsWith(pre)) {
      const r = WHY_REASONS[key]
      return { ...r, label: `${r.label} · ${base.slice(pre.length)}`, code: raw }
    }
  }
  if (base.startsWith('MBQ_CAP')) return { ...WHY_REASONS.MBQ_CAP, label: `${WHY_REASONS.MBQ_CAP.label} · ${base.replace('MBQ_CAP_', '')}`, code: raw }
  if (base.endsWith('_MJ_REQ_CAP')) return { ...WHY_REASONS.MJ_REQ_CAP, code: raw }
  return { label: raw || 'No reason recorded', why: 'Code written by the engine without a description here; see SKIP_REASON / ALLOC_REMARKS on the rows.', fix: '', code: raw }
}

/* A reason as stored: one code, or a listing gate list "R06_PRI_100 + R09_HEADROOM_TRIVIAL". */
export function reasonInfo(reason) {
  const parts = String(reason || '').split(' + ').map(s => s.trim()).filter(Boolean)
  if (parts.length <= 1) return one(parts[0])
  const info = parts.map(one)
  return {
    code: reason,
    label: info.map(i => i.label).join(' + '),
    why: info.map(i => `${i.label}: ${i.why}`).join('\n'),
    fix: info.map(i => i.fix).filter(Boolean).join(' '),
  }
}

/* ─────────────────────────────────────────────────────────────────────────
   Areas — the reason codes grouped into what a planner acts on. The MJ view
   shares each short store's MAJ_CAT requirement left (MJ_REQ_REM) across the
   rules that held its options back (backend mj_attr_sql), so the areas of a
   MAJ_CAT add up to its requirement left.
───────────────────────────────────────────────────────────────────────── */
export const AREAS = [
  { k: 'SIZE', l: 'Not enough sizes', c: '#2a78d6',
    what: 'New options are sent only when the warehouse has enough of their sizes, by the run\'s one size check: CONT % (the sizes in stock cover Size CONT % of the store\'s size plan — the default) or Count (stock in Size Cov % of the sizes and Min sizes). These options had too little of their sizes.',
    act: 'Bring in the missing sizes, or lower the run\'s Size CONT % (Size Cov % / Min sizes when the run uses Count).' },
  { k: 'PRIMARY', l: 'Primary grid full (price range / MAJ_CAT)', c: '#eb6834',
    what: 'The store already holds what its plan allows for the option\'s merged price range (MERGE_RNG_SEG) or for the whole MAJ_CAT, so the allocator does not send more there — the stock is in a range these stores do not need.',
    act: 'Raise the plan (MBQ) of the range the stock is in or the run\'s MJ growth %, or move this stock to stores whose plan for that range is open.' },
  { k: 'SEC_GRID', l: 'Secondary grid cap', c: '#e87ba4',
    what: 'A secondary grid the allocator checks (price tier RNG_SEG, FIT, yarn M_YARN_02 …) was at its cap (plan × cap %) at the store, or had no plan for the option\'s value.',
    act: 'Raise that grid\'s cap % or plan in Grid Builder, or untick sec_cap_applicable.' },
  { k: 'STOCK', l: 'Warehouse ran out of the size', c: '#eda100',
    what: 'The store needed the size and no rule stopped it, but that size\'s stock was used up by higher-ranked stores first, or there was none.',
    act: 'Buy or move stock of those sizes; check store priority.' },
  { k: 'UNSENT', l: 'Size not sent though stock was there', c: '#e34948',
    what: 'The allocator never asked the warehouse for these sizes although it still had them. Usually a small size whose share of the option rounded to no more than store stock (SZ_SHARE_ROUNDED); SZ_NOT_DRAWN marks stock left with no known cause. Older runs labelled these "warehouse ran out" (NO_POOL_MSA) and the review splits them out.',
    act: 'Send the size by hand where stores need it; report SZ_NOT_DRAWN rows to the ARS team.' },
  { k: 'BUDGET', l: 'Store category budget used', c: '#6250d6',
    what: 'The store\'s MAJ_CAT budget for the run (requirement × cap %) was taken by other options first.',
    act: 'Raise MJ growth % or the RL / TBC MBQ cap %.' },
  { k: 'SETUP', l: 'Listing / master setup', c: '#1baf7a',
    what: 'Not listed for the store, no display quantity set, or an attribute the grids need is blank.',
    act: 'Set LISTING = 1, maintain DISP_Q, or fill the attribute in the product master.' },
  { k: 'NO_OPTION', l: 'No option with stock for the store', c: '#64748b',
    what: 'The store is short, but none of its options had warehouse stock and was held back — the stock left is in options this store is not listed for or did not ask for.',
    act: 'List the options that have stock in these stores, or buy what they need.' },
  { k: 'COVERED', l: 'Option already covered', c: '#9ca3af',
    what: 'The store already had enough of these options; its need sits in other options.',
    act: 'Nothing to ship for these options.' },
  { k: 'OTHER', l: 'Partly filled / other', c: '#cbd5e1',
    what: 'Shipped less than the full target with no rule hit: pack rounding (a need under half a pack ships nothing), a released hold, or a mid-run recheck.',
    act: 'Read ALLOC_REMARKS on the rows.' },
]
export const AREA_BY = Object.fromEntries(AREAS.map(a => [a.k, a]))

const AREA_OF = {
  R07_SIZE_RATIO_LIVE: 'SIZE', R07_SIZE_CONT_LIVE: 'SIZE', TBL_SIZE_LT_60: 'SIZE', R07_VAR_RATIO_TBL: 'SIZE',
  R06_PRI_100: 'PRIMARY', SKIP_PRI_BROKEN: 'PRIMARY',
  NO_POOL_MSA: 'STOCK', NO_STOCK: 'STOCK', R04_MSA_POS: 'STOCK', SKIP_MSA_EXHAUSTED: 'STOCK', R02_NOT_MIX: 'STOCK',
  R09_HEADROOM_TRIVIAL: 'BUDGET', SKIP_MJ_EXHAUSTED: 'BUDGET', SKIP_STORE_BROKEN: 'BUDGET',
  TBL_MJ_REQ_GATE_FAIL: 'BUDGET', MBQ_CAP: 'BUDGET', MBQ_CAP_TBL: 'BUDGET', MJ_REQ_CAP: 'BUDGET',
  NO_DISPLAY: 'SETUP', NOT_LISTED: 'SETUP', SZ_NOT_IN_PLAN: 'SETUP', R01_LISTING: 'SETUP', UNLISTED_NO_GATE: 'SETUP', SEC_CAP_GRID_NULL: 'SETUP',
  SEC_CAP_MBQ_ZERO: 'SEC_GRID', SEC_CAP_NULL: 'SEC_GRID',
  ALREADY_STOCKED: 'COVERED', NO_DEMAND: 'COVERED', R05_REQ_POS: 'COVERED', NO_REQ: 'COVERED',
  NO_OPTION_WITH_STOCK: 'NO_OPTION',
  NO_POOL_MSA_UNSENT: 'UNSENT', SZ_SHARE_ROUNDED: 'UNSENT', SZ_NOT_DRAWN: 'UNSENT',
  NO_REASON: 'OTHER', REVALIDATION_SKIP: 'OTHER', PAK_SZ_GATE: 'OTHER', PAK_SZ_BELOW_HALF: 'OTHER',
}
WHY_REASONS.NO_OPTION_WITH_STOCK = { label: 'No option with stock held back', why: AREAS[6].what, fix: AREAS[6].act }
const PRIMARY_GRIDS = new Set(['MJ', 'MERGE_RNG_SEG'])
// A multi-gate listing reason goes to the most basic of its areas.
const AREA_RANK = ['SETUP', 'STOCK', 'UNSENT', 'SIZE', 'PRIMARY', 'SEC_GRID', 'BUDGET', 'NO_OPTION', 'COVERED', 'OTHER']

function areaOne(code) {
  const [base, grid] = String(code || '').trim().split(' ')
  for (const [pre] of FAMILIES) {
    if (base.startsWith(pre)) {
      const g = base.slice(pre.length)
      return { k: pre.startsWith('PRIMARY') || PRIMARY_GRIDS.has(g) ? 'PRIMARY' : 'SEC_GRID', grid: g }
    }
  }
  // The store is still short on the whole MAJ_CAT, so the full primary grid is
  // the merged price range of the option.
  if (base === 'R06_PRI_100' || base === 'SKIP_PRI_BROKEN') return { k: 'PRIMARY', grid: 'MERGE_RNG_SEG' }
  if (AREA_OF[base]) {
    const k = AREA_OF[base] === 'SEC_GRID' && PRIMARY_GRIDS.has(grid) ? 'PRIMARY' : AREA_OF[base]
    return { k, grid: k === 'SEC_GRID' || k === 'PRIMARY' ? grid || null : null }
  }
  if (base.startsWith('MBQ_CAP') || base.endsWith('_MJ_REQ_CAP')) return { k: 'BUDGET', grid: null }
  return { k: 'OTHER', grid: null }
}

/* Reason as stored → { k: area key, grid: grid named by the rule or null }. */
export function areaOf(reason) {
  const parts = String(reason || '').split(' + ').map(s => s.trim()).filter(Boolean).map(areaOne)
  if (!parts.length) return { k: 'OTHER', grid: null }
  return parts.sort((a, b) => AREA_RANK.indexOf(a.k) - AREA_RANK.indexOf(b.k))[0]
}
