/**
 * MsaAllocReviewPage — Reports › MSA vs Alloc review.
 *
 * Review of one allocation batch: what the run had (DISP_Q, MBQ before/after
 * growth, opening store stock, opening requirement, run-time MSA) against what
 * it did (ship, hold, MSA left, requirement left, stores short), with a
 * PARAMETER bucket (MSA left ÷ requirement left, MJ basis).
 *
 * Layout (top → bottom):
 *   1. Header: batch picker, refresh, Excel export
 *   2. Build banner (generating / failed / no review). A run's review is
 *      generated automatically when it is approved; a batch without one
 *      (parked, approved before that, failed) has a Generate button
 *   3. Level: National | Store
 *   4. National: KPI cards and the PARAMETER chart + cards — every card and bar
 *      filters the tree — then the tree SEG › DIV › SUB_DIV › MAJ_CAT (MJ rows;
 *      group rows add up their MAJ_CATs, SHIP % and PARAMETER from the sums)
 *        → click a MAJ_CAT: its detail — "Stores" tab (stores → every MSA
 *          option of the MAJ_CAT, all RDCs, against the store), "Options" and
 *          "Sizes" tabs (the MAJ_CAT's MSA options / sizes over every RDC →
 *          stores) and one tab per grid of the run (values → stores → options)
 *      Store: store picker + every MAJ_CAT of that store, per grid
 *        → click a MAJ_CAT: opens its national detail with this store
 *   Hover a column name for its formula.
 *
 * URL state: ?batch=&level=&mc=&tab=&gv=&st=&grid=&werks= (shareable links).
 * Formulas: backend/app/services/msa_alloc_review.py.
 */
import { Fragment, useState, useEffect, useMemo, useCallback, useRef, createContext, useContext } from 'react'
import { createPortal } from 'react-dom'
import { useSearchParams, useNavigate } from 'react-router-dom'
import {
  Scale, RefreshCw, Loader2, Download, AlertTriangle, ChevronRight, ChevronDown,
  Store, Globe, X, Search, Filter, Info, BarChart3, Table2, ImageDown, ListTree, MousePointerClick, Columns3, GripVertical,
  ArrowLeft, HelpCircle, SlidersHorizontal, Warehouse, ArrowUp, ArrowDown, Maximize2, Minimize2, Play, ArrowLeftRight,
  PackageMinus, Square,
} from 'lucide-react'
import { ResponsiveContainer, BarChart, Bar, XAxis, YAxis, CartesianGrid, Tooltip, Cell, LabelList, PieChart, Pie } from 'recharts'
import toast from 'react-hot-toast'
import { msaAllocReviewAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import { fmtDateTime } from '@/utils/istTime'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import ScopeNote from '@/components/rls/ScopeNote'
import ColumnFilterPopover, { passColumn, filterActive, exportCsv, passRange, RangeOp } from '@/components/facons/ColumnFilter'
import { GhTable, GhFullHost, Num, globalDisplay, useGlobalDisplay, fnum } from '@/components/reports/GhTable'
import { HoverTable, FloatCard, HT, tipRows } from '@/components/reports/HoverTable'
import { ArticleImageButton } from '@/components/reports/ArticleImage'
import { reasonInfo, areaOf, AREA_BY, STAGE_LABEL, STAGE_TIP } from './msaAllocReviewReasons'

const MSA_REVIEW_PAGE = 'PAGE_MSA_ALLOC_REVIEW'   // Settings → Roles › Reports › MSA vs Alloc Review
const PB_ACTIVE = ['RUNNING', 'WAITING', 'STOPPING']   // pre-build states shown on the page
// pages that open this one with ?back=… and get a Back button (path prefix → its name)
const BACK_PAGES = [['/reports/grid-hierarchy', 'Grid Hierarchy'], ['/reports/upc-tracking', 'UPC Store Tracking']]
// every Excel / CSV / PNG download on the page needs Export
const useCanExport = () => { const can = useAuthStore(s => s.can); return can(MSA_REVIEW_PAGE, 'EXPORT') }

const fmt = (n) => (n == null || isNaN(n)) ? '—' : Number(n).toLocaleString('en-IN', { maximumFractionDigits: 0 })
const pct = (n) => (n == null || isNaN(n)) ? '—' : `${Number(n).toFixed(1)}%`
// Fill after the run, bottom-up: per store FILL_QTY = MIN(MAX(stock + shipped, 0), MBQ) (backend
// mar.store_fill); any total = Σ FILL_QTY ÷ Σ MBQ. A store below FILL_MIN is counted (mar.FILL_MIN).
const FILL_MIN = 80
const fillPctOf = (t) => (Number(t.MBQ) > 0 && t.FILL_QTY != null ? Number(t.FILL_QTY) / Number(t.MBQ) * 100 : null)
// Every quantity on the page: K from 1,000 up (31,699.7K, 1.5K), whole numbers
// below. Table cells carry the exact figure on hover.
// Display › Numbers set for all tables (GhTable) wins: full / k / L·Cr / Auto; unset = K as before
const kfmt = (n) => {
  if (n == null || n === '' || isNaN(n)) return '—'
  const v = Number(n)
  const g = globalDisplay().numbers
  if (g && g !== 'k') return fnum(v, g)
  if (Math.abs(v) < 1000) return Math.round(v).toLocaleString('en-IN')
  return `${(v / 1000).toLocaleString('en-IN', { maximumFractionDigits: 1 })}K`
}

const PARAM_ORDER = ['ZERO STOCK', 'STK <5%', 'STK <=10%', 'STK <=20%', 'STK <=50%', 'STK <=100%', 'EXCESS STK', 'NO REQ']
const PARAM_BOUNDS = [['STK <5%', 0.05, true], ['STK <=10%', 0.10], ['STK <=20%', 0.20], ['STK <=50%', 0.50], ['STK <=100%', 1.00]]
// Twin of parameter_of() in the service: group rows recompute it from their sums.
const parameterOf = (msa, req) => {
  const m = Number(msa || 0), q = Number(req || 0)
  if (q <= 0 && m <= 0) return 'NO REQ'
  if (m <= 0) return 'ZERO STOCK'
  if (q <= 0) return 'EXCESS STK'
  for (const [k, b, strict] of PARAM_BOUNDS) if (strict ? m < b * q : m <= b * q) return k
  return 'EXCESS STK'
}
// Requirement on the MAJ_CAT (MJ) basis: a MAJ_CAT row's own requirement left;
// a grid value's share of it (MJ_REQ_REM — each short store's MJ requirement
// left split over the grid's values). Rows built before the split fall back to
// their own REQ_REM.
const mjReqOf = (r) => Math.max(Number((r.MJ_REQ_REM ?? r.REQ_REM) || 0), 0)
const mjShortOf = (r) => Number((r.MJ_STORES_SHORT ?? r.STORES_SHORT) || 0)

const PARAM_STYLE = {
  'ZERO STOCK':  'bg-red-100 text-red-800',
  'STK <5%':     'bg-red-50 text-red-700',
  'STK <=10%':   'bg-amber-100 text-amber-800',
  'STK <=20%':   'bg-amber-50 text-amber-700',
  'STK <=50%':   'bg-gray-100 text-gray-700',
  'STK <=100%':  'bg-gray-100 text-gray-700',
  'EXCESS STK':  'bg-indigo-50 text-indigo-700',
  'NO REQ':      'bg-gray-50 text-gray-400',
}
const STATUS_STYLE = {
  'SHORT':           'bg-amber-50 text-amber-700',
  'NOTHING SHIPPED': 'bg-red-50 text-red-700',
  'MET':             'bg-emerald-50 text-emerald-700',
  'NO NEED':         'bg-gray-50 text-gray-500',
  'OVER PLAN':       'bg-orange-50 text-orange-700',
}
// the store's own status at the run (store master via the run's listing, user 2026-11-26: "add upc in store report")
const ST_STATUS_STYLE = { UPC: 'bg-amber-100 text-amber-800', NEW: 'bg-sky-50 text-sky-700', OLD: 'bg-gray-100 text-gray-600', OTHER: 'bg-gray-50 text-gray-400' }
const ST_STATUS_TIP = "The store's status at the run: OLD / NEW / UPC (store master ST_STATUS on the run's listing rows; anything else OTHER)."

// An MSA option at one store: what the allocator did there, else the listing gate.
const AT_STYLE = {
  'ALLOCATED':      'bg-emerald-50 text-emerald-700',
  'PARTIAL':        'bg-amber-50 text-amber-700',
  'SKIPPED':        'bg-orange-50 text-orange-800',
  'LISTED':         'bg-sky-50 text-sky-800',
  'NOT ELIGIBLE':   'bg-gray-100 text-gray-600',
  'NOT LISTED':     'bg-gray-100 text-gray-600',
  'NOT ON LISTING': 'bg-gray-50 text-gray-400',
}
const AT_ORDER = ['ALLOCATED', 'PARTIAL', 'SKIPPED', 'LISTED', 'NOT ELIGIBLE', 'NOT LISTED', 'NOT ON LISTING']
const SNAP_STYLE = {
  HISTORY: 'approved', PARKED: 'parked', REJECTED: 'rejected', NONE: 'snapshot purged',
}

/* Formula of every column, shown on hover. Store-grain figures are summed to
   the national / group rows unless the text says otherwise. */
const makeTips = (g, live = {}) => ({
  PROC_GRT: `Processed GRT stock in the warehouse = Σ STK_Q of SLOC V02_GRT (the GRT pool), every RDC.\nLive: the latest ET_MSA_STK load (${live.grt_date || 'its date'}), not as at the run.`,
  UNPROC_GRT: `Unprocessed GRT stock = Σ STK_Q of SLOC 0032, every RDC — not in MSA until it is processed.\nLive: the latest ET_MSA_STK load (${live.grt_date || 'its date'}).`,
  V01: `Stock in SLOC V01 = Σ STK_Q of SLOC V01, every RDC (ET_MSA_STK, the same table as PROC_GRT / UNPROC_GRT).
Live: the latest ET_MSA_STK load (${live.grt_date || 'its date'}), not as at the run.`,
  GRT_PEND: 'Open pending of GRT allocations, for information\n= Σ (ALLOC_QTY − DO_QTY) of the pending list (ARS_PEND_ALC) rows with ALLOC_TYPE GRT, not closed.\nLive: the pending list now.',
  PEND_ALL: `Every open pending allocation, FRESH + GRT, this run included\n= Σ (ALLOC_QTY − DO_QTY) of the pending list (ARS_PEND_ALC), not closed.\n${live.run_in_pending === false ? 'This run is not in the pending list yet (parked): its SHIP is added.' : 'This run\'s own open rows are in it (what is not dispatched yet).'}\nLive: the pending list now.`,
  TREE: 'SEG › DIV › SUB_DIV from vw_master_product (one per MAJ_CAT, MAX).\nGroup rows add up their MAJ_CATs; SHIP % and PARAMETER are worked out again from the group\'s sums.\nClick a MAJ_CAT to open its detail.',
  DRILL: 'One level at a time: SEG → DIV → SUB_DIV → MAJ_CAT. Rows above MAJ_CAT add up their MAJ_CATs; SHIP % and PARAMETER from the sums.\nClick a row to go one level down; the breadcrumb goes back up.\nMAJ_CAT (beside the breadcrumb) or a row\'s MAJ_CATs count skips straight to the MAJ_CATs, with their SEG / DIV / SUB_DIV.',
  MAJ_CAT: 'Major category.',
  GRID_VAL: 'Value of the grid\'s attribute on the run\'s listing (upper-cased, empty → (BLANK)).\nMSA articles that are not in the run\'s listing land in (NOT LISTED).',
  STATUS: 'The MAJ_CAT\'s allocation queue status in this run (ARS_ALLOC_MAJCAT_QUEUE).',
  STORES: 'Stores with a listing row for the MAJ_CAT (× value) in this run.\nNot added up on group / total rows: one store counts once per MAJ_CAT.',
  PLAN_STORES: 'Stores where the MAJ_CAT is planned: DISP_Q > 0 (a display quantity on the run\'s listing).\nGroup / total rows: store × MAJ_CAT pairs.\nHover: the stores by plan and where they stand after the run. Click: the MAJ_CAT with only those stores (a group row: its MAJ_CATs).',
  DISP_Q: 'Display quantity\n= ROUND(fixture display qty × CONT, 0) per store, from the run\'s listing.',
  MBQ_ORIG: 'Minimum buy quantity before growth (MBQ@100%)\n= ((SAL_PD × BGT_SL_GR_DGR) × ALC_D + DISP_Q × DISP_GR_DGR) × CONT, rounded\n0 when DISP_Q or CONT is 0.',
  MBQ: `MBQ after the run's growth\n= ROUND(MBQ@100% × ${g} ÷ 100, 0) per store.\nEqual to MBQ@100% when growth is 100%.`,
  OP_STK: 'Opening store stock at run start, raw (before excess is taken out).\nMJ: MJ_STK_TTL_ORIG · other grids: Σ option STK_TTL of the store × value.\nHover a value for the stock by SLOC; click it for every SLOC and the split by store.',
  REQ_ORIG: 'Requirement before growth (REQ@100%)\n= MAX(0, MBQ@100% − store stock) per store.\nMJ: MIN(MBQ − raw stock, MBQ − stock less excess).\nOther grids: MBQ − (stock − Σ ART_EXCESS).',
  REQ_OP: `Opening requirement: what the allocator started from\n= MAX(0, MBQ@${g}% − store stock) per store, same stock rule as REQ@100%.`,
  SHIP_RL: 'Shipped on RL options (already live at the store, refilled).',
  SHIP_TBC: 'Shipped on TBC options (some store stock, below the stock threshold, topped up).',
  SHIP_TBL: 'Shipped on TBL options (no store stock, new to the store, MSA available).',
  SHIP_QTY: 'Shipped now = Σ SHIP_QTY of the run\'s allocation rows (RL + TBC + TBL).',
  OVER_100: 'Shipped above 100 % of plan, bottom-up\n= Σ over every shipped size (store × size) MAX(SHIP − room, 0), room = MAX(SZ_MBQ − SZ_STK, 0): what the size could take before 100 % of its size plan; added up to the option, grid value, store and MAJ_CAT.\nWhy: Extra rounds (shipped in a 2nd or later round), Pack size (within one pack above the room), Other.\nHover: every grid — each splits the same total by its values — and a grid row opens its values. Click: the MAJ_CAT with only the stores that went over.',
  HOLD_QTY: 'Held at the warehouse for the store in this run = Σ HOLD_QTY (not shipped yet).',
  MSA_QTY: 'MSA the run saw = Σ FNL_Q of the run\'s MSA snapshot\nFNL_Q = MAX(RDC stock − pending allocation, 0).\nOther grids: mapped to the value through the run\'s listing (article → value); articles not listed land in (NOT LISTED).',
  MSA_REM: 'MSA left after the run\n= MSA_QTY − Σ POOL_CONSUMED of the run\'s allocation rows.\nHover a value for why it was not allocated against the requirement left; click it for the full analysis.',
  SHIP_PCT: 'SHIP ÷ MSA_QTY × 100: the share of the available MSA that was shipped.',
  FILL_PCT: `Fill after the run, bottom-up\n= Σ stores MIN(stock + shipped, MBQ) ÷ Σ MBQ × 100 (MBQ after the run's growth).\nEach store counts only up to its own MBQ: MBQ 100, stock 150 → 100 (the 50 above is not counted), so one store's surplus never fills another.\nRed: below ${FILL_MIN}%. — when there is no plan (MBQ 0).`,
  REM_OPTS_OK: "Options with MSA left after the run (MSA − pool used ≥ 1, every RDC): how many still pass the run's TBL size check on the sizes left / all of them (4/15).\n= CONT check: company plan CONT % of the sizes left ≥ the run's size CONT % (40 %); COUNT check: sizes left ÷ sizes ≥ the run's threshold.\nHover: stores by OPT_STATUS and every option — sizes left, the check, stores, what its stock could cover.",
  XS_STORES_100: 'Stores whose stock after the run (store stock + what this run sends) is above 100% of plan (MBQ@100%) in the MAJ_CAT — APP / GM.\nClick: the Excess / GRT view on this MAJ_CAT with those stores.',
  XS_QTY_100: 'Σ stock after the run above 100% of plan at those stores (whole pieces).',
  XS_STORES_X: 'Stores whose stock after the run is above display + X days of sale (X on the Excess / GRT view, default 45; sale/day = (MBQ@100% − DISP_Q) ÷ ALC_D).\nClick: the Excess / GRT view with those stores and their GRT qty.',
  XS_QTY_X: 'Σ stock after the run above display + X days at those stores — what they could send back (GRT) for short stores.',
  FILL_LOW: `Stores filled below ${FILL_MIN}% after the run (per store MIN(stock + shipped, MBQ) ÷ MBQ).\nMAJ_CAT rows — hover: its stores by fill band; click: the MAJ_CAT with only those stores. Group rows: store × MAJ_CAT pairs.\nStore rows: LOW when the store is below ${FILL_MIN}%; the total counts them (store view: the MAJ_CATs of the store below ${FILL_MIN}%).`,
  REQ_REM: 'Requirement still open after the run\n= MAX(REQ_OP − SHIP, 0) per store.\nFor MJ this is MJ_REQ_REM (after growth).',
  STORES_SHORT: 'Stores still short after the run (REQ_REM > 0).\nMAJ_CAT table — hover: the stores by plan and where they stand after the run; click: the MAJ_CAT with only its short stores.',
  MJ_REQ_REM: 'MAJ_CAT requirement still open after the run (MJ basis).\nMAJ_CAT rows: Σ the stores\' MJ_REQ_REM.\nGrid values: each short store\'s MJ_REQ_REM shared over the grid\'s values by the value\'s requirement left at the store (else REQ_OP, else evenly) — a grid\'s values add up to the MAJ_CAT\'s.',
  MJ_STORES_SHORT: 'Short stores (MJ_REQ_REM > 0) with a share in this value.',
  PARAMETER: 'MSA left ÷ requirement left, MJ basis\n= MSA_REM ÷ MJ_REQ_REM (a grid value: its MJ split)\n0 → ZERO STOCK · <5% · ≤10% · ≤20% · ≤50% · ≤100% · >100% → EXCESS STK\nNO REQ when both are 0 (nothing left, nothing needed).\n⚠ = MSA left > 50% of REQ_REM while stores are short (stock left that did not reach short stores). On group rows ⚠ n counts those MAJ_CATs.',
  REQ_MIX: 'This value\'s share of the MAJ_CAT\'s REQ_OP.',
  MSA_MIX: 'This value\'s share of the MAJ_CAT\'s MSA. Far from REQ MIX % = the MSA does not match the plan mix.',
  WERKS: 'Store code. The store icon opens the store view.',
  ST_NAME: 'Store name (vw_master_store).',
  RDC: 'Store\'s RDC in the run\'s listing.',
  CL_STK: 'Closing store stock = OP_STK + SHIP.',
  OPTS_LISTED: 'Options (article × colour) listed for the store in this run (LISTED_FLAG = 1).',
  OPTS_SHIPPED: 'Options with SHIP > 0.',
  STORE_STATUS: 'NO NEED: REQ_OP = 0 · MET: REQ_REM = 0\nSHORT: shipped, REQ_REM still > 0 · NOTHING SHIPPED: REQ_REM > 0 and nothing shipped.',
  GEN_ART_NUMBER: 'Generic article.',
  CLR: 'Colour code of the option.',
  OPT_TYPE: 'RL: live at the store · TBC: low stock, top up · TBL: no store stock, new · first match wins.',
  OPT_MBQ: 'Option MBQ = ROUND(ACS_D + daily sale rate × ALC_D, 0).\nTBL adds the hold buffer in OPT_MBQ_WH.',
  OPT_REQ: 'Option requirement, one round = MAX(0, OPT_MBQ − option store stock).',
  SZ_REQ: 'Σ over the option\'s size rows of MAX(SZ_MBQ − SZ_STK, 0), SZ_MBQ = ROUND(OPT_MBQ × CONT, 0), at least 1 when CONT > 0.\nCan exceed OPT_REQ: each size rounds on its own (at least 1), and before 2026-10-28 a size\'s CONT repeated on every variant article of that size (⚠ in VARIANTS) — now it is shared over them by warehouse stock.',
  MSA_FNL_Q: 'Σ FNL_Q (MSA) of the option\'s size rows at the RDC.',
  SIZES: 'Variant (size) rows of the option: shipped / total.\n⚠ = a size has more than one variant article, so its CONT is counted on each.',
  ALLOC_STATUS: 'ALLOCATED: every size allocated · PARTIAL: something shipped · else the rows\' status.',
  SKIP_REASON: 'Why the allocator skipped the option (first reason of its rows).',
})

// how far over the stores are (GET /excess, msa_alloc_excess.EXC_BANDS / X_BANDS): stores (_N) and pcs (_Q) per band
const XS_EB = ['P130', 'P150', 'P200', 'PMORE', 'NOPLAN']
const XS_XB = ['X2', 'X4', 'XMORE', 'NOSALE', 'NOPLAN']
const XS_BAND_KEYS = [...XS_EB.flatMap(b => [`EB_${b}_N`, `EB_${b}_Q`]), ...XS_XB.flatMap(b => [`XB_${b}_N`, `XB_${b}_Q`])]
const SUM_KEYS = ['PLAN_STORES', 'OVER_100', 'OVER_STORES', 'OVER_ROUNDS', 'OVER_PACK', 'OVER_OTHER', 'SIZES_OVER', 'PROC_GRT', 'UNPROC_GRT', 'V01', 'GRT_PEND', 'PEND_ALL', 'PEND_RUN', 'DISP_Q', 'MBQ_ORIG', 'MBQ', 'OP_STK', 'REQ_ORIG', 'REQ_OP', 'SHIP_RL', 'SHIP_TBC', 'SHIP_TBL',
  'SHIP_QTY', 'HOLD_QTY', 'POOL_USED', 'REQ_REM', 'OPTS_LISTED', 'OPTS_SHIPPED', 'STORES_SHORT', 'MSA_QTY',
  'MSA_REM', 'CL_STK', 'STOCK_LEFT_SHORT', 'FILL_QTY', 'FILL_LOW', 'FILL_LT50', 'FILL_LT80', 'FILL_LT100', 'FILL_FULL',
  'XS_STORES_100', 'XS_QTY_100', 'XS_STORES_X', 'XS_QTY_X', 'XS_RET', ...XS_BAND_KEYS,
  'REM_OPTS', 'REM_OPTS_OK', 'REM_LEFT_OK', 'REM_COVER_OK',
  'SZ_REQ', 'MSA_FNL_Q', 'MJ_REQ_REM', 'MJ_STORES_SHORT']
const sumOf = (rows, k) => rows.reduce((s, r) => s + Number(r[k] || 0), 0)
function aggregate(rows, extra = {}) {
  const t = { _group: true, _n: rows.length, _rows: rows, ...extra }
  SUM_KEYS.forEach(k => { t[k] = rows.reduce((s, r) => s + Number(r[k] || 0), 0) })
  t.SHIP_PCT = t.MSA_QTY > 0 ? t.SHIP_QTY / t.MSA_QTY * 100 : null
  t.FILL_PCT = fillPctOf(t)
  t.PARAMETER = parameterOf(t.MSA_REM, rows.reduce((s, r) => s + mjReqOf(r), 0))
  return t
}

function Chip({ text, map }) {
  if (!text) return <span className="text-gray-300">—</span>
  return <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${map[text] || 'bg-gray-100 text-gray-600'}`}>{text}</span>
}

/* Formula / rule card, fixed to the viewport so table overflow can't clip it — the same white table card
   as every other hover (user 2026-12-09: "hover should be looks like same msa rem opts"; GhTable's header
   tips look the same). `text` is a string ("what
= how
…" → rows, tipRows) or a table
   {head, num (right-aligned columns), rows, total, foot}. */
function FormulaTip({ label, text, rect }) {
  const tbl = text && typeof text === 'object' ? text : null
  const at = { x: rect.left, y: rect.bottom, top: rect.top }
  return (
    <FloatCard at={at} width={tbl ? Math.min(660, window.innerWidth - 16) : 380} className="p-2">
      {tbl
        ? <HoverTable title={label} head={tbl.head} rows={tbl.rows} foot={tbl.total || undefined}
                      align={tbl.head.map((_, j) => (tbl.num?.[j] ? 'right' : 'left'))} note={tbl.foot} />
        : <HoverTable title={label} rows={tipRows(text)} />}
    </FloatCard>
  )
}

function HoverTip({ label, tip, children, className = '' }) {
  const [rect, setRect] = useState(null)
  return (
    <span className={className}
          onMouseEnter={tip ? (e) => setRect(e.currentTarget.getBoundingClientRect()) : undefined}
          onMouseLeave={() => setRect(null)}>
      {children}
      {rect && createPortal(<FormulaTip label={label} text={tip} rect={rect} />, document.body)}
    </span>
  )
}

/* Min / max filter for a number column — same look and placement as the
   shared value filter (components/facons/ColumnFilter) used for text columns. */
function RangeFilterPopover({ label, value, onChange, onClose, pos }) {
  const v = value || {}
  // < ≤ > ≥ (Table Standard 5.5): the comparison is kept even before a figure is typed
  const put = (next) => onChange(next.min == null && next.max == null && !next.minOp && !next.maxOp ? null : next)
  const set = (k, raw) => put({ ...v, [k]: raw === '' ? undefined : Number(raw) })
  return (
    <>
      <div onClick={onClose} className="fixed inset-0 z-[65]" />
      <div className="fixed z-[66] w-56 bg-white border border-gray-200 rounded-lg shadow-xl p-2.5 text-left normal-case tracking-normal"
           style={{ left: Math.min(pos.x, window.innerWidth - 240), top: Math.min(pos.y + 4, window.innerHeight - 160) }}>
        <div className="flex items-center justify-between mb-2">
          <span className="text-[11px] font-semibold text-gray-600">Filter · {label}</span>
          <button onClick={onClose}><X className="w-3.5 h-3.5 text-gray-400" /></button>
        </div>
        <div className="flex items-center gap-1">
          <RangeOp side="min" value={v.minOp} onChange={op => put({ ...v, minOp: op })}
                   className="text-xs font-semibold text-indigo-700 border border-gray-200 rounded px-0.5 py-1 bg-white shrink-0" />
          <input type="number" autoFocus placeholder="from" value={v.min ?? ''} onChange={e => set('min', e.target.value)}
                 className="w-full min-w-0 text-xs border border-gray-200 rounded px-1.5 py-1" />
          <RangeOp side="max" value={v.maxOp} onChange={op => put({ ...v, maxOp: op })}
                   className="text-xs font-semibold text-indigo-700 border border-gray-200 rounded px-0.5 py-1 bg-white shrink-0" />
          <input type="number" placeholder="to" value={v.max ?? ''} onChange={e => set('max', e.target.value)}
                 className="w-full min-w-0 text-xs border border-gray-200 rounded px-1.5 py-1" />
        </div>
        <div className="flex justify-between mt-2">
          <button onClick={() => onChange(null)} className="text-[11px] text-gray-500 hover:text-gray-700">Reset column</button>
          <button onClick={onClose} className="text-[11px] font-semibold text-indigo-600 hover:text-indigo-700">Done</button>
        </div>
      </div>
    </>
  )
}

const rangeActive = (f) => !!f && (f.min != null || f.max != null)
const textOf = (r, c) => (r[c.k] == null ? '' : String(r[c.k]))

/* A filter on every column: text columns pick / search values (include or
   exclude), number columns take a min–max. */
function useTableFilters(rows, columns) {
  const [filters, setFilters] = useState({})
  const [pop, setPop] = useState(null)            // { k, x, y }
  const isOn = useCallback((c) => (c.num ? rangeActive(filters[c.k]) : filterActive(filters[c.k])), [filters])
  const activeCount = columns.filter(isOn).length
  const passes = useCallback((r, c) => {
    const f = filters[c.k]
    if (c.num) {
      return passRange(f, Number(r[c.k] ?? 0))
    }
    return passColumn(f, textOf(r, c))
  }, [filters])
  const filtered = useMemo(() => {
    const on = columns.filter(c => filters[c.k])
    if (!on.length) return rows
    return rows.filter(r => on.every(c => passes(r, c)))
  }, [rows, columns, filters, passes])
  const setFilter = (k, f) => setFilters(prev => {
    const next = { ...prev }
    if (f) next[k] = f
    else delete next[k]
    return next
  })
  const openPop = (e, k) => {
    e.stopPropagation()
    const rect = e.currentTarget.getBoundingClientRect()
    setPop(p => (p?.k === k ? null : { k, x: rect.left, y: rect.bottom }))
  }
  const popCol = pop && columns.find(c => c.k === pop.k)
  // cascading (Table Standard 5.7): the values of the rows every OTHER column filter leaves, with
  // their row counts; a value this filter ticked that the others took away stays (0) to untick
  const popData = useMemo(() => {
    if (!popCol || popCol.num) return null
    const others = columns.filter(c => c.k !== popCol.k && filters[c.k])
    const counts = new Map()
    for (const r of rows) {
      if (others.length && !others.every(c => passes(r, c))) continue
      const s = textOf(r, popCol)
      counts.set(s, (counts.get(s) || 0) + 1)
    }
    for (const s of filters[popCol.k]?.sel || []) if (!counts.has(s)) counts.set(s, 0)
    return { values: [...counts.keys()].sort((a, b) => a.localeCompare(b)), counts, narrowed: others.length > 0 }
  }, [popCol, rows, columns, filters, passes])
  const popover = popCol ? (popCol.num ? (
    <RangeFilterPopover label={popCol.l} value={filters[popCol.k]} pos={pop}
                        onChange={f => setFilter(popCol.k, f)} onClose={() => setPop(null)} />
  ) : (
    <ColumnFilterPopover label={popCol.l} values={popData?.values || []} counts={popData?.counts} narrowed={popData?.narrowed}
                         value={filters[popCol.k]} pos={pop}
                         onChange={f => setFilter(popCol.k, f)} onClose={() => setPop(null)} />
  )) : null
  return { filtered, activeCount, isOn, openPop, clear: () => setFilters({}), popover }
}

const sortNum = (v) => (v == null || v === '' || isNaN(v) ? -1e18 : Number(v))
function compareBy(sort, columns) {
  const c = sort?.k && columns.find(x => x.k === sort.k)
  if (!c) return null
  const get = c.sortVal || ((r) => r[c.k])
  const numeric = c.num || c.sortNum
  return (a, b) => {
    const d = numeric ? sortNum(get(a)) - sortNum(get(b)) : String(get(a) ?? '').localeCompare(String(get(b) ?? ''))
    return sort.dir === 'asc' ? d : -d
  }
}
const cellOf = (c, r) => (c.render ? c.render(r)
  : (c.num ? (c.pct ? pct(r[c.k]) : kfmt(r[c.k])) : (r[c.k] ?? '—')))
// Hover text of a cell: the exact number behind a K value, or a long text in full.
const titleOf = (c, r) => {
  if (c.why) return undefined
  const v = r[c.k]
  if (v == null) return undefined
  if (c.num) return !c.pct && Math.abs(Number(v)) >= 1000 ? fmt(v) : undefined
  return String(v).length > 24 ? String(v) : undefined
}
// Total / group rows show sums; columns with total:false (counts that don't add up) stay blank.
const aggCell = (c, r) => ((c.num && c.total !== false) || c.agg ? cellOf(c, r) : '')

// Header names may wrap at spaces and '›' (and after '_' in names longer than
// 8 letters), so a column is as wide as its numbers rather than its name (autofit).
const wrapLabel = (l) => {
  const t = String(l).replace(/›/g, '›\u200b')
  return t.length > 8 ? t.replace(/_/g, '_\u200b') : t
}

function TableHead({ columns, sort, onSort, isOn, openPop, stickyFirst, pick }) {
  return (
    <thead className="bg-gray-50 sticky top-0 z-20">
      <tr>{columns.map((c, i) => (
        <th key={c.k} data-k={c.k} {...(pick ? pick.dragProps(c, i) : {})} title={i > 0 && pick ? 'Drag onto another column to move it' : undefined}
            className={`px-2 py-1.5 text-[10px] uppercase tracking-wider text-gray-500 select-none bg-gray-50 align-bottom ${c.num ? 'text-right' : 'text-left'} ${stickyFirst && i === 0 ? 'sticky left-0 z-30' : 'relative'} ${i > 0 && pick ? 'cursor-grab' : ''} ${pick ? pick.dragCls(c) : ''}`}>
          <span className={`inline-flex items-end gap-1 ${c.num ? 'flex-row-reverse' : ''}`}>
            <button onClick={() => onSort(c.k)} className={`leading-tight hover:text-gray-900 ${c.num ? 'text-right' : 'text-left'}`}>
              <HoverTip label={c.l} tip={c.tip}
                        className={c.tip ? 'underline decoration-dotted decoration-gray-300 underline-offset-2' : ''}>
                {wrapLabel(c.l)}
              </HoverTip>
              <span className="text-[9px] text-gray-400 ml-0.5 whitespace-nowrap">{sort.k === c.k ? (sort.dir === 'asc' ? '▲' : '▼') : '↕'}</span>
            </button>
            <button onClick={(e) => openPop(e, c.k)} title={`Filter ${c.l}`}
                    className={`shrink-0 mb-px ${isOn(c) ? 'text-indigo-600' : 'text-gray-300 hover:text-gray-600'}`}>
              <Filter className="w-3 h-3" />
            </button>
          </span>
          {pick && (
            <span onMouseDown={(e) => pick.startResize(e, c.k)} onDoubleClick={(e) => { e.stopPropagation(); pick.autofitCol(c.k) }}
                  title="Drag to set this column's width · double-click to autofit it"
                  className="absolute top-0 right-0 h-full w-1.5 cursor-col-resize z-10 hover:bg-indigo-300" />
          )}
        </th>
      ))}</tr>
    </thead>
  )
}

/* Hide / show and reorder the columns of one table. The first column (the
   row's name) always shows and stays first. A column moves by dragging its
   header — or its row in the Columns menu — onto another column. Both choices
   are per-viewer conveniences kept in this browser, per table. */
const readStore = (k, fallback) => {
  try { return JSON.parse(localStorage.getItem(k) || 'null') ?? fallback } catch { return fallback }
}
const writeStore = (k, v) => {
  try { localStorage.setItem(k, JSON.stringify(v)) } catch { /* private window: this visit only */ }
}

/* Column widths and autofit. A width set by dragging a header's right edge
   wraps that column's text inside it. Autofit (on by default) lets the long
   text columns wrap — a value over 30 characters, or a column marked to wrap —
   so the table fits its window; names, numbers and short labels stay on one
   line. One <style> scoped to the table carries both, keyed by the cells'
   data-k (a set width is written after, so it wins). */
const MIN_COL_W = 40
const WRAP_LEN = 30
let tableSeq = 0
const colCss = (scope, widths, fit) => [
  fit ? `.${scope} td[data-t]{white-space:normal}:where(.${scope} td[data-t]){min-width:10rem}` : '',
  ...Object.entries(widths || {}).map(([k, w]) => {
    const q = String(k).replace(/["\\]/g, '\\$&')
    return `.${scope} th[data-k="${q}"],.${scope} td[data-k="${q}"]{width:${w}px;min-width:${w}px;max-width:${w}px;white-space:normal;overflow-wrap:anywhere}`
  }),
].join('')
const wrapKeysOf = (columns, rows) => new Set(columns.filter((c, i) => i > 0 && !c.num && !c.tree &&
  (c.wrap || /whitespace-(normal|pre)/.test(c.cls || '') || rows.some(r => String(r[c.k] ?? '').length > WRAP_LEN))).map(c => c.k))
const tAttr = (c, wrap) => (wrap.has(c.k) ? '' : undefined)

function useColumnPicker(id, columns) {
  const hiddenKey = `msaAllocReview.hiddenCols.${id || 'table'}`
  const orderKey = `msaAllocReview.colOrder.${id || 'table'}`
  const [hidden, setHidden] = useState(() => new Set(readStore(hiddenKey, [])))
  const [order, setOrder] = useState(() => readStore(orderKey, []))
  const [pos, setPos] = useState(null)
  const [drag, setDrag] = useState({ from: null, over: null })
  const save = (next) => { setHidden(next); writeStore(hiddenKey, [...next]) }
  const saveOrder = (next) => { setOrder(next); writeStore(orderKey, next) }
  const widthKey = `msaAllocReview.colWidth.${id || 'table'}`
  const fitKey = `msaAllocReview.fit.${id || 'table'}`
  const [widths, setWidths] = useState(() => readStore(widthKey, {}))
  const [fit, setFitState] = useState(() => readStore(fitKey, true) !== false)
  const [scope] = useState(() => `rt${++tableSeq}`)
  const styleRef = useRef(null)
  const saveWidths = (next) => { setWidths(next); writeStore(widthKey, next) }
  const setFit = (v) => { setFitState(v); writeStore(fitKey, v) }
  const sized = Object.keys(widths).length > 0
  // Drag a header's edge: the scoped style follows the mouse; the width is
  // saved on release (a click without a move changes nothing).
  const startResize = (e, k) => {
    e.preventDefault()
    e.stopPropagation()
    const x0 = e.clientX
    const w0 = Math.round(e.currentTarget.parentElement.getBoundingClientRect().width)
    let w = w0
    const onMove = (ev) => {
      w = Math.max(MIN_COL_W, Math.round(w0 + ev.clientX - x0))
      if (styleRef.current) styleRef.current.textContent = colCss(scope, { ...widths, [k]: w }, fit)
    }
    const onUp = () => {
      document.removeEventListener('mousemove', onMove)
      document.removeEventListener('mouseup', onUp)
      document.body.style.cursor = ''
      if (w !== w0) saveWidths({ ...widths, [k]: w })
      else if (styleRef.current) styleRef.current.textContent = colCss(scope, widths, fit)
    }
    document.body.style.cursor = 'col-resize'
    document.addEventListener('mousemove', onMove)
    document.addEventListener('mouseup', onUp)
  }
  const autofitCol = (k) => {
    if (!(k in widths)) return
    const next = { ...widths }
    delete next[k]
    saveWidths(next)
  }
  const autofit = () => { saveWidths({}); setFit(true) }
  const styleEl = <style ref={styleRef} dangerouslySetInnerHTML={{ __html: colCss(scope, widths, fit) }} />
  // Saved order first; columns the saved order doesn't know keep their own order after it.
  const ordered = useMemo(() => {
    if (!order.length || columns.length < 2) return columns
    const at = (k) => { const i = order.indexOf(k); return i < 0 ? Infinity : i }
    const rest = columns.slice(1).map((c, i) => ({ c, i }))
      .sort((x, y) => (at(x.c.k) - at(y.c.k)) || (x.i - y.i)).map(x => x.c)
    return [columns[0], ...rest]
  }, [columns, order])
  const visible = useMemo(() => ordered.filter((c, i) => i === 0 || !hidden.has(c.k)), [ordered, hidden])
  const hiddenCount = columns.length - visible.length
  const toggle = (k) => {
    const next = new Set(hidden)
    if (next.has(k)) next.delete(k)
    else next.add(k)
    save(next)
  }
  // Drop on a column: moving right lands after it, moving left lands before it.
  const move = (from, to) => {
    const keys = ordered.slice(1).map(c => c.k)
    const fi = keys.indexOf(from), ti = keys.indexOf(to)
    if (fi < 0 || ti < 0 || fi === ti) return
    keys.splice(fi, 1)
    keys.splice(ti, 0, from)
    saveOrder(keys)
  }
  const dragProps = (c, i) => (i === 0 ? {} : {
    draggable: true,
    onDragStart: (e) => {
      e.dataTransfer.effectAllowed = 'move'
      e.dataTransfer.setData('text/plain', c.k)
      setDrag({ from: c.k, over: null })
    },
    onDragOver: (e) => {
      if (!drag.from || drag.from === c.k) return
      e.preventDefault()
      if (drag.over !== c.k) setDrag(d => ({ ...d, over: c.k }))
    },
    onDrop: (e) => {
      e.preventDefault()
      move(drag.from || e.dataTransfer.getData('text/plain'), c.k)
      setDrag({ from: null, over: null })
    },
    onDragEnd: () => setDrag({ from: null, over: null }),
  })
  const dragCls = (c) => (drag.over === c.k ? 'ring-2 ring-inset ring-indigo-400 bg-indigo-50'
    : drag.from === c.k ? 'opacity-40' : '')
  const button = (
    <button onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); setPos(v => (v ? null : { x: r.right, y: r.bottom })) }}
            title="Hide, show or reorder columns"
            className={`inline-flex items-center gap-1 hover:text-indigo-700 ${hiddenCount || order.length ? 'text-indigo-700' : 'text-gray-600'}`}>
      <Columns3 className="w-3 h-3" /> Columns{hiddenCount ? ` · ${hiddenCount} hidden` : ''}
    </button>
  )
  const popover = pos && (
    <>
      <div onClick={() => setPos(null)} className="fixed inset-0 z-[65]" />
      <div className="fixed z-[66] w-64 bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-left normal-case tracking-normal text-xs"
           style={{ left: Math.max(8, Math.min(pos.x - 256, window.innerWidth - 264)), top: Math.min(pos.y + 4, window.innerHeight - 400) }}>
        <div className="flex items-center justify-between mb-1">
          <span className="text-[11px] font-semibold text-gray-600">Columns</span>
          <button onClick={() => setPos(null)}><X className="w-3.5 h-3.5 text-gray-400" /></button>
        </div>
        <div className="text-[10px] text-gray-400 mb-1">Tick to show · drag <GripVertical className="w-3 h-3 inline -mt-0.5" /> to reorder (or drag a column header)</div>
        <div className="max-h-72 overflow-auto">
          {ordered.map((c, i) => (
            <div key={c.k} {...dragProps(c, i)}
                 className={`flex items-center gap-1.5 px-1 py-0.5 rounded ${i === 0 ? 'text-gray-400' : 'hover:bg-gray-50 text-gray-700'} ${dragCls(c)}`}>
              <GripVertical className={`w-3 h-3 shrink-0 ${i === 0 ? 'opacity-0' : 'text-gray-300 cursor-grab'}`} />
              <label className={`flex items-center gap-2 min-w-0 flex-1 ${i === 0 ? '' : 'cursor-pointer'}`}>
                <input type="checkbox" checked={i === 0 || !hidden.has(c.k)} disabled={i === 0} onChange={() => toggle(c.k)} />
                <span className="truncate">{c.l}</span>
              </label>
            </div>
          ))}
        </div>
        <div className="flex flex-wrap justify-between gap-1 mt-2 pt-1.5 border-t border-gray-100">
          <button onClick={() => save(new Set())} className="text-[11px] font-semibold text-indigo-600 hover:underline">Show all</button>
          <button onClick={() => saveOrder([])} disabled={!order.length} className="text-[11px] text-gray-500 hover:underline disabled:opacity-40">Reset order</button>
          <button onClick={() => save(new Set(columns.slice(1).map(c => c.k)))} className="text-[11px] text-gray-500 hover:underline">Hide all</button>
        </div>
        <div className="flex items-center justify-between gap-2 mt-1.5 pt-1.5 border-t border-gray-100">
          <label className="flex items-center gap-1.5 text-[11px] text-gray-600 cursor-pointer"
                 title="On: long text wraps so the table fits the window. Off: one line per row, scroll sideways.">
            <input type="checkbox" checked={fit} onChange={() => setFit(!fit)} /> Wrap text to fit the window
          </label>
          <button onClick={() => saveWidths({})} disabled={!sized} className="text-[11px] text-gray-500 hover:underline disabled:opacity-40">Reset widths</button>
        </div>
      </div>
    </>
  )
  const tools = (
    <>
      <button onClick={autofit}
              title="Autofit: every column back to the width of its content, text wrapping so the table fits the window. Drag a column's right edge to set its width; double-click the edge to autofit that column."
              className={`inline-flex items-center gap-1 hover:text-indigo-700 ${sized || !fit ? 'text-indigo-700' : 'text-gray-600'}`}>
        <ArrowLeftRight className="w-3 h-3" /> Autofit
      </button>
      {button}
    </>
  )
  return { visible, button, tools, popover, dragProps, dragCls, scope, styleEl, startResize, autofitCol }
}

function TableToolbar({ shown, total, unit, activeCount, onClear, onCsv, canCsv, children, tools }) {
  const canExport = useCanExport()
  return (
    <div className="flex flex-wrap items-center gap-2 px-2 py-1 border-b border-gray-100 text-[11px] text-gray-500">
      {activeCount > 0 ? (
        <>
          <Filter className="w-3 h-3 text-indigo-600" />
          <span>{fmt(shown)} of {fmt(total)} {unit} · {activeCount} column filter{activeCount === 1 ? '' : 's'}</span>
          <button onClick={onClear} className="text-indigo-600 hover:underline">Clear filters</button>
        </>
      ) : <span>{fmt(total)} {unit} · hover a column name for its formula · <Filter className="w-3 h-3 inline -mt-0.5" /> filters · drag a header to move it, its edge to resize</span>}
      {children}
      <span className="ml-auto inline-flex items-center gap-3">
        {tools}
        {canExport && (
          <button onClick={onCsv} disabled={!canCsv} title="Download the filtered rows (shown columns) as CSV"
                  className="inline-flex items-center gap-1 text-gray-600 hover:text-indigo-700 disabled:opacity-40">
            <Download className="w-3 h-3" /> CSV
          </button>
        )}
      </span>
    </div>
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   ReviewTable — every list and detail window on this page, drawn by the shared
   ARS table (components/reports/GhTable.jsx, docs/obsidian/Table Standard.md):
   search, filters (values, min–max, blank), sort, Columns, Display, Autofit,
   full screen, Export ▾, Reset, a TOTAL row (the report's own sums of the
   filtered rows), at most `cap` rows drawn. Give it a `key` that changes with
   its context so filters reset when the columns or the drill change.
───────────────────────────────────────────────────────────────────────── */
const REVIEW_PREFS = 'msaAllocReview.table.'
function ReviewTable({ rows, columns: allColumns, onRowClick, rowKey, activeKey, cap = 1000, emptyText, defaultSort,
                       maxHeight = '55vh', csvName = 'msa_vs_alloc', totals, tableId, rowCls }) {
  const columns = useMemo(() => allColumns.map(c => ({
    key: c.k, label: c.l, tip: c.tip, align: c.num ? 'right' : undefined, cls: c.cls,
    value: r => r[c.k], sortValue: c.sortVal,
    // percentages and cells the report draws itself keep their own look; plain figures follow Display › Numbers
    ...(c.render || c.pct ? { render: r => cellOf(c, r) } : {}),
  })), [allColumns])
  // Sums of the shown rows: the report's own columns via aggregate (SHIP % and
  // PARAMETER from the sums), any other number column added up as it is (a %
  // column only when it is a share that adds up — sum: true).
  const sumRow = useCallback((shown) => {
    const t = aggregate(shown)
    allColumns.forEach(c => { if (c.num && (!c.pct || c.sum) && c.total !== false && !SUM_KEYS.includes(c.k)) t[c.k] = sumOf(shown, c.k) })
    // a plain figure total looks like the figures above it (1.2k, exact on hover)
    return Object.fromEntries(allColumns.map((c, i) => [c.k, i === 0 ? totals(shown.length)
      : aggCell(c, t) === '' ? '' : (c.num && !c.pct && !c.render ? <Num v={t[c.k]} /> : aggCell(c, t))]))
  }, [allColumns, totals])
  return (
    <GhTable id={tableId || 'table'} prefsPrefix={REVIEW_PREFS} exportPage={MSA_REVIEW_PAGE} rows={rows} columns={columns}
      rowKey={rowKey ? (r) => rowKey(r) : undefined} onRowClick={onRowClick} cap={cap} maxHeight={maxHeight}
      emptyText={emptyText || 'No rows'} csvName={csvName} totals={totals ? sumRow : undefined}
      defaultSort={defaultSort?.k ? { key: defaultSort.k, dir: defaultSort.dir } : undefined}
      rowClass={r => `${activeKey != null && rowKey && rowKey(r) === activeKey ? 'bg-indigo-50' : ''} ${rowCls ? rowCls(r) || '' : ''}`.trim()}
      wrapHeader compact stickyFirst />
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   TreeTable — MJ rows grouped by `levels` (default SEG › DIV › SUB_DIV), then
   MAJ_CAT. Column filters act on the MAJ_CATs; group rows are the sums of what
   survives. Sort is controlled by the parent (the KPI cards set it) and
   applies within every level — a PARAMETER level always keeps bucket order.
   Any filter opens the whole tree; the level buttons fold it back.
───────────────────────────────────────────────────────────────────────── */
const LEVELS = ['SEG', 'DIV', 'SUB_DIV']
const SCOPE_LEVELS = [['seg', 'SEG'], ['div', 'DIV'], ['sub_div', 'SUB_DIV']]
const nodeKey = (path) => `G|${path.join('|')}`
const pathOf = (r, levels = LEVELS) => levels.map(l => r[l] || '(BLANK)')

function buildTree(rows, cmp, levels, depth = 0, path = []) {
  if (depth === levels.length) {
    const leaves = rows.map(r => ({ key: `L|${r.MAJ_CAT}`, depth, row: r, leaf: true }))
    return cmp ? leaves.sort((a, b) => cmp(a.row, b.row)) : leaves
  }
  const by = new Map()
  rows.forEach(r => {
    const v = r[levels[depth]] || '(BLANK)'
    if (!by.has(v)) by.set(v, [])
    by.get(v).push(r)
  })
  const nodes = [...by.entries()].map(([v, rs]) => {
    const p = [...path, v]
    return { key: nodeKey(p), depth, label: v, level: levels[depth],
             row: aggregate(rs, { MAJ_CAT: v }), children: buildTree(rs, cmp, levels, depth + 1, p) }
  })
  if (levels[depth] === 'PARAMETER') return nodes.sort((a, b) => PARAM_ORDER.indexOf(a.label) - PARAM_ORDER.indexOf(b.label))
  return cmp ? nodes.sort((a, b) => cmp(a.row, b.row)) : nodes
}

const GROUP_BG = ['bg-slate-100', 'bg-gray-50', 'bg-white', 'bg-white']

function TreeTable({ rows, columns: allColumns, sort, onSort, onLeaf, activeLeaf, csvName, maxHeight, narrowed,
                     levels = LEVELS, defaultDepth = 1, extra, tableId }) {
  const pick = useColumnPicker(tableId, allColumns)
  const columns = pick.visible
  const wrap = useMemo(() => wrapKeysOf(columns, rows), [columns, rows])
  const f = useTableFilters(rows, columns)
  const [depthOpen, setDepthOpen] = useState(defaultDepth)
  const [over, setOver] = useState(() => new Map())   // node key → open, overrides depthOpen
  const activeRef = useRef(null)
  const cmp = useMemo(() => compareBy(sort, allColumns), [sort, allColumns])
  const tree = useMemo(() => buildTree(f.filtered, cmp, levels), [f.filtered, cmp, levels])
  const total = useMemo(() => aggregate(f.filtered), [f.filtered])
  const expandTo = (d) => { setDepthOpen(d); setOver(new Map()) }
  const isOpen = (n) => (over.has(n.key) ? over.get(n.key) : n.depth < depthOpen)
  const toggle = (n) => { const o = isOpen(n); setOver(m => new Map(m).set(n.key, !o)) }

  const narrow = narrowed || f.activeCount > 0
  useEffect(() => { expandTo(narrow ? levels.length : defaultDepth) }, [narrow]) // eslint-disable-line react-hooks/exhaustive-deps
  // Keep the open MAJ_CAT's branch unfolded (e.g. arriving from the store view).
  useEffect(() => {
    const r = activeLeaf && rows.find(x => x.MAJ_CAT === activeLeaf)
    if (!r) return
    const p = pathOf(r, levels)
    setOver(m => {
      const n = new Map(m)
      for (let i = 1; i <= p.length; i++) n.set(nodeKey(p.slice(0, i)), true)
      return n
    })
  }, [activeLeaf, rows, levels])
  useEffect(() => { activeRef.current?.scrollIntoView({ block: 'nearest' }) }, [activeLeaf])

  const visible = useMemo(() => {
    const out = []
    const walk = (nodes) => nodes.forEach(n => { out.push(n); if (!n.leaf && isOpen(n)) walk(n.children) })
    walk(tree)
    return out
  }, [tree, over, depthOpen]) // eslint-disable-line react-hooks/exhaustive-deps

  const downloadCsv = () => exportCsv(`${csvName}.csv`,
    [...levels.map(l => ({ key: l, label: l })), ...columns.map(c => ({ key: c.k, label: c.tree ? 'MAJ_CAT' : c.l }))],
    cmp ? [...f.filtered].sort(cmp) : f.filtered, (c, r) => r[c.key] ?? '')
  const tdCls = (c, i, bg) => `px-2 py-1 whitespace-nowrap ${c.num ? 'text-right font-mono' : ''} ${i === 0 ? `sticky left-0 z-10 ${bg}` : ''}`

  return (
    <div className={`border border-gray-200 rounded-lg bg-white ${pick.scope}`}>
      {pick.styleEl}
      <TableToolbar shown={f.filtered.length} total={rows.length} unit="MAJ_CATs" activeCount={f.activeCount}
                    onClear={f.clear} onCsv={downloadCsv} canCsv={f.filtered.length > 0} tools={pick.tools}>
        {extra}
        <span className="inline-flex items-center gap-1 ml-2">
          <span className="text-gray-400">Show to</span>
          {[...levels, 'MAJ_CAT'].map((l, d) => (
            <button key={l} onClick={() => expandTo(d)}
                    className={`px-1.5 py-0.5 rounded border ${depthOpen === d && over.size === 0 ? 'border-indigo-300 bg-indigo-50 text-indigo-700' : 'border-gray-200 hover:bg-gray-50'}`}>
              {l}
            </button>
          ))}
        </span>
      </TableToolbar>
      <div className="overflow-auto" style={{ maxHeight }}>
        <table className="w-full text-xs">
          <TableHead columns={columns} sort={sort} onSort={onSort} isOn={f.isOn} openPop={f.openPop} stickyFirst pick={pick} />
          <tbody>
            {f.filtered.length > 0 && (
              <tr className="font-semibold border-b border-indigo-100 bg-indigo-50">
                {columns.map((c, i) => (
                  <td key={c.k} data-k={c.k} data-t={tAttr(c, wrap)} title={i === 0 ? undefined : titleOf(c, total)} className={tdCls(c, i, 'bg-indigo-50')}>
                    {i === 0 ? `All · ${fmt(f.filtered.length)} MAJ_CATs` : (c.group === false ? '' : aggCell(c, total))}
                  </td>
                ))}
              </tr>
            )}
            {visible.length === 0 && (
              <tr><td colSpan={columns.length} className="text-center text-gray-400 py-6">No MAJ_CATs for these filters</td></tr>
            )}
            {visible.map(n => {
              const r = n.row
              const indent = { paddingLeft: 4 + n.depth * 16 }
              if (n.leaf) {
                const on = activeLeaf === r.MAJ_CAT
                const bg = on ? 'bg-indigo-100' : 'bg-white group-hover:bg-indigo-50'
                return (
                  <tr key={n.key} ref={on ? activeRef : undefined} onClick={() => onLeaf(r)}
                      className={`group border-t border-gray-100 cursor-pointer ${on ? 'bg-indigo-100' : 'hover:bg-indigo-50'}`}>
                    {columns.map((c, i) => (
                      <td key={c.k} data-k={c.k} data-t={tAttr(c, wrap)} title={c.tree ? undefined : titleOf(c, r)} className={`${tdCls(c, i, bg)} ${c.cls || ''}`}>
                        {c.tree ? (
                          <span style={indent} className="inline-flex items-center gap-1 font-medium text-indigo-700">
                            <span className="w-3.5" />{r.MAJ_CAT}<ChevronRight className="w-3 h-3 text-indigo-300" />
                          </span>
                        ) : cellOf(c, r)}
                      </td>
                    ))}
                  </tr>
                )
              }
              const open = isOpen(n)
              const bg = GROUP_BG[n.depth]
              return (
                <tr key={n.key} onClick={() => toggle(n)}
                    className={`border-t border-gray-200 cursor-pointer ${bg} ${n.depth === 0 ? 'font-semibold' : 'font-medium'} hover:brightness-95`}>
                  {columns.map((c, i) => (
                    <td key={c.k} data-k={c.k} data-t={tAttr(c, wrap)} title={c.tree ? undefined : titleOf(c, r)} className={tdCls(c, i, bg)}>
                      {c.tree ? (
                        <span style={indent} className="inline-flex items-center gap-1 text-gray-800">
                          {open ? <ChevronDown className="w-3.5 h-3.5 text-gray-500" /> : <ChevronRight className="w-3.5 h-3.5 text-gray-500" />}
                          {n.label}
                          <span className="text-[9px] font-normal uppercase tracking-wider text-gray-400 ml-1">{n.level} · {r._n}</span>
                        </span>
                      ) : (c.group === false ? '' : aggCell(c, r))}
                    </td>
                  ))}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {f.popover}
      {pick.popover}
    </div>
  )
}

/* PARAMETER mix — its own view of the batch: the table's drill-through and
   search never change it (KPI-card focus does).
     National      one chart: REQ_OP, MSA and Req left per bucket
     Segment-wise  one chart per SEG (APP, GM); with a SEG picked, one chart
                   per DIV of that SEG — small multiples on one shared scale
   The SEG / DIV pickers narrow what the chart counts. A bar, card or table
   row click filters the table below to the bucket.
   Chart options (per viewer, kept in this browser): type — columns,
   horizontal bars, split (Req = shipped + left, MSA = used + left), share %
   of each measure's total — which measures, and value labels.
   Series colours: the first five slots of the validated categorical palette
   (dataviz reference, adjacent pairs pass CVD and normal-vision separation);
   a colour always means the same measure. Aqua, yellow and magenta are under
   3:1 on white, so value labels are on by default and the table view exists. */
const MEASURE_SERIES = [
  { k: 'REQ_OP', l: 'Req (REQ_OP)', c: '#2a78d6' },
  { k: 'MSA_QTY', l: 'MSA', c: '#eb6834' },
  { k: 'REQ_REM', l: 'Req left', c: '#1baf7a' },
  { k: 'SHIP_QTY', l: 'Shipped', c: '#eda100' },
  { k: 'MSA_REM', l: 'MSA left', c: '#e87ba4' },
]
const MEASURE_BY = Object.fromEntries(MEASURE_SERIES.map(m => [m.k, m]))
// Bar order (per viewer): requirement side first, then the stock side.
const DEFAULT_ORDER = ['REQ_OP', 'SHIP_QTY', 'REQ_REM', 'MSA_QTY', 'MSA_REM']
const SERIES = MEASURE_SERIES.slice(0, 3)
// Pie slices: one colour per PARAMETER bucket, in bucket order (validated:
// adjacent slices incl. the wrap pass CVD / normal-vision separation; slices get
// a 2px gap and value labels; NO REQ is neutral grey).
const BUCKET_COLOR = {
  'ZERO STOCK': '#e34948', 'STK <5%': '#eda100', 'STK <=10%': '#2a78d6', 'STK <=20%': '#eb6834',
  'STK <=50%': '#1baf7a', 'STK <=100%': '#e87ba4', 'EXCESS STK': '#6250d6', 'NO REQ': '#9ca3af',
}
const SPLIT_SERIES = [
  { k: 'SHIP_QTY', l: 'Req · shipped', c: '#eda100', stack: 'req' },
  { k: 'REQ_REM', l: 'Req · left', c: '#1baf7a', stack: 'req', top: true },
  { k: 'MSA_USED', l: 'MSA · used', c: '#eb6834', stack: 'msa' },
  { k: 'MSA_REM', l: 'MSA · left', c: '#e87ba4', stack: 'msa', top: true },
]
const CHART_TYPES = [
  ['columns', 'Columns', 'One column per measure, side by side.'],
  ['bars', 'Horizontal bars', 'Same, laid sideways — easier to read long labels.'],
  ['split', 'Split: used vs left', 'Two stacks per bucket: requirement = shipped + left, MSA = used + left.'],
  ['share', 'Share % of total', 'Each measure as % of its own total across the buckets — compares the mix, not the size.'],
  ['pie', 'Pie', 'One pie per measure, sliced by PARAMETER bucket — the part of the total in each bucket.'],
]
const DEFAULT_CHART_OPTS = { type: 'columns', series: ['REQ_OP', 'REQ_REM', 'MSA_QTY'], order: DEFAULT_ORDER, labels: true }
const CHART_OPTS_KEY = 'msaAllocReview.chartOpts'
const orderOf = (o) => {
  const ord = (o.order || []).filter(k => MEASURE_BY[k])
  return [...ord, ...DEFAULT_ORDER.filter(k => !ord.includes(k))]
}
const chartSeries = (o) => {
  if (o.type === 'split') return SPLIT_SERIES
  const keep = orderOf(o).filter(k => (o.series || []).includes(k)).map(k => MEASURE_BY[k])
  return keep.length ? keep : SERIES
}
function useChartOpts() {
  const [opts, set] = useState(() => {
    try { return { ...DEFAULT_CHART_OPTS, ...JSON.parse(localStorage.getItem(CHART_OPTS_KEY) || '{}') } } catch { return DEFAULT_CHART_OPTS }
  })
  const save = (next) => {
    set(next)
    try { localStorage.setItem(CHART_OPTS_KEY, JSON.stringify(next)) } catch { /* private window: this visit only */ }
  }
  return [opts, save]
}
const shortBucket = (k) => String(k).replace('ZERO STOCK', 'ZERO').replace('EXCESS STK', 'EXCESS').replace('STK ', '')
const compact = (n) => (Number(n || 0) ? kfmt(n) : '')
// Round a scale top up to 1 / 2 / 2.5 / 5 × 10^n so shared axes get round ticks.
const niceMax = (v) => {
  if (!(v > 0)) return 1
  const e = 10 ** Math.floor(Math.log10(v))
  return [1, 2, 2.5, 5, 10].map(m => m * e).find(m => m >= v)
}

// Buckets of a set of MJ rows, in the fixed PARAMETER order.
function bucketsOf(rows, keys) {
  return keys.map(k => {
    const rs = rows.filter(r => r.PARAMETER === k)
    const a = aggregate(rs)
    return { k, n: rs.length, _rows: rs, REQ_OP: a.REQ_OP, MSA_QTY: a.MSA_QTY, REQ_REM: a.REQ_REM, SHIP_QTY: a.SHIP_QTY,
             SHIP_PCT: a.SHIP_PCT, MSA_REM: a.MSA_REM, MSA_USED: a.MSA_QTY - a.MSA_REM, STORES_SHORT: a.STORES_SHORT }
  })
}

function ChartTip({ active, payload, order = DEFAULT_ORDER }) {
  if (!active || !payload?.length) return null
  const d = payload[0].payload
  return (
    <div className="bg-white border border-gray-200 rounded-md shadow-md px-2.5 py-1.5 text-[11px] text-gray-600 min-w-[180px]">
      <div className="font-semibold text-gray-900 mb-0.5">{d.k}</div>
      {order.map(k => MEASURE_BY[k]).map(s => (
        <div key={s.k} className="flex items-center gap-1.5">
          <span className="w-2 h-2 rounded-sm" style={{ background: s.c }} />{s.l}
          <span className="font-mono text-gray-900 ml-auto">{fmt(d[s.k])}</span>
        </div>
      ))}
      <div className="mt-0.5">{fmt(d.n)} MAJ_CATs · shipped {pct(d.SHIP_PCT)} of MSA</div>
      <div className="text-gray-400 mt-0.5">Click to filter the table</div>
    </div>
  )
}

// Value written upright above a bar — the small-multiple charts are too narrow
// for flat labels.
function UprightLabel({ x, y, width, value, fmtFn = compact }) {
  const v = fmtFn(value)
  if (!v) return null
  const cx = x + width / 2
  return <text x={cx} y={y - 4} transform={`rotate(-90, ${cx}, ${y - 4})`} fontSize={9} fill="#4b5563">{v}</text>
}

// Pie: one per measure, sliced by bucket; labels outside for slices ≥ 4%.
function PieTip({ active, payload }) {
  if (!active || !payload?.length) return null
  const d = payload[0].payload
  return (
    <div className="bg-white border border-gray-200 rounded-md shadow-md px-2.5 py-1.5 text-[11px] text-gray-600 min-w-[170px]">
      <div className="font-semibold text-gray-900 mb-0.5 flex items-center gap-1.5"><span className="w-2 h-2 rounded-sm" style={{ background: BUCKET_COLOR[d.k] }} />{d.k}</div>
      <div>{d._m}: <span className="font-mono text-gray-900">{fmt(d._v)}</span> · {pct(d._pct)} of the total</div>
      <div>{fmt(d.n)} MAJ_CATs</div>
      <div className="text-gray-400 mt-0.5">Click to filter the table</div>
    </div>
  )
}
const pieLabel = (lp) => {
  const d = lp.payload
  if (!d || d._pct < 4) return null
  return (
    <text x={lp.x} y={lp.y} textAnchor={lp.x > lp.cx ? 'start' : 'end'} dominantBaseline="central" fontSize={9} fill="#4b5563">
      {kfmt(d._v)} · {d._pct.toFixed(0)}%
    </text>
  )
}
function BucketPies({ data, series, selected, onPick, height, labels }) {
  const size = Math.max(150, height - 24)
  const r = size / 2 - 24
  return (
    <div className="flex flex-wrap justify-around gap-x-2 gap-y-1">
      {series.map(sr => {
        const tot = sumOf(data, sr.k)
        const rows = data.filter(d => Number(d[sr.k] || 0) > 0)
          .map(d => ({ ...d, _v: Number(d[sr.k]), _pct: tot ? Number(d[sr.k]) / tot * 100 : 0, _m: sr.l }))
        return (
          <div key={sr.k} data-pie-title={`${sr.l} · ${kfmt(tot)}`} className="flex flex-col items-center">
            <div className="text-[11px] font-semibold text-gray-700">{sr.l} <span className="font-normal text-gray-400">{kfmt(tot)}</span></div>
            {rows.length ? (
              <PieChart width={size + 120} height={size}>
                <Pie data={rows} dataKey="_v" nameKey="k" cx="50%" cy="50%" outerRadius={r} stroke="#ffffff" strokeWidth={2}
                     startAngle={90} endAngle={-270} isAnimationActive={false} cursor="pointer"
                     onClick={(e) => onPick(e?.payload?.k ?? e?.k)} label={labels ? pieLabel : false} labelLine={false}>
                  {rows.map(d => <Cell key={d.k} fill={BUCKET_COLOR[d.k] || '#9ca3af'} fillOpacity={!selected || d.k === selected ? 1 : 0.3} />)}
                </Pie>
                <Tooltip content={<PieTip />} />
              </PieChart>
            ) : <div className="text-[11px] text-gray-400 flex items-center" style={{ height: size }}>Nothing in any bucket</div>}
          </div>
        )
      })}
    </div>
  )
}

function BucketChart({ data, selected, onPick, height, yMax, upright, opts = DEFAULT_CHART_OPTS }) {
  const series = chartSeries(opts)
  const share = opts.type === 'share'
  const horizontal = opts.type === 'bars'
  const rows = useMemo(() => {
    if (!share) return data
    const tot = Object.fromEntries(series.map(sr => [sr.k, sumOf(data, sr.k)]))
    return data.map(d => ({ ...d, ...Object.fromEntries(series.map(sr => [`${sr.k}__pct`, tot[sr.k] ? Number(d[sr.k] || 0) / tot[sr.k] * 100 : 0])) }))
  }, [data, share, series])
  const key = (sr) => (share ? `${sr.k}__pct` : sr.k)
  const fmtV = share ? (v => (Number(v) ? `${Number(v).toFixed(0)}%` : '')) : compact
  const axisFmt = share ? (v => `${v}%`) : kfmt
  const domain = [0, share ? 'auto' : (yMax || 'auto')]
  const cells = (sr) => data.map(d => <Cell key={d.k} fill={sr.c} fillOpacity={!selected || d.k === selected ? 1 : 0.25} />)
  const click = (e) => onPick(e?.payload?.k ?? e?.k)
  const tip = <ChartTip order={orderOf(opts)} />
  if (opts.type === 'pie') return <BucketPies data={data} series={series} selected={selected} onPick={onPick} height={height} labels={opts.labels} />
  if (horizontal) {
    const h = Math.max(height, data.length * (series.length * 11 + 12) + 30)
    return (
      <ResponsiveContainer width="100%" height={h}>
        <BarChart layout="vertical" data={rows} margin={{ top: 4, right: opts.labels ? 52 : 12, left: 4, bottom: 0 }} barGap={1} barCategoryGap="16%">
          <CartesianGrid horizontal={false} stroke="#f1f5f9" />
          <XAxis type="number" tickFormatter={axisFmt} domain={domain} tick={{ fontSize: 10, fill: '#9ca3af' }} tickLine={false} axisLine={false} />
          <YAxis type="category" dataKey="k" tickFormatter={shortBucket} width={62} tick={{ fontSize: 10, fill: '#6b7280' }} tickLine={false} axisLine={{ stroke: '#e5e7eb' }} />
          <Tooltip cursor={{ fill: 'rgba(99,102,241,0.06)' }} content={tip} />
          {series.map(sr => (
            <Bar key={sr.k} dataKey={key(sr)} name={sr.l} fill={sr.c} radius={[0, 4, 4, 0]} maxBarSize={16} cursor="pointer" onClick={click}>
              {cells(sr)}
              {opts.labels && <LabelList dataKey={key(sr)} position="right" formatter={fmtV} fontSize={9} fill="#4b5563" />}
            </Bar>
          ))}
        </BarChart>
      </ResponsiveContainer>
    )
  }
  const split = opts.type === 'split'
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={rows} margin={{ top: upright && opts.labels ? 46 : 16, right: 8, left: 0, bottom: 0 }} barGap={2} barCategoryGap="18%">
        <CartesianGrid vertical={false} stroke="#f1f5f9" />
        <XAxis dataKey="k" tickFormatter={shortBucket} interval={0} tickLine={false} axisLine={{ stroke: '#e5e7eb' }}
               tick={{ fontSize: 10, fill: '#6b7280' }} />
        <YAxis tickFormatter={axisFmt} domain={domain} tick={{ fontSize: 10, fill: '#9ca3af' }}
               tickLine={false} axisLine={false} width={52} />
        <Tooltip cursor={{ fill: 'rgba(99,102,241,0.06)' }} content={tip} />
        {series.map(sr => (
          <Bar key={sr.k} dataKey={key(sr)} name={sr.l} fill={sr.c} stackId={sr.stack}
               radius={split && !sr.top ? [0, 0, 0, 0] : [4, 4, 0, 0]} maxBarSize={28} cursor="pointer" onClick={click}>
            {cells(sr)}
            {opts.labels && (!split || sr.top) && (upright
              ? <LabelList dataKey={key(sr)} content={(lp) => <UprightLabel {...lp} fmtFn={fmtV} />} />
              : <LabelList dataKey={key(sr)} position="top" formatter={fmtV} fontSize={9} fill="#4b5563" />)}
          </Bar>
        ))}
      </BarChart>
    </ResponsiveContainer>
  )
}

/* Chart options popover: type, measures, labels. */
function ChartOptions({ opts, setOpts }) {
  const [pos, setPos] = useState(null)
  const [dragI, setDragI] = useState(null)
  const split = opts.type === 'split'
  const order = orderOf(opts)
  const toggle = (k) => {
    const has = opts.series.includes(k)
    const next = has ? opts.series.filter(x => x !== k) : [...opts.series, k]
    setOpts({ ...opts, series: next.length ? next : [k] })
  }
  const move = (from, to) => {
    if (from == null || to < 0 || to >= order.length || from === to) return
    const next = [...order]
    const [x] = next.splice(from, 1)
    next.splice(to, 0, x)
    setOpts({ ...opts, order: next })
  }
  return (
    <>
      <button onClick={(e) => { const r = e.currentTarget.getBoundingClientRect(); setPos(v => (v ? null : { x: r.left, y: r.bottom })) }}
              className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-gray-200 text-[11px] text-gray-600 hover:bg-gray-50 hover:text-indigo-700"
              title="Chart type, measures and labels">
        <SlidersHorizontal className="w-3 h-3" />Options
      </button>
      {pos && createPortal(
        <>
          <div onClick={() => setPos(null)} className="fixed inset-0 z-[65]" />
          <div className="fixed z-[66] w-72 bg-white border border-gray-200 rounded-lg shadow-xl p-2.5 text-xs text-gray-700"
               style={{ left: Math.max(8, Math.min(pos.x, window.innerWidth - 300)), top: Math.max(8, Math.min(pos.y + 4, window.innerHeight - 500)) }}>
            <div className="flex items-center justify-between mb-1.5">
              <span className="text-[11px] font-semibold text-gray-600">Chart options</span>
              <button onClick={() => setPos(null)}><X className="w-3.5 h-3.5 text-gray-400" /></button>
            </div>
            <div className="text-[10px] uppercase tracking-wider text-gray-400 mb-0.5">Type</div>
            {CHART_TYPES.map(([v, l, d]) => (
              <label key={v} className="flex items-start gap-2 px-1 py-1 rounded hover:bg-gray-50 cursor-pointer">
                <input type="radio" name="chart-type" checked={opts.type === v} onChange={() => setOpts({ ...opts, type: v })} className="mt-0.5" />
                <span><span className="font-medium">{l}</span><span className="block text-[10px] text-gray-400">{d}</span></span>
              </label>
            ))}
            <div className="text-[10px] uppercase tracking-wider text-gray-400 mt-2 mb-0.5">
              Measures &amp; order <span className="normal-case tracking-normal">{split ? '(fixed in split)' : '— drag or ↑ ↓; top = first bar / pie'}</span>
            </div>
            {order.map((k, i) => {
              const m = MEASURE_BY[k]
              return (
                <div key={k} draggable={!split} onDragStart={() => setDragI(i)} onDragOver={e => e.preventDefault()}
                     onDrop={() => { move(dragI, i); setDragI(null) }} onDragEnd={() => setDragI(null)}
                     className={`flex items-center gap-1.5 px-1 py-0.5 rounded ${split ? 'opacity-40' : 'hover:bg-gray-50'} ${dragI === i ? 'bg-indigo-50' : ''}`}>
                  <GripVertical className={`w-3 h-3 text-gray-300 ${split ? '' : 'cursor-grab'}`} />
                  <label className={`flex items-center gap-2 flex-1 ${split ? '' : 'cursor-pointer'}`}>
                    <input type="checkbox" disabled={split} checked={opts.series.includes(k)} onChange={() => toggle(k)} />
                    <span className="w-2.5 h-2.5 rounded-sm" style={{ background: m.c }} />{m.l}
                  </label>
                  <button disabled={split || i === 0} onClick={() => move(i, i - 1)} title="Move earlier"
                          className="p-0.5 text-gray-400 hover:text-indigo-700 disabled:opacity-30"><ArrowUp className="w-3 h-3" /></button>
                  <button disabled={split || i === order.length - 1} onClick={() => move(i, i + 1)} title="Move later"
                          className="p-0.5 text-gray-400 hover:text-indigo-700 disabled:opacity-30"><ArrowDown className="w-3 h-3" /></button>
                </div>
              )
            })}
            <label className="flex items-center gap-2 px-1 py-1 mt-2 border-t border-gray-100 cursor-pointer">
              <input type="checkbox" checked={opts.labels} onChange={() => setOpts({ ...opts, labels: !opts.labels })} /> Show values on the bars / slices
            </label>
            <button onClick={() => setOpts(DEFAULT_CHART_OPTS)} className="mt-1 text-[11px] text-indigo-600 hover:underline">Reset to default</button>
          </div>
        </>, document.body)}
    </>
  )
}

const BUCKET_COLS = [
  { k: 'k', l: 'PARAMETER' },
  { k: 'n', l: 'MAJ_CATs', num: true },
  { k: 'REQ_SHARE', l: '% OF REQ', num: true, pct: true },
  { k: 'REQ_OP', l: 'REQ_OP', num: true },
  { k: 'MSA_QTY', l: 'MSA_QTY', num: true },
  { k: 'SHIP_QTY', l: 'SHIP', num: true },
  { k: 'SHIP_PCT', l: 'SHIP %', num: true, pct: true },
  { k: 'MSA_REM', l: 'MSA_REM', num: true },
  { k: 'REQ_REM', l: 'REQ LEFT', num: true },
  { k: 'STORES_SHORT', l: 'STORES SHORT', num: true },
]
const BUCKET_TIPS = {
  n: 'MAJ_CATs whose MSA left ÷ requirement left (MJ) falls in the bucket.',
  REQ_SHARE: 'The bucket\'s share of REQ_OP (of its SEG / DIV when segment-wise; all buckets = 100%).',
}

const saveBlob = (blob, name) => {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  URL.revokeObjectURL(url)
}

/* PNG of the chart(s): every chart of the panel drawn where it sits, with the
   caption, the legend and each small multiple's title painted on a white
   canvas at 2×. */
function downloadChartPng(host, caption, name, series = SERIES) {
  const panels = [...(host?.querySelectorAll('[data-chart-panel]') || [])]
  if (!panels.length) return
  const box = host.getBoundingClientRect()
  const head = 46, scale = 2
  const W = Math.ceil(box.width), H = Math.ceil(box.height) + head
  const font = getComputedStyle(host).fontFamily || 'sans-serif'
  const parts = panels.flatMap(pn => [...pn.querySelectorAll('svg.recharts-surface')].map((svg, j) => {
    const r = svg.getBoundingClientRect(), pr = pn.getBoundingClientRect()
    const pie = svg.closest('[data-pie-title]')
    const clone = svg.cloneNode(true)
    clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg')
    clone.setAttribute('width', r.width)
    clone.setAttribute('height', r.height)
    clone.style.fontFamily = font
    return {
      title: j === 0 ? pn.dataset.title || '' : '', sub: j === 0 ? pn.dataset.sub || '' : '',
      pieTitle: pie?.dataset.pieTitle || '',
      x: r.left - box.left, y: r.top - box.top + head, w: r.width, h: r.height,
      tx: pr.left - box.left, ty: pr.top - box.top + head,
      src: 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(clone)),
    }
  }))
  Promise.all(parts.map(pt => new Promise(res => {
    const img = new Image()
    img.onload = () => res({ ...pt, img })
    img.onerror = () => res(null)
    img.src = pt.src
  }))).then(loaded => {
    const c = document.createElement('canvas')
    c.width = W * scale
    c.height = H * scale
    const ctx = c.getContext('2d')
    ctx.scale(scale, scale)
    ctx.fillStyle = '#ffffff'
    ctx.fillRect(0, 0, W, H)
    ctx.fillStyle = '#111827'
    ctx.font = `600 13px ${font}`
    ctx.fillText(caption, 8, 18)
    ctx.font = `11px ${font}`
    let x = 8
    series.forEach(sr => {
      ctx.fillStyle = sr.c
      ctx.fillRect(x, 28, 10, 10)
      ctx.fillStyle = '#4b5563'
      ctx.fillText(sr.l, x + 14, 37)
      x += ctx.measureText(sr.l).width + 30
    })
    loaded.filter(Boolean).forEach(pt => {
      if (pt.title) {
        ctx.fillStyle = '#111827'
        ctx.font = `600 12px ${font}`
        ctx.fillText(pt.title, pt.tx + 8, pt.ty + 18)
        const tw = ctx.measureText(pt.title).width
        ctx.fillStyle = '#9ca3af'
        ctx.font = `11px ${font}`
        ctx.fillText(pt.sub, pt.tx + 16 + tw, pt.ty + 18)
      }
      if (pt.pieTitle) {
        ctx.fillStyle = '#374151'
        ctx.font = `600 11px ${font}`
        ctx.textAlign = 'center'
        ctx.fillText(pt.pieTitle, pt.x + pt.w / 2, pt.y - 4)
        ctx.textAlign = 'left'
      }
      ctx.drawImage(pt.img, pt.x, pt.y, pt.w, pt.h)
    })
    c.toBlob(blob => blob && saveBlob(blob, name))
  })
}

function ParameterPanel({ tips, panels, cards, splitBy, selected, onPick, controls, caption, fileName }) {
  const canExport = useCanExport()
  const [view, setView] = useState('chart')
  const [opts, setOpts] = useChartOpts()
  const series = chartSeries(opts)
  const isPie = opts.type === 'pie'
  const legend = isPie ? cards.filter(b => b.n).map(b => ({ k: b.k, l: b.k, c: BUCKET_COLOR[b.k] || '#9ca3af' })) : series
  const chartRef = useRef(null)
  const tableCols = useMemo(() => (splitBy ? [{ k: 'G', l: splitBy }, ...BUCKET_COLS] : BUCKET_COLS), [splitBy])
  const pick = useColumnPicker(splitBy ? 'buckets-split' : 'buckets', tableCols)
  const cols = pick.visible
  const totReq = cards.reduce((s, b) => s + b.REQ_OP, 0)
  const rows = panels.flatMap(pn => {
    const pr = pn.data.reduce((s, b) => s + b.REQ_OP, 0)
    return pn.data.map(b => ({ ...b, G: pn.title, REQ_SHARE: pr ? b.REQ_OP / pr * 100 : null }))
  })
  const total = rows.reduce((t, b) => {
    BUCKET_COLS.filter(c => c.num && !c.pct).forEach(c => { t[c.k] = (t[c.k] || 0) + Number(b[c.k] || 0) })
    return t
  }, { k: splitBy ? '' : 'Total', G: 'Total', _rows: rows.flatMap(b => b._rows || []) })
  total.SHIP_PCT = total.MSA_QTY ? total.SHIP_QTY / total.MSA_QTY * 100 : null
  total.REQ_SHARE = totReq ? 100 : null
  // Small multiples share one scale (split: the taller of the two stacks).
  const barTop = (b) => (opts.type === 'split'
    ? Math.max(Number(b.SHIP_QTY || 0) + Number(b.REQ_REM || 0), Number(b.MSA_QTY || 0))
    : Math.max(0, ...series.map(sr => Number(b[sr.k] || 0))))
  const yMax = splitBy && opts.type !== 'share' && !isPie
    ? niceMax(Math.max(0, ...panels.flatMap(pn => pn.data.map(barTop))))
    : null
  const csvVal = (c, r) => {
    const col = BUCKET_COLS.find(x => x.k === c.key)
    const v = r[c.key]
    if (!col?.num || v == null) return v ?? ''
    return col.pct ? Number(v).toFixed(1) : Math.round(Number(v))
  }
  const downloadCsv = () => exportCsv(`${fileName}.csv`, cols.map(c => ({ key: c.k, label: c.l })), [...rows, total], csvVal)
  const btn = 'inline-flex items-center gap-1 px-2 py-0.5 rounded border border-gray-200 text-[11px] text-gray-600 hover:bg-gray-50 hover:text-indigo-700'
  const cellText = (c, r, isTotal) => {
    if (c.k === 'G') return r.G
    if (c.k === 'MSA_REM') return <MsaRemCell r={r} grid="MJ" />
    if (c.k === 'k') return isTotal ? r.k : <Chip text={r.k} map={PARAM_STYLE} />
    return c.pct ? pct(r[c.k]) : kfmt(r[c.k])
  }

  return (
    <div className="border border-gray-200 rounded-lg bg-white p-3 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <HoverTip label="PARAMETER" tip={tips.PARAMETER} className="inline-flex items-center gap-1 text-[11px] uppercase tracking-wider text-gray-600 font-semibold">
          PARAMETER mix · MSA left ÷ req left (MJ) <Info className="w-3 h-3 text-gray-400" />
        </HoverTip>
        <span className="inline-flex flex-wrap items-center gap-1.5 ml-2">{controls}</span>
        <span className="inline-flex rounded border border-gray-200 overflow-hidden text-[11px] ml-2">
          {[['chart', 'Chart', BarChart3], ['table', 'Table', Table2]].map(([v, l, Icon]) => (
            <button key={v} onClick={() => setView(v)}
                    className={`inline-flex items-center gap-1 px-2 py-0.5 ${view === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
              <Icon className="w-3 h-3" />{l}
            </button>
          ))}
        </span>
        <span className="inline-flex items-center gap-1">
          {view === 'table' && <span className={btn}>{pick.button}</span>}
          {canExport && <button onClick={downloadCsv} className={btn} title="Download the bucket table as CSV"><Download className="w-3 h-3" />CSV</button>}
          {view === 'chart' && <ChartOptions opts={opts} setOpts={setOpts} />}
          {view === 'chart' && canExport && (
            <button onClick={() => downloadChartPng(chartRef.current, caption, `${fileName}.png`, legend)} className={btn} title="Download the chart as an image">
              <ImageDown className="w-3 h-3" />PNG
            </button>
          )}
        </span>
        {view === 'chart' && (
          <span className="ml-auto inline-flex flex-wrap items-center gap-3 text-[11px] text-gray-600">
            {legend.map(sr => (
              <span key={sr.k} className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-sm" style={{ background: sr.c }} />{sr.l}</span>
            ))}
            {opts.type === 'share' && <span className="text-gray-400">· % of each measure's total</span>}
            {isPie && <span className="text-gray-400">· slices = PARAMETER buckets</span>}
          </span>
        )}
      </div>

      {view === 'chart' ? (
        <>
          <div ref={chartRef} className={splitBy ? `grid gap-2 grid-cols-1 md:grid-cols-2 ${panels.length > 2 ? '2xl:grid-cols-3' : ''}` : ''}>
            {panels.map(pn => (
              <div key={pn.title || 'all'} data-chart-panel="" data-title={pn.title} data-sub={pn.sub}
                   className={splitBy ? 'border border-gray-100 rounded-md px-2 pt-1.5' : ''}>
                {splitBy && (
                  <div className="flex flex-wrap items-baseline gap-2 text-xs">
                    <span className="font-semibold text-gray-800">{pn.title}</span>
                    <span className="text-[11px] text-gray-400">{pn.sub}</span>
                  </div>
                )}
                <BucketChart data={pn.data} selected={selected} onPick={onPick} height={splitBy ? 240 : 250}
                             yMax={yMax} upright={!!splitBy} opts={opts} />
              </div>
            ))}
            {panels.length === 0 && <div className="text-center text-sm text-gray-400 py-10">No MAJ_CATs for this selection</div>}
          </div>
          <div className="flex gap-1.5 overflow-x-auto pb-0.5">
            {cards.map(b => (
              <button key={b.k} onClick={() => onPick(b.k)} disabled={!b.n}
                      title={`${b.k}: ${fmt(b.n)} MAJ_CATs · Req ${fmt(b.REQ_OP)} · MSA ${fmt(b.MSA_QTY)} · Left ${fmt(b.REQ_REM)} · shipped ${pct(b.SHIP_PCT)}`}
                      className={`flex-1 basis-0 min-w-[124px] text-left rounded-lg border px-2 py-1.5 transition-colors disabled:opacity-40 ${selected === b.k ? 'border-indigo-500 ring-1 ring-indigo-500 bg-indigo-50/60' : 'border-gray-200 bg-white hover:border-indigo-300 hover:bg-indigo-50/30'}`}>
                <div className="flex items-center justify-between gap-1">
                  <Chip text={b.k} map={PARAM_STYLE} />
                  <span className="text-[10px] text-gray-400 whitespace-nowrap">{totReq ? `${pct(b.REQ_OP / totReq * 100)}` : ''}</span>
                </div>
                <div className="text-base font-semibold text-gray-900 leading-tight mt-0.5">
                  {kfmt(b.n)} <span className="text-[11px] font-normal text-gray-500">MAJ_CATs</span>
                </div>
                <div className="text-[10px] text-gray-500 truncate">Req {kfmt(b.REQ_OP)} · MSA {kfmt(b.MSA_QTY)}</div>
                <div className="text-[10px] text-gray-500 truncate">Left {kfmt(b.REQ_REM)} · shipped {pct(b.SHIP_PCT)}</div>
              </button>
            ))}
          </div>
        </>
      ) : (
        <div className="overflow-auto border border-gray-200 rounded-lg" style={{ maxHeight: '60vh' }}>
          <table className="w-full text-xs">
            <thead className="bg-gray-50 sticky top-0">
              <tr>{cols.map((c, i) => (
                <th key={c.k} {...pick.dragProps(c, i)} title={i > 0 ? 'Drag onto another column to move it' : undefined}
                    className={`px-2 py-1.5 text-[10px] uppercase tracking-wider text-gray-500 align-bottom leading-tight select-none ${c.num ? 'text-right' : 'text-left'} ${i > 0 ? 'cursor-grab' : ''} ${pick.dragCls(c)}`}>
                  <HoverTip label={c.l} tip={BUCKET_TIPS[c.k] || tips[c.k]}
                            className={(BUCKET_TIPS[c.k] || tips[c.k]) ? 'underline decoration-dotted decoration-gray-300 underline-offset-2' : ''}>
                    {c.l}
                  </HoverTip>
                </th>
              ))}</tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={`${r.G}|${r.k}`} onClick={() => r.n && onPick(r.k)}
                    className={`${i > 0 && rows[i - 1].G !== r.G ? 'border-t-2 border-gray-200' : 'border-t border-gray-100'} ${r.n ? 'cursor-pointer hover:bg-indigo-50' : 'text-gray-400'} ${selected === r.k ? 'bg-indigo-50' : ''}`}>
                  {cols.map(c => (
                    <td key={c.k} title={c.num ? titleOf(c, r) : undefined}
                        className={`px-2 py-1.5 whitespace-nowrap ${c.num ? 'text-right font-mono' : ''} ${c.k === 'G' ? 'font-medium text-gray-800' : ''}`}>
                      {cellText(c, r, false)}
                    </td>
                  ))}
                </tr>
              ))}
              <tr className="border-t border-indigo-100 bg-indigo-50/60 font-semibold">
                {cols.map(c => (
                  <td key={c.k} title={c.num ? titleOf(c, total) : undefined} className={`px-2 py-1.5 whitespace-nowrap ${c.num ? 'text-right font-mono' : ''}`}>
                    {cellText(c, total, true)}
                  </td>
                ))}
              </tr>
            </tbody>
          </table>
          <div className="text-[11px] text-gray-400 px-2 py-1 border-t border-gray-100">Click a row to filter the table below to that bucket.</div>
        </div>
      )}
      {pick.popover}
    </div>
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   Why MSA was left — hover card on every MSA_REM value, and a click opens the
   full analysis. The reasons come from the run's own snapshots
   (GET /msa-alloc-review/why, backend msa_alloc_why.py): MJ for every MAJ_CAT
   loads once per batch; a grid's values per MAJ_CAT on first hover. Group and
   total rows add up the reasons of the MAJ_CATs (values) under them.
───────────────────────────────────────────────────────────────────────── */
const WhyCtx = createContext(null)

// The MAJ_CAT (× value) rows behind a cell, and a title for them.
function whyScope(r, grid) {
  const leaves = (r._rows || [r]).filter(x => !x._group)
  const n = leaves.length
  let title
  if (r.k !== undefined && r._rows) title = (r.G === 'Total' || r.k === 'Total') ? `All buckets (${n} MAJ_CATs)` : `PARAMETER ${r.k}${r.G ? ` · ${r.G}` : ''} (${n} MAJ_CATs)`
  else if (!r._group) title = grid === 'MJ' ? r.MAJ_CAT : `${r.MAJ_CAT} · ${grid} ${r.GRID_VAL}`
  else if (grid !== 'MJ') title = `${leaves[0]?.MAJ_CAT || ''} · all ${grid} values`
  else title = r.MAJ_CAT ? `${r.MAJ_CAT} (${n} MAJ_CATs)` : `All shown (${n} MAJ_CATs)`
  return { grid, leaves, title, key: `${grid}|${title}|${n}` }
}


// Numbers, causes (areas, MJ basis), option-level rules and RDC rows of a scope.
// The requirement is the MAJ_CAT's (MJ) — for a grid value its MJ split. The
// areas share it across the rules that held it back, so they add up to it: MJ
// from the run's MJ attribution (MJ_* rows: each short store's MJ_REQ_REM split
// over its held-back options by requirement); a grid value from its own
// option-level rules, its MJ_REQ_REM shared by what each rule held back.
function whyStats(scope, ctx) {
  const { grid, leaves } = scope
  const nums = {}
  ;['MSA_QTY', 'POOL_USED', 'MSA_REM', 'REQ_OP', 'SHIP_QTY'].forEach(k => { nums[k] = sumOf(leaves, k) })
  nums.REQ_REM = leaves.reduce((s, l) => s + mjReqOf(l), 0)
  nums.STORES_SHORT = leaves.reduce((s, l) => s + mjShortOf(l), 0)
  let pending = false
  let error = null
  const rows = []      // option-level rules (LISTING / ALLOC) and RDC rows
  const attr = []      // MJ basis: { MAJ_CAT, GRID_VAL, STAGE, REASON, MJ, STORES }
  leaves.forEach(l => {
    let lr
    if (grid === 'MJ') {
      if (ctx.mj.status !== 'ready') { pending = ctx.mj.status !== 'error'; error = ctx.mj.error || null; return }
      lr = ctx.mj.byMc[l.MAJ_CAT] || []
    } else {
      const e = ctx.grids[`${grid}|${l.MAJ_CAT}`]
      if (!e || e.status === 'loading') { pending = true; return }
      if (e.status === 'error') { error = e.error; return }
      lr = e.rows.filter(x => x.GRID_VAL === l.GRID_VAL)
    }
    const opt = lr.filter(x => x.STAGE === 'LISTING' || x.STAGE === 'ALLOC')
    rows.push(...opt, ...lr.filter(x => x.STAGE === 'RDC'))
    const base = { MAJ_CAT: l.MAJ_CAT, GRID_VAL: l.GRID_VAL }
    const mj = lr.filter(x => String(x.STAGE).startsWith('MJ_'))
    if (grid === 'MJ' && mj.length) {
      mj.forEach(x => attr.push({ ...base, STAGE: x.STAGE.slice(3), REASON: x.REASON, MJ: Number(x.REQ_QTY || 0), STORES: Number(x.STORES || 0) }))
      return
    }
    const need = mjReqOf(l)
    if (need <= 0) return
    const tot = sumOf(opt, 'REQ_QTY')
    // Option-level store counts include stores not short on the MAJ_CAT; only short ones share the need.
    if (tot > 0) opt.forEach(x => attr.push({ ...base, STAGE: x.STAGE, REASON: x.REASON, MJ: need * Number(x.REQ_QTY || 0) / tot, STORES: Math.min(Number(x.STORES || 0), mjShortOf(l)) }))
    else attr.push({ ...base, STAGE: 'NONE', REASON: 'NO_OPTION_WITH_STOCK', MJ: need, STORES: mjShortOf(l) })
  })
  const rmap = {}
  const dmap = {}
  rows.forEach(x => {
    if (x.STAGE === 'RDC') {
      const d = dmap[x.REASON] || (dmap[x.REASON] = { RDC: x.REASON, MSA_ALL: 0, MSA_LEFT: 0, REQ_LEFT: 0, SHORT: 0, STORES: 0 })
      d.MSA_ALL += Number(x.MSA_ALL || 0)
      d.MSA_LEFT += Number(x.MSA_QTY || 0)
      d.REQ_LEFT += Number(x.REQ_QTY || 0)
      d.SHORT += Number(x.STORES || 0)
      d.STORES += Number(x.STORE_OPTS || 0)
      return
    }
    const key = `${x.STAGE}|${x.REASON}`
    const a = rmap[key] || (rmap[key] = { key, STAGE: x.STAGE, REASON: x.REASON, REQ_QTY: 0, STORE_OPTS: 0, STORES: 0, OPTS: 0, MSA_QTY: 0, _mcs: new Set() })
    a.REQ_QTY += Number(x.REQ_QTY || 0)
    a.STORE_OPTS += Number(x.STORE_OPTS || 0)
    a.STORES += Number(x.STORES || 0)
    a.OPTS += Number(x.OPTS || 0)
    a.MSA_QTY += Number(x.MSA_QTY || 0)
    a._mcs.add(`${x.MAJ_CAT}|${x.GRID_VAL}`)
  })
  const reasons = Object.values(rmap).map(a => ({ ...a, MAJCATS: a._mcs.size })).sort((a, b) => b.REQ_QTY - a.REQ_QTY)
  const totalReq = sumOf(reasons, 'REQ_QTY')
  reasons.forEach(a => { a.SHARE = totalReq ? a.REQ_QTY / totalReq * 100 : null })
  const rdc = Object.values(dmap).sort((a, b) => b.MSA_LEFT - a.MSA_LEFT)
  // Areas: the MJ requirement by cause, with the rules and grids under each.
  const amap = {}
  const byLeaf = {}
  attr.forEach(x => {
    const { k, grid: g } = areaOf(x.REASON)
    const a = amap[k] || (amap[k] = { ...AREA_BY[k], MJ: 0, _r: {}, _g: {}, _mcs: new Set() })
    a.MJ += x.MJ
    a._mcs.add(`${x.MAJ_CAT}|${x.GRID_VAL ?? ''}`)
    const r = a._r[x.REASON] || (a._r[x.REASON] = { REASON: x.REASON, STAGE: x.STAGE, MJ: 0, STORES: 0 })
    r.MJ += x.MJ
    r.STORES += x.STORES
    if (g) a._g[g] = (a._g[g] || 0) + x.MJ
    const lk = `${x.MAJ_CAT}|${x.GRID_VAL ?? ''}`
    const e = byLeaf[lk] || (byLeaf[lk] = {})
    e[k] = (e[k] || 0) + x.MJ
  })
  const attrTotal = sumOf(attr, 'MJ')
  const areas = Object.values(amap).map(a => {
    const rs = Object.values(a._r).sort((p, q) => q.MJ - p.MJ)
    return { ...a, reasons: rs, STORES: Math.max(0, ...rs.map(r => r.STORES)), LEAVES: a._mcs.size,
             grids: Object.entries(a._g).sort((p, q) => q[1] - p[1]), SHARE: attrTotal ? a.MJ / attrTotal * 100 : null }
  }).filter(a => a.MJ > 0.5).sort((p, q) => q.MJ - p.MJ)
  return { nums, reasons, rdc, pending, error, rows, areas, byLeaf, attrTotal }
}

function verdictOf(n, many, grid) {
  const value = grid && grid !== 'MJ'
  if (n.MSA_REM <= 0) return { tone: 'ok', text: 'All the stock was used — nothing was left in the warehouse.' }
  if (n.REQ_OP <= 0) return { tone: 'info', text: `${kfmt(n.MSA_REM)} stock left, but no store had a plan here (REQ_OP = 0)${value ? ` — the ${grid} grid has no plan (MBQ) for this value` : ''}, so nothing asked for it.` }
  if (n.REQ_REM <= 0) return { tone: 'info', text: `${kfmt(n.MSA_REM)} stock left, and the stores got all their MAJ_CAT plan needed${value ? ' in this value' : ''} — the stock left is more than they need.` }
  const who = many ? 'store × MAJ_CAT pairs' : n.STORES_SHORT === 1 ? 'store' : 'stores'
  return { tone: 'warn', text: `${kfmt(n.MSA_REM)} stock was left in the warehouse while ${kfmt(n.STORES_SHORT)} ${who} still need ${kfmt(n.REQ_REM)}${value ? ' (their MAJ_CAT need, shared to this value)' : ''}.` }
}
const TONE = { ok: 'text-emerald-700', info: 'text-indigo-700', warn: 'text-amber-800' }

function StageBadge({ stage }) {
  const s = String(stage || '').replace(/^MJ_/, '')
  const cls = s === 'LISTING' ? 'bg-sky-50 text-sky-700 border-sky-200'
    : s === 'ALLOC' ? 'bg-orange-50 text-orange-700 border-orange-200' : 'bg-gray-50 text-gray-600 border-gray-200'
  return <span className={`inline-block px-1 rounded border text-[9px] font-semibold uppercase tracking-wide whitespace-nowrap ${cls}`}>{STAGE_LABEL[s] || s}</span>
}

function WhyNumbers({ n }) {
  const items = [['Stock (MSA)', n.MSA_QTY], ['Used', n.POOL_USED], ['Stock left', n.MSA_REM], ['Plan (REQ_OP)', n.REQ_OP],
                 ['Shipped', n.SHIP_QTY], ['Still needed (MJ)', n.REQ_REM], ['Stores short', n.STORES_SHORT]]
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-0.5">
      {items.map(([l, v]) => (
        <span key={l} className="whitespace-nowrap"><span className="text-gray-400">{l}</span> <span className="font-mono font-semibold text-gray-900">{kfmt(v)}</span></span>
      ))}
    </div>
  )
}

function BigNum({ l, v, sub, cls = 'text-gray-900' }) {
  return (
    <div className="rounded border border-gray-200 bg-white px-2 py-1 min-w-0">
      <div className="text-[10px] text-gray-500 truncate">{l}</div>
      <div className={`font-mono text-sm font-semibold ${cls}`}>{kfmt(v)}</div>
      {sub && <div className="text-[9px] text-gray-400 truncate">{sub}</div>}
    </div>
  )
}

const Swatch = ({ c }) => <span className="w-2.5 h-2.5 rounded-sm shrink-0 inline-block align-middle -mt-px" style={{ background: c }} />

function AreaLine({ a }) {
  return (
    <div className="space-y-0.5">
      <div className="flex items-center gap-1.5 min-w-0">
        <Swatch c={a.c} />
        <span className="font-semibold text-gray-800 truncate">{a.l}</span>
        {a.grids.length > 0 && <span className="text-[10px] text-gray-500 truncate">· {a.grids.slice(0, 2).map(([g]) => g).join(', ')}</span>}
        <span className="ml-auto font-mono text-gray-900 whitespace-nowrap">{kfmt(a.MJ)}</span>
        <span className="w-9 text-right text-gray-400">{pct(a.SHARE)}</span>
      </div>
      <div className="h-1 rounded bg-gray-100"><div className="h-1 rounded" style={{ width: `${Math.max(2, a.SHARE || 0)}%`, background: a.c }} /></div>
    </div>
  )
}

/* Hover card: stock left vs what the stores still need (MAJ_CAT basis), what
   stopped it by cause, the first step, and the grid holding the stock. */
/* RDC by RDC (user 2026-11-26: "add hover on msa_qty, msa_rem, proc_grt, unproc_grt, pend_qty … rdc wise so
   that can review where is"): GET /rdc-split, every MAJ_CAT × RDC — the run's MSA at the RDC, what the run drew
   from it (SRC_RDC, else the store's RDC) and what is left, and the live GRT stock (ET_MSA_STK ST_CD) and open
   pending (reserving RDC: SRC_RDC, else RDC). A group row adds up its MAJ_CATs. */
const RDC_COLS = [['MSA_QTY', 'MSA AT RUN'], ['POOL_USED', 'USED BY THE RUN'], ['MSA_REM', 'MSA LEFT'],
                  ['PROC_GRT', 'PROC GRT'], ['UNPROC_GRT', 'UNPROC GRT'], ['V01', 'V01'], ['GRT_PEND', 'GRT PEND'], ['PEND_ALL', 'PEND ALL']]
const RDC_LIVE = new Set(['PROC_GRT', 'UNPROC_GRT', 'V01', 'GRT_PEND', 'PEND_ALL'])

// what one figure is at an RDC (the card's note — only the hovered figure, user 2026-11-26)
const rdcNote = (k, st) => ({
  MSA_QTY: "The run's MSA (FNL_Q) at the RDC.",
  MSA_REM: "MSA at the run at the RDC − what the run drew from it (SRC_RDC, else the store's RDC).",
  PROC_GRT: `Processed GRT stock (SLOC V02_GRT) at the RDC, latest ET_MSA_STK${st.grtDate ? ` as on ${st.grtDate}` : ''} — live, as now.`,
  UNPROC_GRT: `GRT stock not processed yet (SLOC 0032) at the RDC, latest ET_MSA_STK${st.grtDate ? ` as on ${st.grtDate}` : ''} — live, as now.`,
  V01: `Stock in SLOC V01 at the RDC, latest ET_MSA_STK${st.grtDate ? ` as on ${st.grtDate}` : ''} — live, as now.`,
  GRT_PEND: 'Open GRT pending (allocated − DO) at the RDC that reserves it (SRC_RDC, else RDC) — live, as now.',
  PEND_ALL: `Open pending of every type (allocated − DO) at the RDC that reserves it (SRC_RDC, else RDC)${st.runInPending === false ? ", plus this run's shipments (not in the list yet) at the RDC they came from" : ''} — live, as now.`,
}[k] || '')

// one figure of a MAJ_CAT (or a group's MAJ_CATs) RDC by RDC, with each RDC's share
function RdcTable({ mcs, k, title }) {
  const ctx = useContext(WhyCtx)
  const st = ctx?.rdcSplit
  if (!st || st.status !== 'ready') {
    return <span className="flex items-center gap-1.5 text-gray-400">{st?.status === 'error' ? `RDC figures not available: ${st.error}` : <><Loader2 className="w-3 h-3 animate-spin" />Reading the figures by RDC…</>}</span>
  }
  if (RDC_LIVE.has(k) && !st.live) return <span className="text-gray-400">The live warehouse figures are not available.</span>
  const label = (RDC_COLS.find(([c]) => c === k) || [k, k])[1]
  const by = {}
  mcs.forEach(mc => (st.byMc[mc] || []).forEach(x => { by[x.RDC] = (by[x.RDC] || 0) + Number(x[k] || 0) }))
  const rdcs = Object.keys(by).filter(rd => by[rd]).sort((a, b) => by[b] - by[a] || a.localeCompare(b))
  const tot = rdcs.reduce((t, rd) => t + by[rd], 0)
  return (
    <HoverTable
      title={title}
      head={['RDC', label, '% OF TOTAL']}
      align={['left', 'right', 'right']}
      rows={rdcs.map(rd => [rd, kfmt(by[rd]), tot ? pctOf(by[rd], tot) : '—'])}
      foot={['Total', kfmt(tot), tot ? '100.0%' : '—']}
      note={`${rdcNote(k, st)}${mcs.length > 1 ? ` ${fmt(mcs.length)} MAJ_CATs added up.` : ''}`} />
  )
}

// a MAJ_CAT table figure with its RDC split on hover (a 0 has none)
function RdcCell({ r, k }) {
  const ctx = useContext(WhyCtx)
  const h = useHoverRect()
  const v = r[k]
  if (!ctx || v == null || !Number(v)) return kfmt(v)
  const mcs = r._group ? leafRows(r).map(x => x.MAJ_CAT) : [r.MAJ_CAT]
  const label = (RDC_COLS.find(([c]) => c === k) || [k, k])[1]
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close(true)} className="underline decoration-dotted decoration-sky-500 underline-offset-2 cursor-help">
      {kfmt(v)}
      {h.rect && createPortal(
        <FloatCard at={{ x: h.rect.left, y: h.rect.bottom, top: h.rect.top }} width={320} className="p-2">
          <RdcTable mcs={mcs} k={k} title={`${r.MAJ_CAT || 'All'}${r._group ? ` · ${fmt(mcs.length)} MAJ_CATs` : ''} · ${label} by RDC`} />
        </FloatCard>, document.body)}
    </span>
  )
}

function WhyCard({ scope, rect }) {
  const ctx = useContext(WhyCtx)
  const s = whyStats(scope, ctx)
  const many = scope.leaves.length > 1
  const v = verdictOf(s.nums, many, scope.grid)
  const room = !many && scope.grid === 'MJ' ? ctx.room[scope.leaves[0]?.MAJ_CAT] : null
  const neck = room?.status === 'ready' ? bottleneckOf(room.data, ctx.gridMeta) : null
  const w = 440
  const left = Math.max(8, Math.min(rect.left - 60, window.innerWidth - w - 8))
  const pos = window.innerHeight - rect.bottom < 400 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }
  const top = s.areas.filter(a => (a.SHARE || 0) >= 1).slice(0, 5)
  const lead = s.areas.find(a => a.k !== 'COVERED' && a.k !== 'OTHER')
  return (
    <div className="fixed z-[80] pointer-events-none bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug"
         style={{ left, width: w, ...pos }}>
      <div className="pb-1">
        <div className="font-semibold text-gray-800 truncate">Why stock was left · {scope.title}</div>
        <div className="mt-1.5 grid grid-cols-3 gap-2">
          <BigNum l="Stock left" v={s.nums.MSA_REM} sub={`of ${kfmt(s.nums.MSA_QTY)} MSA`} cls="text-pink-700" />
          <BigNum l="Stores still need" v={s.nums.REQ_REM} sub={scope.grid === 'MJ' ? 'MAJ_CAT requirement left' : 'MAJ_CAT need in this value'} cls="text-emerald-700" />
          <BigNum l={many ? 'Short store × MAJ_CAT' : 'Stores short'} v={s.nums.STORES_SHORT} />
        </div>
      </div>
      {scope.grid === 'MJ' && ctx.rdcSplit && s.nums.MSA_QTY > 0 && (
        <div className="px-3 py-2 border-b border-gray-100">
          <RdcTable mcs={scope.leaves.map(l => l.MAJ_CAT)} k="MSA_REM" title="MSA left by RDC" />
        </div>
      )}
      <div className="px-3 py-2 space-y-1.5">
        <div className={`font-medium ${TONE[v.tone]}`}>{v.text}</div>
        {v.tone === 'warn' && (s.pending ? (
          <div className="flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />
            {scope.grid === 'MJ' ? 'Loading the reasons of this run…' : `Working out the reasons for ${scope.grid} (first time takes up to ~30 s)…`}</div>
        ) : s.error ? (
          <div className="text-red-600">Reasons not available: {s.error}</div>
        ) : top.length > 0 && (
          <>
            <div className="text-gray-500">What stopped the {kfmt(s.nums.REQ_REM)} from shipping:</div>
            {top.map(a => <AreaLine key={a.k} a={a} />)}
            {s.areas.length > top.length && <div className="text-[10px] text-gray-400">+ {s.areas.length - top.length} more</div>}
            {lead && <div className="rounded bg-amber-50 border border-amber-100 px-2 py-1 text-amber-900"><b>First step:</b> {lead.act}</div>}
          </>
        ))}
        {s.nums.MSA_REM > 0 && neck && (
          <div className="pt-1.5 border-t border-gray-100 text-gray-700"><span className="text-gray-500">Grid holding the stock · </span><NeckText neck={neck} /></div>
        )}
        {s.nums.MSA_REM > 0 && room?.status === 'loading' && (
          <div className="flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Checking which grid holds the stock…</div>
        )}
      </div>
      <div className="px-3 py-1.5 border-t border-gray-100 text-[10px] text-indigo-600">Click the value for the full analysis — causes, grids{many ? '' : ', stores and options'}</div>
    </div>
  )
}

/* MSA_REM value: hover → card, click → analysis. */
function MsaRemCell({ r, grid = 'MJ' }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const timer = useRef(null)
  useEffect(() => () => clearTimeout(timer.current), [])
  if (!ctx || r == null) return kfmt(r?.MSA_REM)
  const scope = () => whyScope(r, grid)
  const enter = (e) => {
    const el = e.currentTarget
    clearTimeout(timer.current)
    timer.current = setTimeout(() => {
      const sc = scope()
      if (grid !== 'MJ') ctx.ensureGrid(grid, sc.leaves)
      else if (sc.leaves.length === 1) ctx.ensureRoom(sc.leaves[0].MAJ_CAT)
      setRect(el.getBoundingClientRect())
    }, 250)
  }
  const leave = () => { clearTimeout(timer.current); setRect(null) }
  return (
    <span onMouseEnter={enter} onMouseLeave={leave}
          onClick={(e) => { e.stopPropagation(); leave(); ctx.open(scope()) }}
          className="cursor-pointer underline decoration-dotted decoration-amber-500 underline-offset-2 hover:text-indigo-700">
      {kfmt(r.MSA_REM)}
      {rect && createPortal(<WhyCard scope={scope()} rect={rect} />, document.body)}
    </span>
  )
}

const CauseCell = ({ k, l }) => (l ? <span className="inline-flex items-center gap-1 whitespace-nowrap"><Swatch c={AREA_BY[k]?.c} />{l}</span> : '—')
const areaMix = (reasons, key) => {
  const m = {}
  ;(reasons || []).forEach(x => { const k = areaOf(x.REASON).k; m[k] = (m[k] || 0) + Number(x[key] || 0) })
  return m
}
const topOf = (m) => Object.entries(m).filter(e => e[1] > 0).sort((p, q) => q[1] - p[1])[0] || null

/* Analysis window: drag the title bar to move it; maximize / restore with the
   button or a double-click on the title bar. The title bar never leaves the
   screen. Place and size last for this opening only. Moved with a relative
   offset, not a transform: a transform would make the fixed-position popovers
   inside (column filters, column picker) position against the window. */
function ModalFrame({ onClose, head, children }) {
  const [max, setMax] = useState(false)
  const [off, setOff] = useState({ x: 0, y: 0 })
  const drag = useRef(null)
  useEffect(() => {
    const move = (e) => {
      const d = drag.current
      if (!d) return
      const dx = Math.max(80 - d.r.right, Math.min(window.innerWidth - 80 - d.r.left, e.clientX - d.sx))
      const dy = Math.max(-d.r.top, Math.min(window.innerHeight - 40 - d.r.top, e.clientY - d.sy))
      setOff({ x: d.ox + dx, y: d.oy + dy })
    }
    const up = () => { drag.current = null }
    window.addEventListener('mousemove', move)
    window.addEventListener('mouseup', up)
    return () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up) }
  }, [])
  const start = (e) => {
    if (max || e.button !== 0 || e.target.closest('button')) return
    drag.current = { sx: e.clientX, sy: e.clientY, ox: off.x, oy: off.y, r: e.currentTarget.parentElement.getBoundingClientRect() }
    e.preventDefault()
  }
  const toggle = () => { setMax(m => !m); setOff({ x: 0, y: 0 }) }
  return createPortal(
    <div className={`fixed inset-0 z-[60] flex items-center justify-center bg-gray-900/40 ${max ? '' : 'p-3'}`}
         onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div className={`bg-white shadow-2xl flex flex-col text-xs ${max ? 'w-screen h-screen' : 'rounded-xl w-full max-w-7xl max-h-[92vh]'}`}
           style={max ? undefined : { position: 'relative', left: off.x, top: off.y }}>
        <div onMouseDown={start} onDoubleClick={e => { if (!e.target.closest('button')) toggle() }}
             title={max ? 'Double-click to restore' : 'Drag to move · double-click to maximize'}
             className={`flex items-center gap-2 px-4 py-2.5 border-b border-gray-100 select-none ${max ? '' : 'cursor-move'}`}>
          {head}
          <button onClick={toggle} className="ml-auto p-1 rounded hover:bg-gray-100 text-gray-400 hover:text-gray-700" title={max ? 'Restore' : 'Maximize'}>
            {max ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
          </button>
          <button onClick={onClose} className="p-1 rounded hover:bg-gray-100 text-gray-400 hover:text-gray-700" title="Close (Esc)"><X className="w-4 h-4" /></button>
        </div>
        {children}
      </div>
    </div>,
    document.body,
  )
}

/* Full analysis. A stack, so a MAJ_CAT opened from a group's list can go back. */
function WhyModal({ stack, setStack, batchId }) {
  const ctx = useContext(WhyCtx)
  const scope = stack[stack.length - 1]
  const single = scope.leaves.length === 1
  const leaf = scope.leaves[0]
  const gridWise = single && scope.grid === 'MJ'
  // One MAJ_CAT opens on By grid (where the stock left sits); several, or a grid value, on What stopped it.
  const firstTab = gridWise ? 'grid' : 'summary'
  const [tab, setTab] = useState(firstTab)
  const [reason, setReason] = useState('')
  const [area, setArea] = useState('')
  const [openArea, setOpenArea] = useState(null)
  const [detail, setDetail] = useState(null)
  const close = useCallback(() => setStack([]), [setStack])
  useEffect(() => { setTab(firstTab); setReason(''); setArea(''); setOpenArea(null); setDetail(null) }, [scope.key]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (gridWise) ctx.ensureRoom(leaf.MAJ_CAT)
    if (single) {
      ctx.ensureFit(leaf.MAJ_CAT, 'MJ')
      if (scope.grid !== 'MJ') ctx.ensureFit(leaf.MAJ_CAT, scope.grid)
    }
  }, [scope.key]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (scope.grid !== 'MJ') ctx.ensureGrid(scope.grid, scope.leaves) }, [scope.key]) // eslint-disable-line react-hooks/exhaustive-deps
  // Options and stores of one MAJ_CAT (× value): read live, started on open.
  useEffect(() => {
    if (!single) return
    let alive = true
    setDetail({ status: 'loading' })
    msaAllocReviewAPI.whyDetail({ batch_id: batchId, maj_cat: leaf.MAJ_CAT, grid: scope.grid,
                                  ...(scope.grid !== 'MJ' ? { grid_val: leaf.GRID_VAL } : {}) })
      .then(r => { if (alive) setDetail({ status: 'ready', data: r.data?.data }) })
      .catch(e => { if (alive) setDetail({ status: 'error', error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [scope.key]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [close])

  const s = whyStats(scope, ctx)
  const many = scope.leaves.length > 1
  const v = verdictOf(s.nums, many, scope.grid)
  const unit = scope.grid === 'MJ' ? 'MAJ_CATs' : `${scope.grid} values`
  const room = gridWise ? ctx.room[leaf.MAJ_CAT] : null
  const roomData = room?.status === 'ready' ? room.data : room?.status === 'error' ? { grids: [] } : null
  const neck = roomData ? bottleneckOf(roomData, ctx.gridMeta) : null
  const pickReason = (a) => {
    setReason(r => (r === a.key ? '' : a.key))
    setTab(single ? 'options' : 'list')
  }
  const pickArea = (k) => { setArea(k); setTab(single ? 'stores' : 'list') }
  const areaDef = area ? AREA_BY[area] : null

  // Group view: per leaf its numbers and main cause.
  const leafRows = useMemo(() => {
    if (!many) return []
    const sel = {}
    if (reason) s.rows.forEach(x => {
      if (`${x.STAGE}|${x.REASON}` !== reason) return
      const k = `${x.MAJ_CAT}|${x.GRID_VAL}`
      sel[k] = (sel[k] || 0) + Number(x.REQ_QTY || 0)
    })
    return scope.leaves.map(l => {
      const lk = `${l.MAJ_CAT}|${l.GRID_VAL ?? ''}`
      const m = s.byLeaf[lk] || {}
      const t = topOf(m)
      return { ...l, NAME: scope.grid === 'MJ' ? l.MAJ_CAT : l.GRID_VAL, MJ_NEED: mjReqOf(l), MJ_SHORT: mjShortOf(l),
               CAUSE: t ? AREA_BY[t[0]].l : '', CAUSE_K: t?.[0], CAUSE_Q: t ? t[1] : null,
               AREA_SEL: area ? (m[area] || 0) : null,
               REQ_SEL: reason ? (sel[`${l.MAJ_CAT}|${l.GRID_VAL}`] ?? sel[`${l.MAJ_CAT}|`] ?? 0) : null }
    }).filter(l => (!area || l.AREA_SEL > 0) && (!reason || l.REQ_SEL > 0))
  }, [many, s.rows, s.byLeaf, scope, reason, area])

  const reasonOf = (row) => (reason ? (row.REASONS || []).find(x => `${x.STAGE}|${x.REASON}` === reason) : null)
  const optRows = useMemo(() => {
    const o = detail?.data?.options || []
    return o.map(r => {
      const m = areaMix(r.REASONS, 'REQ')
      const ta = r.TOP_REASON ? areaOf(r.TOP_REASON).k : null
      return { ...r, REQ_SEL: reasonOf(r)?.REQ ?? null, AREA_REQ: area ? (m[area] || 0) : null,
               CAUSE: ta ? AREA_BY[ta].l : '', CAUSE_K: ta,
               TOP: r.TOP_REASON ? reasonInfo(r.TOP_REASON).label : '', WHERE: r.IN_ALLOC ? 'Yes' : 'No' }
    }).filter(r => (!area || r.AREA_REQ > 0) && (!reason || r.REQ_SEL != null))
  }, [detail, reason, area]) // eslint-disable-line react-hooks/exhaustive-deps
  const storeRows = useMemo(() => {
    const o = detail?.data?.stores || []
    return o.map(r => {
      const m = areaMix(r.REASONS, 'MJ')
      const t = topOf(m)
      return { ...r, MJ_REQ_REM: r.MJ_REQ_REM ?? r.REQ_REM, CAUSE: t ? AREA_BY[t[0]].l : '', CAUSE_K: t?.[0], CAUSE_Q: t ? t[1] : null,
               AREA_SEL: area ? (m[area] || 0) : null, REQ_SEL: reasonOf(r)?.REQ ?? null,
               TOP: r.TOP_REASON ? reasonInfo(r.TOP_REASON).label : '' }
    }).filter(r => (!area || r.AREA_SEL > 0) && (!reason || r.REQ_SEL != null))
  }, [detail, reason, area]) // eslint-disable-line react-hooks/exhaustive-deps

  const selLabel = reason ? reasonInfo(reason.split('|').slice(1).join('|')).label : ''
  const selCol = reason ? [{ k: 'REQ_SEL', l: 'OPTION REQ · THIS RULE', num: true, tip: `Option-level requirement held back by "${selLabel}".` }] : []
  const areaCol = areaDef ? [{ k: 'AREA_SEL', l: `NEED HELD · ${areaDef.l}`, num: true, cls: 'font-semibold', tip: `Requirement still needed (MAJ_CAT basis) held back by "${areaDef.l}".` }] : []
  const causeCol = { k: 'CAUSE', l: 'MAIN CAUSE', render: r => <CauseCell k={r.CAUSE_K} l={r.CAUSE} /> }
  const ruleCell = (r) => (r.TOP_REASON ? <span className="inline-flex items-center gap-1"><StageBadge stage={r.TOP_STAGE} />{r.TOP}</span> : '—')
  const optCols = [
    { k: 'GEN_ART_NUMBER', l: 'GEN_ART', render: r => <>{r.GEN_ART_NUMBER}<ArticleImageButton ga={r.GEN_ART_NUMBER} clr={r.CLR} /></> }, { k: 'CLR', l: 'CLR' },
    { k: 'GEN_ART_DESC', l: 'DESC', cls: 'max-w-[220px] truncate' },
    { k: 'MSA', l: 'MSA', num: true, tip: 'MSA of the option at run time (the same pool figure on every store).' },
    { k: 'USED', l: 'USED', num: true, tip: 'Σ POOL_CONSUMED of the option this run.' },
    { k: 'MSA_LEFT', l: 'STOCK LEFT', num: true, cls: 'font-semibold' },
    { k: 'SHIP', l: 'SHIP', num: true }, { k: 'STORES_SHIPPED', l: 'STORES SHIPPED', num: true },
    { k: 'STORES_BLOCKED', l: 'STORES HELD BACK', num: true, tip: 'Stores where the option had requirement that was not filled (listing gate or allocator).' },
    { k: 'MJ_HELD', l: 'STORE NEED HELD (MJ)', num: true, cls: 'font-semibold', tip: 'The short stores\' MAJ_CAT requirement left that this option held back: each store\'s MJ_REQ_REM shared over its held-back options by the requirement each held. With the stores that had no option, the options add up to the requirement still needed.' },
    ...areaCol.map(c => ({ ...c, k: 'AREA_REQ', l: `OPTION REQ · ${areaDef.l}`, cls: '', tip: `Option-level requirement held back by "${areaDef.l}".` })),
    ...selCol,
    causeCol,
    { k: 'TOP', l: 'MAIN RULE', render: ruleCell },
    { k: 'WHERE', l: 'REACHED ALLOCATOR', tip: 'Yes: the option reached the allocation engine in at least one store; other stores may still have been held back at a listing gate. No: every store was held back before allocation.' },
    { k: 'REQ_BLOCKED', l: 'OPTION REQ HELD', num: true, tip: 'Σ the option\'s own requirement held back in those stores (listing: OPT_REQ_ROD / OPT_REQ; allocator: SZ_REQ − SHIP). Option-level: adds up to more than the MAJ_CAT need.' },
  ]
  const storeCols = [
    { k: 'WERKS', l: 'STORE', cls: 'font-medium' }, { k: 'ST_NAME', l: 'STORE NAME' }, { k: 'RDC', l: 'RDC' },
    { k: 'REQ_OP', l: 'PLAN (REQ_OP)', num: true }, { k: 'SHIP_QTY', l: 'SHIP', num: true },
    { k: 'MJ_REQ_REM', l: 'STILL NEEDED (MJ)', num: true, cls: 'font-semibold', tip: scope.grid === 'MJ' ? 'The store\'s MAJ_CAT requirement left (MJ_REQ_REM).' : 'The store\'s MAJ_CAT requirement left, its share in this value (MJ split).' },
    ...areaCol,
    causeCol,
    { k: 'CAUSE_Q', l: 'HELD BY MAIN CAUSE', num: true },
    { k: 'TOP', l: 'MAIN RULE', render: ruleCell },
    { k: 'OPTS_BLOCKED', l: 'OPTIONS HELD BACK', num: true },
    ...selCol,
  ]
  const listCols = [
    { k: 'NAME', l: scope.grid === 'MJ' ? 'MAJ_CAT' : scope.grid, cls: 'font-medium text-indigo-700' },
    { k: 'MSA_QTY', l: 'MSA', num: true }, { k: 'MSA_REM', l: 'STOCK LEFT', num: true, cls: 'font-semibold' },
    { k: 'REQ_OP', l: 'PLAN (REQ_OP)', num: true }, { k: 'SHIP_QTY', l: 'SHIP', num: true },
    { k: 'MJ_NEED', l: 'STILL NEEDED (MJ)', num: true, cls: 'font-semibold' }, { k: 'MJ_SHORT', l: 'STORES SHORT', num: true },
    ...areaCol,
    causeCol,
    { k: 'CAUSE_Q', l: 'HELD BY MAIN CAUSE', num: true },
    ...selCol,
  ]
  const openLeaf = (l) => setStack(st => [...st, whyScope(l, scope.grid)])
  const tabs = [
    ['summary', 'What stopped it'],
    ...(gridWise ? [['grid', 'By grid · where the stock sits']] : []),
    ...(many ? [['list', `${unit} · ${scope.leaves.length}`]] : []),
    ...(single ? [['stores', 'Stores'], ['options', 'Options'], ['arts', 'MSA articles']] : []),
    ['reasons', `Option rules · ${s.reasons.length}`],
    ...(s.rdc.length ? [['rdc', `RDC · ${s.rdc.length}`]] : []),
  ]
  const loadingDetail = (
    <Loading text="Reading the run's listing and allocation for this MAJ_CAT (about 10–30 s the first time)…" />
  )
  const th = 'px-2 py-1.5 text-[10px] uppercase tracking-wider text-gray-500'
  // Option rules and RDC tabs: text fields for the shared table's filters, sort and CSV.
  const ruleRows = (s.reasons || []).map(a => {
    const info = reasonInfo(a.REASON)
    const ak = areaOf(a.REASON).k
    return { ...a, _info: info, _ak: ak, RULE: info.label, STAGE_L: STAGE_LABEL[a.STAGE] || a.STAGE, CAUSE: AREA_BY[ak].l,
             WHAT: info.fix ? `${info.why} Check: ${info.fix}` : info.why,
             N_ST: many ? a.STORE_OPTS : a.STORES, N_OPT: many ? a.MAJCATS : a.OPTS }
  })
  const ruleCols = [
    { k: 'RULE', l: 'RULE', render: a => <><div className="font-semibold text-gray-800">{a.RULE}</div><div className="text-[10px] font-mono text-gray-400 break-all">{a.REASON}</div></> },
    { k: 'STAGE_L', l: 'STAGE', render: a => <HoverTip label={STAGE_LABEL[a.STAGE]} tip={STAGE_TIP[a.STAGE]}><StageBadge stage={a.STAGE} /></HoverTip> },
    { k: 'CAUSE', l: 'CAUSE', render: a => <CauseCell k={a._ak} l={a.CAUSE} /> },
    { k: 'WHAT', l: 'WHAT IT MEANS · WHAT TO CHECK', cls: 'text-gray-600 min-w-[260px]',
      render: a => <><div className="whitespace-pre-line">{a._info.why}</div>{a._info.fix && <div className="mt-0.5 text-indigo-700">Check: {a._info.fix}</div>}</> },
    { k: 'REQ_QTY', l: 'OPTION REQ HELD', num: true,
      render: a => <>{kfmt(a.REQ_QTY)}<div className="h-1 mt-1 rounded bg-gray-100"><div className={`h-1 rounded ${a.STAGE === 'LISTING' ? 'bg-sky-400' : 'bg-orange-400'}`} style={{ width: `${Math.max(2, a.SHARE || 0)}%` }} /></div></> },
    { k: 'SHARE', l: 'SHARE', num: true, pct: true },
    { k: 'N_ST', l: many ? 'STORE-OPTIONS' : 'STORES', num: true },
    { k: 'N_OPT', l: many ? unit.toUpperCase() : 'OPTIONS', num: true },
    { k: 'MSA_QTY', l: 'MSA IN THESE OPTIONS', num: true },
  ]
  const rdcCols = [
    { k: 'RDC', l: 'RDC', cls: 'font-semibold' }, { k: 'MSA_ALL', l: 'MSA', num: true },
    { k: 'MSA_LEFT', l: 'MSA LEFT', num: true, cls: 'font-semibold' }, { k: 'STORES', l: 'ITS STORES', num: true },
    { k: 'SHORT', l: 'SHORT', num: true }, { k: 'REQ_LEFT', l: 'THEIR REQ LEFT (MJ)', num: true },
  ]

  return (
    <ModalFrame onClose={close} head={<>
      {stack.length > 1 && (
        <button onClick={() => setStack(st => st.slice(0, -1))} className="p-1 rounded hover:bg-gray-100 text-gray-500" title="Back"><ArrowLeft className="w-4 h-4" /></button>
      )}
      <HelpCircle className="w-4 h-4 text-amber-500" />
      <div className="min-w-0">
        <div className="text-sm font-semibold text-gray-900 truncate">Why stock was left · {scope.title}</div>
        <div className="text-[11px] text-gray-500">Stock left in the warehouse against what the stores still need (MAJ_CAT basis) — from the run's listing gates and allocation engine{scope.grid !== 'MJ' ? ` · grid ${scope.grid}` : ''}</div>
      </div>
    </>}>
      <div className="px-4 py-2 space-y-1.5 border-b border-gray-100 bg-gray-50/60">
        <WhyNumbers n={s.nums} />
        <div className={`font-medium ${TONE[v.tone]}`}>{v.text}</div>
      </div>
      <div className="flex flex-wrap items-center gap-1 px-4 border-b border-gray-200">
        {tabs.map(([k, l]) => (
          <button key={k} onClick={() => setTab(k)}
                  className={`px-3 py-1.5 -mb-px border-b-2 ${tab === k ? 'border-indigo-600 text-indigo-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>{l}</button>
        ))}
        <span className="ml-auto inline-flex gap-1">
          {areaDef && (
            <span className="inline-flex items-center gap-1 my-1 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">
              <Swatch c={areaDef.c} />Cause: {areaDef.l}<button onClick={() => setArea('')}><X className="w-3 h-3" /></button>
            </span>
          )}
          {reason && (
            <span className="inline-flex items-center gap-1 my-1 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">
              Rule: {selLabel}<button onClick={() => setReason('')}><X className="w-3 h-3" /></button>
            </span>
          )}
        </span>
      </div>
      <div className="flex-1 overflow-auto p-3 min-h-[240px]">
        {tab === 'summary' && (
          <div className="space-y-3">
            {gridWise && s.nums.MSA_REM > 0 && (
              <div className="rounded-lg border border-orange-100 bg-orange-50/40 px-3 py-2 text-[12px] text-gray-700">
                <div className="font-semibold text-gray-900 mb-0.5">Where the {kfmt(s.nums.MSA_REM)} stock left sits — which grid holds it</div>
                {!roomData ? <span className="inline-flex items-center gap-1 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Checking every grid of {leaf.MAJ_CAT}…</span>
                  : neck ? <><NeckText neck={neck} /> <button onClick={() => setTab('grid')} className="text-indigo-600 hover:underline whitespace-nowrap">By grid →</button></>
                  : 'No checked grid holds it back — every grid has room for it; the causes below are the rules that stopped it.'}
                {neck?.others?.length > 0 && <div className="text-[11px] text-gray-500 mt-0.5">Also no room: {neck.others.map(g => `${g.grid} ${kfmt(g.NO_ROOM)}`).join(' · ')}</div>}
              </div>
            )}
            {s.pending ? <Loading text="Loading the causes…" /> : s.error ? (
              <div className="text-red-600 py-4">Reasons not available: {s.error}</div>
            ) : s.areas.length === 0 ? (
              <div className="text-gray-500 py-2">{s.nums.REQ_REM > 0 ? 'No cause recorded for the requirement still needed.' : 'Nothing is still needed here — the stores got their plan, so the stock left is more than they need.'}</div>
            ) : (
              <div className="space-y-1.5">
                <div className="text-[11px] text-gray-500">
                  What stopped the <b>{kfmt(s.nums.REQ_REM)}</b> the stores still need{scope.grid !== 'MJ' ? ' (their MAJ_CAT need, shared to this value)' : ''} from shipping.
                  {' '}Each short store's need is shared over the rules that held its options back, in proportion to what each rule held — so the rows add up to the need. Click a row for its rules.
                </div>
                <table className="w-full">
                  <thead className="bg-gray-50">
                    <tr>
                      <th className={`${th} text-left`}>Cause</th><th className={`${th} text-left w-[30%]`}>What happened</th>
                      <th className={`${th} text-left w-[22%]`}>What to do</th><th className={`${th} text-right`}>Need held back</th>
                      <th className={`${th} text-right`}>Share</th><th className={`${th} text-left`}>Grid named</th>
                      <th className={`${th} text-right`}>{many ? 'Store × MAJ_CAT' : 'Stores'}</th><th className={th} />
                    </tr>
                  </thead>
                  <tbody>
                    {s.areas.map(a => (
                      <Fragment key={a.k}>
                        <tr onClick={() => setOpenArea(o => (o === a.k ? null : a.k))}
                            className={`border-t border-gray-100 align-top cursor-pointer hover:bg-indigo-50 ${openArea === a.k ? 'bg-indigo-50/60' : ''}`}>
                          <td className="px-2 py-1.5">
                            <span className="inline-flex items-center gap-1.5 font-semibold text-gray-800">
                              {openArea === a.k ? <ChevronDown className="w-3 h-3 text-gray-400" /> : <ChevronRight className="w-3 h-3 text-gray-400" />}
                              <Swatch c={a.c} />{a.l}
                            </span>
                            <div className="pl-[30px] text-[10px] text-gray-400">{a.reasons.length} rule{a.reasons.length === 1 ? '' : 's'}</div>
                          </td>
                          <td className="px-2 py-1.5 text-gray-600">{a.what}</td>
                          <td className="px-2 py-1.5 text-indigo-700">{a.act}</td>
                          <td className="px-2 py-1.5 text-right font-mono font-semibold" title={fmt(a.MJ)}>
                            {kfmt(a.MJ)}
                            <div className="h-1 mt-1 rounded bg-gray-100"><div className="h-1 rounded" style={{ width: `${Math.max(2, a.SHARE || 0)}%`, background: a.c }} /></div>
                          </td>
                          <td className="px-2 py-1.5 text-right font-mono">{pct(a.SHARE)}</td>
                          <td className="px-2 py-1.5">{a.grids.length ? a.grids.map(([g, q]) => <div key={g} className="whitespace-nowrap"><b>{g}</b> <span className="font-mono">{kfmt(q)}</span></div>) : <span className="text-gray-300">—</span>}</td>
                          <td className="px-2 py-1.5 text-right font-mono" title="A store can be held back by more than one rule of a cause; this is the biggest rule's count.">{kfmt(a.STORES)}</td>
                          <td className="px-2 py-1.5 text-right">
                            <button onClick={(e) => { e.stopPropagation(); pickArea(a.k) }} className="text-indigo-600 hover:underline whitespace-nowrap">{single ? 'Stores' : unit} →</button>
                          </td>
                        </tr>
                        {openArea === a.k && a.reasons.map(r => {
                          const info = reasonInfo(r.REASON)
                          return (
                            <tr key={r.REASON} className="bg-gray-50/70 text-[11px] align-top">
                              <td className="pl-9 pr-2 py-1">
                                <div className="flex items-center gap-1"><StageBadge stage={r.STAGE} /><span className="font-semibold text-gray-800">{info.label}</span></div>
                                <div className="font-mono text-[10px] text-gray-400 break-all">{r.REASON}</div>
                              </td>
                              <td colSpan={2} className="px-2 py-1 text-gray-600 whitespace-pre-line">{info.why}{info.fix && <div className="mt-0.5 text-indigo-700">Check: {info.fix}</div>}</td>
                              <td className="px-2 py-1 text-right font-mono" title={fmt(r.MJ)}>{kfmt(r.MJ)}</td>
                              <td className="px-2 py-1 text-right font-mono">{pct(s.attrTotal ? r.MJ / s.attrTotal * 100 : null)}</td>
                              <td />
                              <td className="px-2 py-1 text-right font-mono">{kfmt(r.STORES)}</td>
                              <td />
                            </tr>
                          )
                        })}
                      </Fragment>
                    ))}
                    <tr className="border-t border-indigo-100 bg-indigo-50/60 font-semibold">
                      <td className="px-2 py-1.5" colSpan={3}>Total — what the stores still need</td>
                      <td className="px-2 py-1.5 text-right font-mono" title={fmt(s.attrTotal)}>{kfmt(s.attrTotal)}</td>
                      <td className="px-2 py-1.5 text-right font-mono">{s.attrTotal ? '100%' : ''}</td>
                      <td colSpan={3} />
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
            {s.rdc.length > 0 && s.nums.MSA_REM > 0 && (
              <div className="text-[11px] text-gray-600">
                <span className="text-gray-500">Stock left by RDC: </span>
                {s.rdc.slice(0, 4).map(d => `${d.RDC} ${kfmt(d.MSA_LEFT)} (its stores short ${kfmt(d.REQ_LEFT)})`).join(' · ')}
                {' '}<button onClick={() => setTab('rdc')} className="text-indigo-600 hover:underline">RDC →</button>
              </div>
            )}
          </div>
        )}
        {tab === 'grid' && (
          <GridRoomView data={roomData} meta={ctx.gridMeta} mc={leaf.MAJ_CAT} batchId={batchId}
                        onOpenValue={(r, g) => setStack(st => [...st, whyScope({ ...r, MAJ_CAT: leaf.MAJ_CAT }, g)])} />
        )}
        {tab === 'reasons' && (s.pending ? <Loading text="Loading the reasons…" /> : s.error ? (
          <div className="text-red-600 py-4">Reasons not available: {s.error}</div>
        ) : s.reasons.length === 0 ? (
          <div className="text-gray-500 py-4">No option with MSA and store requirement was held back here — the MSA left sits in options no short store asked for{s.rdc.length ? ', or at an RDC whose stores are not short (see RDC)' : ''}.</div>
        ) : (
          <div className="space-y-2">
            <div className="text-[11px] text-gray-500">
              Option level, for the detail behind "What stopped it": each rule with the options' own requirement it held back (an option asks for its own MBQ), so these add up to more than the MAJ_CAT need; read them as shares.
              {' '}Click a rule for the {single ? 'options and stores' : unit} behind it.
            </div>
            <ReviewTable key={`why-rules|${scope.key}`} tableId="why-rules" rows={ruleRows} columns={ruleCols}
                         onRowClick={pickReason} rowKey={a => a.key} activeKey={reason || null} unit="rules"
                         csvName={`why_stock_left_${batchId}_rules`} maxHeight="58vh" />
          </div>
        ))}
        {tab === 'rdc' && (
          <div className="space-y-2">
            <div className="text-[11px] text-gray-500">Where the MSA left sits. MSA left = the RDC's run-time MSA − what the run drew from it. Stores can draw on another RDC's stock, so this shows the imbalance, not a blocking rule.</div>
            <div className="max-w-3xl">
              <ReviewTable key={`why-rdc|${scope.key}`} tableId="why-rdc" rows={s.rdc} columns={rdcCols} rowKey={d => d.RDC}
                           unit="RDCs" totals={n => `Total · ${n}`} csvName={`why_stock_left_${batchId}_rdc`} maxHeight="50vh" />
            </div>
          </div>
        )}
        {tab === 'list' && (
          <ReviewTable key={`why-list|${scope.key}|${reason}|${area}`} tableId="why-list" rows={leafRows} columns={listCols}
                       onRowClick={openLeaf} rowKey={r => `${r.MAJ_CAT}|${r.GRID_VAL ?? ''}`} unit={unit}
                       totals={n => `Total · ${n}`} defaultSort={{ k: area ? 'AREA_SEL' : reason ? 'REQ_SEL' : 'MSA_REM', dir: 'desc' }}
                       csvName={`why_stock_left_${batchId}_list`} maxHeight="58vh" />
        )}
        {tab === 'arts' && <MsaArticles fit={ctx.fit[`${leaf.MAJ_CAT}|${scope.grid}`]} leaf={leaf} grid={scope.grid} batchId={batchId} />}
        {(tab === 'options' || tab === 'stores') && (!detail || detail.status === 'loading' ? loadingDetail : detail.status === 'error' ? (
          <div className="text-red-600 py-4">Could not read the options and stores: {detail.error}</div>
        ) : tab === 'options' ? (
          <ReviewTable key={`why-opt|${scope.key}|${reason}|${area}`} tableId="why-options-mj" rows={optRows} columns={optCols}
                       rowKey={r => `${r.GEN_ART_NUMBER}|${r.CLR}`} unit="options" totals={n => `Total · ${n} options`}
                       defaultSort={{ k: area ? 'AREA_REQ' : reason ? 'REQ_SEL' : 'MJ_HELD', dir: 'desc' }} cap={800}
                       csvName={`why_stock_left_${batchId}_${leaf.MAJ_CAT}_options`} maxHeight="58vh"
                       emptyText="No option with MSA was held back here" />
        ) : (
          <ReviewTable key={`why-st|${scope.key}|${reason}|${area}`} tableId="why-stores-mj" rows={storeRows} columns={storeCols}
                       rowKey={r => r.WERKS} unit="stores" totals={n => `Total · ${n} stores`}
                       defaultSort={{ k: area ? 'AREA_SEL' : reason ? 'REQ_SEL' : 'MJ_REQ_REM', dir: 'desc' }}
                       csvName={`why_stock_left_${batchId}_${leaf.MAJ_CAT}_stores`} maxHeight="58vh" />
        ))}
      </div>
    </ModalFrame>
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   By grid — which grid has no room for the MSA left. For every grid of the
   MAJ_CAT (national value rows of the build), the MSA left is split into:
   fits a need (≤ the value's requirement left), more than the value needs,
   plan already full (REQ_OP > 0, nothing left to fill), no plan (REQ_OP = 0),
   attribute blank, not listed. A grid the allocator checks (Primary, or
   Secondary with sec_cap_applicable) cannot send stock into a value with no
   room, so its "no room" share is stock that grid holds back. The requirement
   left is split the same way: part has stock left in the same value, the rest
   has none (a mix gap).
───────────────────────────────────────────────────────────────────────── */
const ROOM_PARTS = [
  { k: 'FITS', l: 'Fits a need', c: '#1baf7a', tip: 'Stock left in values whose stores still need it, up to that need.' },
  { k: 'EXTRA', l: 'More than the value needs', c: '#eda100', tip: 'Stock left beyond what the stores still need in that value.' },
  { k: 'FULL', l: 'Plan already full', c: '#eb6834', tip: 'Values whose store plan is already met — requirement left 0.' },
  { k: 'NO_PLAN', l: 'No plan', c: '#e87ba4', tip: 'Values no store has a plan for (REQ_OP 0, grid MBQ 0).' },
  { k: 'BLANK', l: 'Attribute blank', c: '#6250d6', tip: 'Articles with no value for the grid\'s attribute.' },
  { k: 'NOT_LISTED', l: 'Not listed', c: '#9ca3af', tip: 'MSA of articles no store\'s listing has.' },
]
const ROOM_STATUS = {
  BOTH: { l: 'Needs stock · has stock', cls: 'bg-emerald-50 text-emerald-700',
          what: () => 'Stock and need are both here — BLOCKED BY shows the rule that stopped it; click the value for its stores and options.' },
  NEED_NO_STOCK: { l: 'Needs stock · none left', cls: 'bg-red-50 text-red-700',
          what: () => 'Stores still need this, but no stock of it is left — buy or move stock in.' },
  FULL: { l: 'Plan full', cls: 'bg-amber-50 text-amber-800',
          what: (g, on) => (on ? `Stores already hold what the plan allows for this ${g}. To send more, raise this value's plan (MBQ) or the grid's cap % in Grid Builder.` : 'Plan met here, but this grid is not checked — it does not stop dispatch.') },
  NO_PLAN: { l: 'No plan', cls: 'bg-orange-50 text-orange-800',
          what: (g, on) => (on ? `No store has a plan for this ${g} (MBQ 0), so the allocator cannot send it. Set a display / sales plan for it in the grid.` : 'No plan here, but this grid is not checked — it does not stop dispatch.') },
  BLANK: { l: 'Attribute blank', cls: 'bg-violet-50 text-violet-700',
          what: (g, on) => (on ? `These articles have no ${g} value, so the allocator blocks them. Fill ${g} in the product master.` : `No ${g} value; this grid is not checked.`) },
  NOT_LISTED: { l: 'Not listed', cls: 'bg-gray-100 text-gray-600',
          what: () => 'No store\'s listing has these articles — list them in the stores that should sell them.' },
  MET: { l: 'Done', cls: 'bg-gray-50 text-gray-500', what: () => 'Nothing left and nothing needed.' },
  NONE: { l: '—', cls: 'bg-gray-50 text-gray-400', what: () => 'No plan and no stock left.' },
}
// The allocator checks a grid for a MAJ_CAT when Grid Builder enforces it
// (Primary, or Secondary with sec_cap_applicable) AND the run applied it to the
// MAJ_CAT (GH_<grid> = 1 on the run's listing; null = flag not on the snapshot).
const gridChecked = (m) => !!m && (m.group === 'Primary' || m.sec_cap === true)
const gridCheckLabel = (m, grid, applies) => {
  if (applies === false) return 'Not applied here'
  if (grid === 'MJ' || m?.group === 'Primary') return 'Checked · primary'
  if (m?.sec_cap) return `Checked · cap ${Math.round(m.sec_cap_pct || 130)}%`
  return 'Not checked'
}

// The grid's own need of each value (REQ_REM: plan − stock − shipped; MJ: the
// MAJ_CAT's) — the same need that caps COULD STILL GO (2026-10-28).
function roomOf(rows) {
  const t = { MSA_LEFT: 0, REQ_LEFT: 0, REQ_NO_STOCK: 0, values: [] }
  ROOM_PARTS.forEach(r => { t[r.k] = 0 })
  rows.forEach(r => {
    const left = Math.max(Number(r.MSA_REM || 0), 0)
    const need = Math.max(Number(r.REQ_REM || 0), 0)
    const plan = Number(r.REQ_OP || 0)
    let status
    if (r.GRID_VAL === '(NOT LISTED)') status = 'NOT_LISTED'
    else if (r.GRID_VAL === '(BLANK)') status = 'BLANK'
    else if (plan <= 0) status = left > 0 ? 'NO_PLAN' : 'NONE'
    else if (need <= 0) status = left > 0 ? 'FULL' : 'MET'
    else status = left > 0 ? 'BOTH' : 'NEED_NO_STOCK'
    const fit = status === 'BOTH' ? Math.min(left, need) : 0
    t.MSA_LEFT += left
    t.REQ_LEFT += need
    t.FITS += fit
    t.REQ_NO_STOCK += need - fit
    if (status === 'BOTH') t.EXTRA += left - fit
    else if (t[status] !== undefined) t[status] += left
    t.values.push({ ...r, STATUS: status, LEFT: left, NEED: need, CAN_GO: fit, SHORT: Number(r.STORES_SHORT || 0) })
  })
  t.NO_ROOM = t.MSA_LEFT - t.FITS
  return t
}

function RoomBar({ t }) {
  const tot = t.MSA_LEFT || 1
  return (
    <div className="flex h-3 w-full min-w-[160px] rounded overflow-hidden bg-gray-100">
      {ROOM_PARTS.filter(r => t[r.k] > 0).map(r => (
        <div key={r.k} title={`${r.l}: ${fmt(t[r.k])} (${pct(t[r.k] / tot * 100)})`} style={{ width: `${t[r.k] / tot * 100}%`, background: r.c }} className="border-r border-white last:border-r-0" />
      ))}
    </div>
  )
}

// Every grid of a MAJ_CAT (GET /majcat) with its room split. Requirement on the
// MJ basis (a value's MJ split), so a grid's values add up to the MAJ_CAT's.
function roomGrids(data, meta) {
  if (!data) return []
  const mj = data.mj ? [{ grid: 'MJ', rows: [data.mj] }] : []
  return [...mj, ...(data.grids || [])].map(g => {
    const m = meta.find(x => x.grid === g.grid) || (g.grid === 'MJ' ? { group: 'Primary' } : null)
    const applies = data.applies ? data.applies[g.grid] : undefined
    return { grid: g.grid, attr: m?.attr || g.grid, meta: m, applies,
             checked: applies !== false && (g.grid === 'MJ' || gridChecked(m)), ...roomOf(g.rows) }
  })
}

const STUCK_LABEL = { BOTH: 'more than its stores need', FULL: 'plan full', NO_PLAN: 'no plan', BLANK: 'attribute blank', NOT_LISTED: 'not listed' }
// The checked grid with the most stock left that has no room: where that stock
// sits, and which of its values the stores still need.
function bottleneckOf(data, meta) {
  const ranked = roomGrids(data, meta).filter(g => g.checked && g.grid !== 'MJ' && g.NO_ROOM > 0).sort((a, b) => b.NO_ROOM - a.NO_ROOM)
  const g = ranked[0]
  if (!g) return null
  const stuck = g.values.map(x => ({ ...x, NOROOM: x.LEFT - x.CAN_GO })).filter(x => x.NOROOM >= 0.01 * g.NO_ROOM)
    .sort((a, b) => b.NOROOM - a.NOROOM).slice(0, 2)
  // Values the stores need more of than is left there.
  const needs = g.values.filter(x => x.NEED > x.LEFT).sort((a, b) => (b.NEED - b.LEFT) - (a.NEED - a.LEFT)).slice(0, 2)
  return { ...g, label: gridCheckLabel(g.meta, g.grid, g.applies), stuck, needs, others: ranked.slice(1, 3) }
}

function NeckText({ neck }) {
  return (
    <>
      <b>{neck.grid}</b> ({neck.label.toLowerCase()}): <b>{kfmt(neck.NO_ROOM)}</b> of the stock left has no room in this grid
      {neck.stuck.length > 0 && <> — it sits in {neck.stuck.map((x, i) => (
        <span key={x.GRID_VAL}>{i ? ', ' : ''}<b>{x.GRID_VAL}</b> {kfmt(x.NOROOM)} ({STUCK_LABEL[x.STATUS] || 'no room'})</span>
      ))}</>}
      {neck.needs.length > 0 && <>; the stores need {neck.needs.map((x, i) => (
        <span key={x.GRID_VAL}>{i ? ', ' : ''}<b>{x.GRID_VAL}</b> {kfmt(x.NEED)} (only {kfmt(x.LEFT)} stock left there)</span>
      ))}</>}.
    </>
  )
}

// Size-level fit of one grid value (GET /size-fit): could still go, the rule
// that stopped it, and what no store asked for in that size.
const blockOf = (f) => {
  const top = f?.REASONS?.[0]
  if (!top) return null
  const k = areaOf(top.REASON).k
  return { k, area: AREA_BY[k].l, rule: reasonInfo(top.REASON).label, q: top.QTY }
}
// The rules of a fit as a table for the hover card: step, cause, rule, qty, share.
const fitTip = (f, foot) => {
  const rs = (f?.REASONS || []).filter(x => x.QTY >= 0.5)
  if (!rs.length) return null
  const top = rs.slice(0, 10)
  const rest = rs.slice(10).reduce((t, x) => t + x.QTY, 0)
  const share = (q) => (f.FIT ? pct(q / f.FIT * 100) : '—')
  const rows = top.map(x => {
    const a = AREA_BY[areaOf(x.REASON).k]
    return [STAGE_LABEL[x.STAGE] || x.STAGE,
            <span key="c" className="inline-flex items-center gap-1"><Swatch c={a.c} />{a.l}</span>,
            reasonInfo(x.REASON).label, fmt(x.QTY), share(x.QTY)]
  })
  if (rest > 0) rows.push(['', '', `${rs.length - 10} more rules`, fmt(rest), share(rest)])
  return { head: ['Step', 'Cause', 'Rule', 'Qty', '% of could go'], num: [false, false, false, true, true], nowrap: [true, true],
           rows, total: ['', '', 'Could still go', fmt(f.FIT), '100%'], foot }
}
// Causes of a fit (its rules grouped by area), biggest first.
const fitCauses = (f) => {
  const m = {}
  ;(f?.REASONS || []).forEach(x => { const k = areaOf(x.REASON).k; m[k] = (m[k] || 0) + x.QTY })
  return Object.entries(m).sort((a, b) => b[1] - a[1])
}

function BlockCell({ r, name, foot }) {
  if (r.FIT == null) return <span className="text-gray-300">…</span>
  const b = blockOf(r._fit)
  if (!b) return <span className="text-gray-300">—</span>
  return (
    <HoverTip label={`What stopped ${fmt(r.FIT)} of ${name ?? r.GRID_VAL}`} tip={fitTip(r._fit, foot)}>
      <Swatch c={AREA_BY[b.k].c} /> <span className="font-medium text-gray-800">{b.area}</span>{' '}
      <span className="text-gray-500">· {b.rule}</span> <span className="font-mono text-gray-900 whitespace-nowrap">{kfmt(b.q)}</span>
    </HoverTip>
  )
}

/* MSA articles behind a MAJ_CAT or a grid value (GET /size-fit `variants`): each
   article size × RDC with its run-time MSA, pool used, stock left, the size need
   the allocator still had, and how the stock left splits (could still go, by
   rule / no store needs). The sums are checked against the build's row. */
const ART_NUMS = ['MSA', 'USED', 'LEFT', 'SIZE_NEED', 'LIST_NEED', 'FIT_SIZE', 'FIT_LISTING', 'FIT', 'OVER_PLAN', 'NOT_ASKED', 'NO_NEED']

function CheckLine({ label, got, want }) {
  const ok = Math.abs(got - want) < 1
  return (
    <span className={`inline-flex items-center gap-1 whitespace-nowrap ${ok ? 'text-emerald-700' : 'text-red-600'}`}>
      {label} <b className="font-mono">{kfmt(got)}</b>{ok ? ' ✓' : <> vs <b className="font-mono">{kfmt(want)}</b> (diff {fmt(got - want)})</>}
    </span>
  )
}

const warmed = new Set()   // batch|MAJ_CAT whose store rows the server already read

function MsaArticles({ fit, leaf, grid, batchId }) {
  const [by, setBy] = useState('size')
  const [drill, setDrill] = useState(null)   // {ga, clr, rdc, desc, v (VAR_ART, null = whole option)}
  const mc = leaf.MAJ_CAT
  // Read the MAJ_CAT's store rows once in the background, so a click opens at once.
  useEffect(() => {
    const k = `${batchId}|${mc}`
    if (fit?.status !== 'ready' || warmed.has(k)) return
    warmed.add(k)
    msaAllocReviewAPI.sizeFitDetail({ batch_id: batchId, maj_cat: mc }).catch(() => warmed.delete(k))
  }, [fit?.status, batchId, mc])
  const rows = useMemo(() => {
    if (fit?.status !== 'ready') return []
    const vs = (fit.data.variants || []).filter(v => grid === 'MJ' || v.VALS?.[grid] === leaf.GRID_VAL)
    const withBlock = (r) => {
      const b = blockOf(r)
      return { ...r, _fit: r, BLOCK: b ? `${b.area} · ${b.rule}` : '', BLOCK_Q: b ? b.q : 0 }
    }
    if (by === 'size') return vs.map(withBlock)
    const m = {}
    vs.forEach(v => {
      const k = `${v.GEN_ART_NUMBER}|${v.CLR}|${v.RDC}`
      const e = m[k] || (m[k] = { GEN_ART_NUMBER: v.GEN_ART_NUMBER, CLR: v.CLR, DESC: v.DESC, RDC: v.RDC, VAR_ART: k,
                                  SIZES: 0, _left: [], _r: {}, ...Object.fromEntries(ART_NUMS.map(n => [n, 0])) })
      ART_NUMS.forEach(n => { e[n] += Number(v[n] || 0) })
      e.SIZES += 1
      if (v.LEFT > 0) e._left.push(`${v.SZ || '?'}:${Math.round(v.LEFT)}`)
      ;(v.REASONS || []).forEach(x => { const rk = `${x.STAGE}|${x.REASON}`; e._r[rk] = (e._r[rk] || 0) + x.QTY })
    })
    return Object.values(m).map(e => withBlock({
      ...e, SZ: e._left.join(' '),
      REASONS: Object.entries(e._r).map(([rk, q]) => ({ STAGE: rk.split('|')[0], REASON: rk.split('|').slice(1).join('|'), QTY: q }))
        .sort((a, b) => b.QTY - a.QTY),
    }))
  }, [fit, grid, leaf, by])
  if (!fit || fit.status === 'loading') return <Loading text="Reading the MSA articles and matching them to the stores' size needs and plans (first time up to 2 minutes)…" />
  if (fit.status === 'error') return <div className="text-red-600 py-4">Not available: {fit.error}</div>
  const sum = (k) => rows.reduce((t, r) => t + Number(r[k] || 0), 0)
  const planOf = grid === 'MJ' ? `${leaf.MAJ_CAT} (MAJ_CAT)` : `${grid} ${leaf.GRID_VAL}`
  const cols = [
    { k: 'GEN_ART_NUMBER', l: 'GEN_ART', cls: 'font-medium', render: r => <>{r.GEN_ART_NUMBER}<ArticleImageButton ga={r.GEN_ART_NUMBER} clr={r.CLR} /></> }, { k: 'CLR', l: 'CLR' },
    { k: 'SZ', l: by === 'size' ? 'SIZE' : 'SIZES LEFT', cls: by === 'size' ? '' : 'max-w-[200px] truncate' },
    ...(by === 'option' ? [{ k: 'SIZES', l: 'SIZES', num: true }] : []),
    { k: 'DESC', l: 'DESC', cls: 'max-w-[220px] truncate' },
    { k: 'RDC', l: 'RDC', tip: fit.data.pooled ? 'ALL: this run drew stock across RDCs, so stock and need are matched over both RDCs.' : 'RDC of the stock.' },
    { k: 'MSA', l: 'MSA', num: true, tip: 'Run-time MSA of the article (FNL_Q, MSA snapshot).' },
    { k: 'USED', l: 'USED', num: true, tip: 'Σ POOL_CONSUMED of the article this run (alloc snapshot).' },
    { k: 'LEFT', l: 'STOCK LEFT', num: true, cls: 'font-semibold', tip: 'MSA − used.' },
    { k: 'SIZE_NEED', l: 'SIZE NEED (ALLOCATOR)', num: true, tip: 'Σ (SZ_REQ − SHIP) of the allocator rows of this article that were not filled — what stores that reached the allocator still asked for in this size.' },
    { k: 'LIST_NEED', l: 'NEED BEFORE ALLOC (EST.)', num: true, tip: 'Option requirement of stores the option never reached the allocator in (listing gate / not eligible), times this size\'s share of the option\'s size requirement. An estimate.' },
    { k: 'FIT', l: 'COULD STILL GO', num: true, cls: 'font-semibold',
      tip: `MIN(stock left, what the stores asked for within their need left in ${planOf}) — sizes stores asked for, only up to what their ${planOf} plan still lacks.` },
    { k: 'BLOCK', l: 'BLOCKED BY', why: true, sortVal: r => r.BLOCK_Q,
      render: r => <BlockCell r={r} name={`${r.GEN_ART_NUMBER} ${r.CLR}${by === 'size' && r.SZ ? ` ${r.SZ}` : ''}`}
                              foot="Click the row for store by store: what each store needed, what it got, and the rule on the rest." /> },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, tip: `Stock left no store needs in ${planOf}: PLAN MET + NOT ASKED.` },
    { k: 'OVER_PLAN', l: 'ASKED, PLAN MET', num: true, tip: `Asked for by stores (their options' size targets), but beyond their need left in ${planOf} — the plan is already met.` },
    { k: 'NOT_ASKED', l: 'NOT ASKED', num: true, tip: 'Stock left of the size beyond everything the stores asked for.' },
  ]
  const name = grid === 'MJ' ? leaf.MAJ_CAT : `${leaf.MAJ_CAT} · ${grid} ${leaf.GRID_VAL}`
  const open = (r) => setDrill({ ga: r.GEN_ART_NUMBER, clr: r.CLR, rdc: r.RDC, desc: r.DESC, v: by === 'size' ? r.VAR_ART : null })
  return (
    <div className="space-y-2">
      {drill && <ArticleDrill d={drill} mc={mc} batchId={batchId} grid={grid} back={name} onBack={() => setDrill(null)}
                              onPick={(v) => setDrill(x => ({ ...x, v }))} />}
      <div className={drill ? 'hidden' : 'space-y-2'}>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-gray-600">
        <span className="font-semibold text-gray-800">Check against the review row of {name}:</span>
        <CheckLine label="MSA" got={sum('MSA')} want={Number(leaf.MSA_QTY || 0)} />
        <CheckLine label="Used" got={sum('USED')} want={Number(leaf.POOL_USED || 0)} />
        <CheckLine label="Stock left" got={sum('LEFT')} want={Number(leaf.MSA_REM || 0)} />
        <span className="ml-auto inline-flex rounded border border-gray-200 overflow-hidden">
          {[['size', 'By size'], ['option', 'By option']].map(([v, l]) => (
            <button key={v} onClick={() => setBy(v)}
                    className={`px-2 py-0.5 ${by === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
          ))}
        </span>
      </div>
      <div className="text-[11px] text-gray-500">
        Stock left {kfmt(sum('LEFT'))} = could still go {kfmt(sum('FIT'))} + no store needs {kfmt(sum('NO_NEED'))} (asked, plan met {kfmt(sum('OVER_PLAN'))} · not asked {kfmt(sum('NOT_ASKED'))}) — on {planOf}'s plan
        {sum('LEFT') < 0 || rows.some(r => r.LEFT < 0) ? ' (articles that used more than their MSA row show a negative stock left)' : ''}.
        Sources: the run's MSA snapshot (FNL_Q per article and RDC) and allocation snapshot (POOL_CONSUMED, SZ_REQ, SHIP_QTY, SKIP_REASON).
        {' '}<b className="text-gray-700">Click a row</b> for its stores: what each needed, what it got, and the rule on the rest.
      </div>
      <ReviewTable key={`arts|${name}|${by}`} tableId={`why-arts-${by}`} rows={rows} columns={cols}
                   rowKey={r => `${r.VAR_ART}|${r.RDC}`} unit={by === 'size' ? 'article sizes' : 'options'}
                   totals={n => `Total · ${n}`} defaultSort={{ k: 'LEFT', dir: 'desc' }} cap={3000} onRowClick={open}
                   csvName={`msa_articles_${batchId}_${name.replace(/[^A-Za-z0-9_]+/g, '_')}_${by}`} maxHeight="58vh"
                   emptyText="No MSA article here" />
      </div>
    </div>
  )
}

/* The MAJ_CAT's MSA options or sizes over every RDC (GET /size-fit/national):
   MSA (by RDC), shipped, held, MSA left — the total is the MAJ_CAT's MSA left —
   the stores, what is still needed and the MAJ_CAT's could still go. An option
   opens store by store. Sizes are a grid of their own (the grid's MBQ chain with
   SZ as the dimension: plan, stock, need, shipped, MJ need left, PARAMETER); a
   size opens its stores (the plan store by store) or its options. */
const NAT_TABS = { _OPTIONS: 'Options', _SIZES: 'Sizes' }
const rdcCols = (rdcs, mine) => (rdcs || []).map(r => ({
  k: `MSA_${r}`, l: `MSA ${r}`, num: true, cls: r === mine ? 'text-indigo-700' : '',
  tip: `Run-time MSA at ${r}${r === mine ? ' — this store\'s RDC' : ''}.`,
}))
const withRdc = (r) => ({ ...r, ...Object.fromEntries(Object.entries(r.MSA_RDC || {}).map(([k, q]) => [`MSA_${k}`, q])) })
// Ageing of an option in MSA (user 2026-11-27: "add ageing in opt so that can easily understand ageing of art in msa";
// "for msa/rdc ageing consider vw_master_product"; 2026-12-09 "change age(days) formula Today-last GRC"): AGE = days
// since the option's LAST goods receipt (its first when there is no last), FIRST_GRC /
// LAST_GRC = the earliest first / latest last receipt of its articles (vw_master_product F_GRC_DATE / L_GRC_DATE),
// counted to today (IST); AGE_BAND here so the band can be filtered
const AGE_BANDS = [[30, '0–30 D', 'bg-emerald-50 text-emerald-700'], [60, '31–60 D', 'bg-lime-50 text-lime-700'],
                   [90, '61–90 D', 'bg-yellow-50 text-yellow-800'], [180, '91–180 D', 'bg-amber-50 text-amber-800'],
                   [365, '181–365 D', 'bg-orange-50 text-orange-800'], [Infinity, '> 1 YEAR', 'bg-red-50 text-red-700']]
const ageBandOf = (a) => (a == null || a === '' ? null : AGE_BANDS.find(b => Number(a) <= b[0]))
const withAge = (r) => ({ ...r, AGE_BAND: ageBandOf(r.AGE)?.[1] ?? null })
const fmtDay = (v) => {
  if (!v) return '—'
  const [y, m, d] = String(v).slice(0, 10).split('-').map(Number)
  return y && m && d ? new Date(y, m - 1, d).toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' }) : String(v)
}
const ageCols = (date) => {
  const asOf = ` Counted to ${date ? fmtDay(date) : 'today'} (IST) — as now, not as at the run.`
  return [
    { k: 'AGE', l: 'AGE (DAYS)', num: true, total: false, render: r => (r.AGE == null ? '—' : `${r.AGE} d`),
      tip: `Days since stock of the option last came in = today − LAST GRC (the latest L_GRC_DATE of its articles in the article master, vw_master_product; FIRST GRC when there is no last).${asOf} Blank (—) when the master has no receipt date for the option.` },
    { k: 'AGE_BAND', l: 'AGEING', sortVal: r => (r.AGE == null ? -1 : Number(r.AGE)),
      render: r => { const b = ageBandOf(r.AGE); return b ? <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${b[2]}`}>{b[1]}</span> : '—' },
      tip: 'Age band of the option: 0–30 · 31–60 · 61–90 · 91–180 · 181–365 days · over a year. Filter it to see only old stock.' },
    { k: 'FIRST_GRC', l: 'FIRST GRC', render: r => fmtDay(r.FIRST_GRC), sortVal: r => r.FIRST_GRC || '',
      tip: 'First goods receipt of the option: the earliest F_GRC_DATE of its articles (vw_master_product).' },
    { k: 'LAST_GRC', l: 'LAST GRC', render: r => (r.LAST_GRC ? `${fmtDay(r.LAST_GRC)}${r.LAST_GRC_DAYS != null ? ` · ${r.LAST_GRC_DAYS} d ago` : ''}` : '—'),
      sortVal: r => r.LAST_GRC || '', tip: `Last goods receipt of the option: the latest L_GRC_DATE of its articles (vw_master_product), and how long ago.${asOf}` },
  ]
}
const szKey = (v) => String(v ?? '').trim().toUpperCase()
const SZ_SRC = {
  STORE: 'Store curve', CO: 'Company curve', FULL: 'Full option (100%)', BESIDE_SIZES: 'A / NA beside sizes (0)',
  EVEN_N: 'Even (SZ_APPLICABLE N)', NONE: 'Not in the curve',
}
const SZ_CONT_TIP = 'The grid\'s MBQ chain with SZ as the dimension: per store ROUND(MAJ_CAT MBQ@100% × size CONT), CONT = the store\'s Master_CONT_SZ row, else the company (CO) row. A / NA (a full option): 100% in a MAJ_CAT without real sizes, 0 beside real sizes. SZ_APPLICABLE N: even over its sizes.'

function NationalOptions({ state, by, mc, batchId }) {
  const ctx = useContext(WhyCtx)
  const [size, setSize] = useState(null)
  const [sub, setSub] = useState('stores')       // a size: its stores or its options
  const [drill, setDrill] = useState(null)       // {ga, clr, desc, v (VAR_ART, null = whole option)}
  useEffect(() => { setSize(null); setDrill(null) }, [by, mc, batchId])
  const d = state?.status === 'ready' ? state.data : null
  const g = Math.round(d?.growth || 100)
  const rows = useMemo(() => {
    if (!d) return []
    if (by === 'size' && size != null && sub === 'stores') {
      const f = d.sz_fields || []
      return (d.sz_stores || []).filter(x => x[1] === size).map(x => {
        const r = Object.fromEntries(f.map((k, i) => [k, x[i]]))
        return { ...r, ST_NAME: ctx?.storeNames?.[r.WERKS] || '', SHARE_PCT: (r.SHARE || 0) * 100, SRC_L: SZ_SRC[r.SRC] || r.SRC }
      })
    }
    const src = by === 'option' ? d.options : size == null ? d.sizes : d.variants.filter(v => szKey(v.SZ) === size)
    const grid = by === 'size' && size == null
    const tm = grid ? (d.sizes || []).reduce((t, z) => t + Number(z.MSA || 0), 0) : 0
    const tr = grid ? (d.sizes || []).reduce((t, z) => t + Number(z.REQ_OP || 0), 0) : 0
    return (src || []).map(r => {
      const b = blockOf(r)
      return { ...withAge(withRdc(r)), _fit: r, BLOCK: b ? `${b.area} · ${b.rule}` : '', BLOCK_Q: b ? b.q : 0,
               ...(grid ? { MSA_MIX: tm ? r.MSA / tm * 100 : null, REQ_MIX: tr ? r.REQ_OP / tr * 100 : null,
                            SHIP_PCT: r.MSA ? r.SHIP_QTY / r.MSA * 100 : null } : {}) }
    })
  }, [d, by, size, sub, ctx?.storeNames])
  if (!state || state.status === 'loading') return <Loading text="Reading the MAJ_CAT's MSA options (first time up to a minute, then at once for every reviewer)…" />
  if (state.status === 'error') return <div className="text-red-600 py-4 text-sm">Not available: {state.error}</div>
  if (drill) {
    return <ArticleDrill d={{ ...drill, rdc: 'ALL' }} mc={mc} batchId={batchId} grid="MJ"
                         backLabel={size != null ? `Size ${size || '—'} of ${mc}` : `${by === 'option' ? 'Options' : 'Sizes'} of ${mc}`}
                         onBack={() => setDrill(null)} onPick={(v) => setDrill(x => ({ ...x, v }))} />
  }
  const nameOf = (r) => (by === 'size' && size == null ? `size ${r.SZ || '—'}` : `${r.GEN_ART_NUMBER} ${r.CLR}${r.SZ && by === 'size' ? ` ${r.SZ}` : ''}`)
  const stkTip = `Store stock of the size: the size grid ARS_GRID_MJ_SZ${d.sz_stk_at ? ` (built ${String(d.sz_stk_at).replace('T', ' ').slice(0, 16)})` : ''}, as the 1SZ module reads it.`
  const msaCols = [
    { k: 'MSA', l: 'MSA', num: true, tip: 'Run-time MSA at every RDC (FNL_Q, MSA snapshot).' },
    ...rdcCols(d.rdcs),
  ]
  const leftCol = { k: 'LEFT', l: 'MSA LEFT', num: true, cls: 'font-semibold',
    tip: 'MSA − taken from the pool this run (POOL_CONSUMED: shipped + held), every RDC. The total is the MAJ_CAT\'s MSA LEFT.' }
  const figs = [...msaCols,
    { k: 'SHIP', l: 'SHIPPED', num: true, tip: 'Shipped to every store this run (allocator SHIP_QTY).' },
    { k: 'HOLD', l: 'HELD', num: true, tip: 'Held this run (allocator HOLD_QTY).' }, leftCol]
  const fitCols = [
    { k: 'FIT', l: 'COULD STILL GO', num: true, cls: 'font-semibold',
      tip: 'What the stores asked for, each up to its MAJ_CAT need left, within the stock left — whole pieces.' },
    { k: 'BLOCK', l: 'BLOCKED BY', why: true, sortVal: r => r.BLOCK_Q,
      render: r => <BlockCell r={r} name={nameOf(r)} foot="Click the row for store by store: what each store needed, what it got, and the rule on the rest." /> },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, tip: 'Stock left no store needs: asked beyond a met MAJ_CAT plan, or not asked at all.' },
  ]
  const needs = [
    { k: 'SIZE_NEED', l: 'STILL NEEDED · IN ALLOCATION', num: true,
      tip: 'Σ (SZ_REQ − shipped) of the stores that reached the allocator with it and were not filled.' },
    { k: 'LIST_NEED', l: 'STILL NEEDED · BEFORE ALLOCATION (EST.)', num: true, render: r => q1(r.LIST_NEED),
      tip: 'Option need of the stores a listing gate kept it from, × each size\'s share of the option\'s size mix. An estimate.' },
    ...fitCols,
  ]
  const plan = [
    { k: 'DISP_Q', l: 'DISP_Q', num: true, tip: 'Σ stores ROUND(MAJ_CAT DISP_Q × size CONT) — as every grid rescales DISP_Q.' },
    { k: 'MBQ_ORIG', l: 'MBQ@100%', num: true, tip: SZ_CONT_TIP },
    { k: 'MBQ', l: `MBQ@${g}%`, num: true, tip: `ROUND(size MBQ@100% × ${g}%) per store — the run's growth, as the listing grows every grid.` },
    { k: 'STK', l: 'OP_STK', num: true, tip: stkTip },
    { k: 'REQ_ORIG', l: 'REQ@100%', num: true, tip: 'Σ stores MAX(size MBQ@100% − size stock, 0).' },
    { k: 'REQ_OP', l: 'REQ_OP', num: true, tip: `Σ stores MAX(size MBQ@${g}% − size stock, 0) — the size's need when the run started.` },
  ]
  const opt = [
    { k: 'GEN_ART_NUMBER', l: 'GEN_ART', cls: 'font-medium text-indigo-700', render: r => <>{r.GEN_ART_NUMBER}<ArticleImageButton ga={r.GEN_ART_NUMBER} clr={r.CLR} /></> }, { k: 'CLR', l: 'CLR' },
    { k: 'DESC', l: 'DESC', cls: 'max-w-[240px] truncate' },
  ]
  let cols, unit, key, sort = { k: 'LEFT', dir: 'desc' }
  const sizeStores = by === 'size' && size != null && sub === 'stores'
  if (by === 'option') {
    cols = [...opt, ...ageCols(d.age_date), { k: 'SIZES', l: 'SIZES', num: true, total: false, tip: 'Sizes (variant articles) of the option in MSA or allocation.' }, ...figs,
      { k: 'STORES_LISTED', l: 'STORES LISTED', num: true, total: false, tip: 'Stores whose listing has the option listed and eligible.' },
      { k: 'STORES_ALLOC', l: 'STORES IN ALLOCATION', num: true, total: false, tip: 'Stores the option reached the allocator in.' },
      { k: 'STORES_SHIP', l: 'STORES SHIPPED', num: true, total: false, tip: 'Stores that got some of it this run.' },
      ...needs]
    unit = 'options'
    key = r => `${r.GEN_ART_NUMBER}|${r.CLR}`
  } else if (size == null) {
    cols = [{ k: 'SZ', l: 'SIZE', cls: 'font-medium text-indigo-700' },
      { k: 'STORES', l: 'STORES', num: true, total: false, tip: 'Stores with a plan, stock or a shipment of the size.' },
      ...plan,
      { k: 'REQ_MIX', l: 'REQ MIX %', num: true, pct: true, total: false, tip: 'The size\'s share of the sizes\' REQ_OP.' },
      { k: 'SHIP_QTY', l: 'SHIP', num: true, tip: 'Shipped this run, allocator rows of the size.' },
      { k: 'HOLD_QTY', l: 'HOLD', num: true },
      ...msaCols,
      { k: 'MSA_MIX', l: 'MSA MIX %', num: true, pct: true, total: false, tip: 'The size\'s share of the MAJ_CAT\'s MSA.' },
      leftCol,
      { k: 'SHIP_PCT', l: 'SHIP %', num: true, pct: true, total: false, tip: 'SHIP ÷ MSA.' },
      { k: 'MJ_REQ_REM', l: 'MJ_REQ_REM', num: true, cls: 'font-semibold',
        tip: 'Each short store\'s MAJ_CAT requirement left shared over its sizes by its need left per size (else REQ_OP, else evenly) — as the grid values. The total is the MAJ_CAT\'s.' },
      { k: 'MJ_STORES_SHORT', l: 'STORES SHORT', num: true, total: false, tip: 'Short stores (MAJ_CAT) with a share of their requirement left in the size.' },
      { k: 'PARAMETER', l: 'PARAMETER', sortVal: r => PARAM_ORDER.indexOf(r.PARAMETER), render: r => <Chip text={r.PARAMETER} map={PARAM_STYLE} />,
        tip: 'MSA LEFT ÷ MJ_REQ_REM of the size, as every grid value.' },
      { k: 'OPTIONS', l: 'OPTIONS', num: true, total: false, tip: 'Options with MSA in this size.' },
      ...fitCols]
    unit = 'sizes'
    key = r => String(r.SZ || '')
  } else if (sizeStores) {
    cols = [{ k: 'WERKS', l: 'STORE', cls: 'font-medium' }, { k: 'ST_NAME', l: 'STORE NAME', cls: 'max-w-[180px] truncate' },
      { k: 'SHARE_PCT', l: 'SIZE CONT %', num: true, pct: true, total: false, tip: SZ_CONT_TIP },
      { k: 'SRC_L', l: 'CONT FROM' },
      ...plan.map(c => (c.k === 'STK' ? { ...c, l: 'STOCK' } : c)),
      { k: 'SHIP_QTY', l: 'SHIP', num: true }, { k: 'HOLD_QTY', l: 'HOLD', num: true },
      { k: 'REQ_REM', l: 'NEED LEFT', num: true, tip: 'MAX(REQ_OP − shipped, 0) of the size at the store.' },
      { k: 'MJ_REQ_REM', l: 'MJ_REQ_REM', num: true, cls: 'font-semibold', render: r => q1(r.MJ_REQ_REM),
        tip: 'The store\'s MAJ_CAT requirement left, its share in this size.' }]
    unit = 'stores'
    key = r => r.WERKS
    sort = { k: 'MJ_REQ_REM', dir: 'desc' }
  } else {
    cols = [...opt, { k: 'VAR_ART', l: 'ARTICLE' }, ...figs, ...needs]
    unit = 'options'
    key = r => `${r.VAR_ART}|${r.RDC}`
  }
  const open = (r) => {
    if (by === 'size' && size == null) { setSize(szKey(r.SZ)); setSub('stores'); return }
    setDrill({ ga: r.GEN_ART_NUMBER, clr: r.CLR, desc: r.DESC, v: by === 'size' ? r.VAR_ART : null })
  }
  return (
    <div className="space-y-2">
      {by === 'size' && size != null && (
        <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
          <button onClick={() => setSize(null)} className="inline-flex items-center gap-1 text-indigo-700 hover:text-indigo-900 font-medium">
            <ArrowLeft className="w-3.5 h-3.5" />Sizes of {mc}
          </button>
          <ChevronRight className="w-3 h-3 text-gray-400" /><span className="font-semibold text-gray-800">size {size || '—'}</span>
          <span className="ml-3 inline-flex rounded border border-gray-200 overflow-hidden">
            {[['stores', 'Stores'], ['options', 'Options']].map(([v, l]) => (
              <button key={v} onClick={() => setSub(v)}
                      className={`px-2 py-0.5 ${sub === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
            ))}
          </span>
        </div>
      )}
      <ReviewTable key={`nat|${batchId}|${mc}|${by}|${size}|${sub}`} tableId={`nat-${by}${size != null ? `-${sub}` : ''}`} rows={rows} columns={cols}
                   rowKey={key} unit={unit} totals={n => `Total · ${n} ${unit}`} defaultSort={sort}
                   cap={3000} onRowClick={sizeStores ? undefined : open} maxHeight="55vh"
                   emptyText={`No MSA ${unit} in ${mc}`}
                   csvName={`msa_vs_alloc_${batchId}_${mc.replace(/[^A-Za-z0-9_]+/g, '_')}_${by}${size != null ? `_${size}_${sub}` : ''}`} />
    </div>
  )
}

/* One option (or one size of it) store by store (GET /size-fit/detail): the
   option's sizes, what stopped the stock left as a table of rules, and every
   store — what it needed in the size, what it got, the rule on the rest and the
   allocator's remark. The stores' COULD GO add up to the article's, rule by rule. */
const DRILL_STAGE = {
  ALLOC: { l: 'In allocation', cls: 'bg-orange-50 text-orange-800',
           tip: 'The option reached the allocator at the store and the store still needed this size (SZ_REQ > shipped); a rule kept the rest back.' },
  LISTING: { l: 'Before allocation', cls: 'bg-sky-50 text-sky-800',
             tip: 'The option never reached the allocator at this store: a listing gate or eligibility check kept it out. Its need in this size is estimated: the store\'s option need × this size\'s share of the option\'s size mix.' },
  PLAN_MET: { l: 'Plan already met', cls: 'bg-amber-50 text-amber-800',
              tip: 'The store asked for this size (its option\'s size target), but it needs nothing more in this value of the grid: its plan − stock − shipped is 0. None of it counts as could still go.' },
  SHIPPED: { l: 'Shipped', cls: 'bg-emerald-50 text-emerald-700', tip: 'The store got this size this run.' },
  NO_NEED: { l: 'Did not ask for this size', cls: 'bg-gray-100 text-gray-500',
             tip: 'SZ_REQ 0: the store\'s stock of the size already covers its size MBQ, or the size is outside its size curve.' },
}
const DRILL_ORDER = ['ALLOC', 'LISTING', 'PLAN_MET', 'SHIPPED', 'NO_NEED']
const grpOf = (stage) => ({ PLAN_MET: 1, SHIPPED: 2, NO_NEED: 3 }[stage] || 0)   // stopped rules first
// Small estimates keep one decimal (1.8), the rest as the report (2.3K).
const q1 = (v) => (v != null && Math.abs(v) < 100 && Math.abs(v - Math.round(v)) > 0.05 ? Number(v).toFixed(1) : kfmt(v))

/* Store › option › sizes (user 2026-11-27: "store opt to var/size in that opt"; GET /size-fit/store-option-sizes):
   every size (variant article) of the option with its MSA at the run / left over every RDC and the store's own size
   row of the run — size MBQ, stock, need, shipped, held, still needed, could still go, the rule and round. An option a
   listing gate kept from the allocator shows the gate on every size (need shared by the size's share, est.); with no
   size row at the store, the option's own status there (opt = its row of the store's options). */
// where a size's plan CONT % at the store comes from (msa_alloc_fit._plan_share)
const SZ_PLAN_SRC = {
  STORE: 'Store plan', CO: 'Company plan (CO)', EVEN_N: 'Even split (SZ_APPLICABLE N)',
  FULL: 'A / NA = whole option', BESIDE_SIZES: 'A / NA beside the sizes (0)', NONE: 'Not in the plan',
}
const planPct = (v) => (v == null || isNaN(v) ? '—' : `${Number(v).toFixed(2)}%`)

function StoreOptionSizes({ state, opt, st, mine, onClose, maxHeight }) {
  const d = state?.status === 'ready' ? state.data : null
  const rows = useMemo(() => (d?.rows || []).map(withRdc), [d])
  const name = opt ? `${opt.GEN_ART_NUMBER} ${opt.CLR}` : ''
  const stageCell = (r) => {
    if (r._group) return ''
    if (r.STAGE === 'NO_ROW') return opt?.STATUS ? <Chip text={opt.STATUS} map={AT_STYLE} /> : '—'
    const s = DRILL_STAGE[r.STAGE]
    return s ? <span title={s.tip} className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${s.cls}`}>{s.l}</span> : r.STAGE
  }
  const cols = [
    { k: 'VAR_ART', l: 'ARTICLE', cls: 'font-medium', tip: 'The variant article of the size.' },
    { k: 'SZ', l: 'SIZE', cls: 'font-medium text-indigo-700' },
    { k: 'SHARE_PCT', l: 'SIZE SHARE %', num: true, pct: true, total: false,
      tip: 'Share of the size in the size need of the option (allocator SZ_REQ over the sizes with MSA) — the share a listing need is split by.' },
    // the size plan at this store (user 2026-12-09: "add sz plan cont% also")
    { k: 'SZ_PLAN_PCT', l: 'SZ PLAN CONT %', num: true, pct: true, sum: true, render: r => planPct(r.SZ_PLAN_PCT),
      tip: "The size's CONT % in the store's size plan (Master_CONT_SZ: the store's own row, else the company row CO) — the plan the size MBQ is cut from. A / NA = the whole option when the MAJ_CAT has no real sizes; SZ_APPLICABLE N = even. The total is the plan share of the option's sizes." },
    { k: 'SZ_PLAN_SRC', l: 'PLAN FROM', render: r => (r._group ? '' : SZ_PLAN_SRC[r.SZ_PLAN_SRC] || '—'), sortVal: r => SZ_PLAN_SRC[r.SZ_PLAN_SRC] || '',
      tip: "Where the size plan CONT % comes from: the store's own plan, the company plan (CO), an even split, A / NA, or not in the plan." },
    { k: 'MSA', l: 'MSA', num: true, tip: 'Run-time MSA of the size at every RDC (FNL_Q).' },
    ...rdcCols(d?.rdcs, mine),
    { k: 'USED', l: 'USED · ALL STORES', num: true, tip: 'Taken from the pool this run by every store (POOL_CONSUMED: shipped + held).' },
    { k: 'LEFT', l: 'MSA LEFT', num: true, cls: 'font-semibold', tip: 'MSA − used, every RDC. The total is the MSA LEFT of the option.' },
    { k: 'SZ_MBQ', l: 'SIZE MBQ', num: true, total: false, tip: 'MBQ of the size at this store in the run (allocator SZ_MBQ).' },
    { k: 'SZ_STK', l: 'SIZE STOCK', num: true, total: false, tip: 'Stock of the size at this store in the run (allocator SZ_STK).' },
    { k: 'SZ_REQ', l: 'SIZE NEED', num: true, tip: 'What the store asked for in the size (allocator SZ_REQ).' },
    { k: 'SHIP_QTY', l: 'SHIP', num: true }, { k: 'HOLD_QTY', l: 'HOLD', num: true },
    { k: 'NEED', l: 'STILL NEEDED', num: true, render: r => (r._group ? kfmt(r.NEED) : r.NEED ? `${q1(r.NEED)}${r.EST ? ' est.' : ''}` : '0'),
      tip: 'Size need not shipped (SZ_REQ − shipped) where the size was not filled; for an option a listing gate kept out, the option need × the size share (est.).' },
    { k: 'COULD_GO', l: 'COULD STILL GO', num: true, cls: 'font-semibold', tip: 'What this store could still take of the size: within its need left and the stock left — whole pieces.' },
    { k: 'STAGE', l: 'AT THIS STORE', render: stageCell,
      tip: 'What happened to the size at this store: in allocation (a rule kept the rest back), before allocation (a listing gate), plan already met, shipped, did not ask for the size; else the status of the option here.' },
    { k: 'REASON', l: 'RULE', render: r => (r._group || !r.REASON ? '' : <HoverTip label={reasonInfo(r.REASON).label} tip={reasonInfo(r.REASON).why}>{reasonInfo(r.REASON).label}</HoverTip>),
      tip: 'The skip reason of the allocator for the size (the listing gate for an option kept out before allocation).' },
    { k: 'ALLOC_ROUND', l: 'ROUND', num: true, total: false, tip: 'The allocator round of the size row.' },
    { k: 'SRC_RDC', l: 'FROM RDC', tip: 'The RDC the size was drawn from (SRC_RDC).' },
    { k: 'REMARKS', l: 'REMARKS', cls: 'max-w-[260px] truncate', tip: 'The remark of the allocator on the size row.' },
  ]
  const gate = d?.gate
  return (
    <div className="space-y-2 border-l-2 border-violet-300 pl-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{st}</span><ChevronRight className="w-3.5 h-3.5 text-gray-400" />
        <span className="font-medium inline-flex items-center gap-1">{name}{opt && <ArticleImageButton ga={opt.GEN_ART_NUMBER} clr={opt.CLR} />}</span>
        {opt?.DESC && <span className="text-xs text-gray-500 max-w-[320px] truncate" title={opt.DESC}>{opt.DESC}</span>}
        <ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="text-gray-600">sizes</span>
        {opt?.STATUS && <Chip text={opt.STATUS} map={AT_STYLE} />}
        {opt?.AGE != null && <span className="text-xs text-gray-500">age {opt.AGE} d</span>}
        {d && <span className="text-xs text-gray-400">{fmt(rows.length)} sizes · {fmt(rows.filter(r => r.LEFT > 0).length)} with MSA left · {fmt(rows.filter(r => r.SZ_REQ != null).length)} with a size row at this store</span>}
        <button onClick={onClose} className="ml-auto p-1 text-gray-400 hover:text-gray-700" title="Close the sizes"><X className="w-4 h-4" /></button>
      </div>
      {gate && (
        <div className="text-xs text-sky-800 bg-sky-50 border border-sky-100 rounded px-2 py-1">
          Never reached the allocator at this store: {reasonInfo(gate.REASON).label || gate.REASON || 'listing gate'} — its need {q1(gate.OPT_REQ)} is shared over the sizes by their share (estimate).
        </div>
      )}
      {d && !gate && rows.length > 0 && rows.every(r => r.STAGE === 'NO_ROW') && (
        <div className="text-xs text-gray-600 bg-gray-50 border border-gray-100 rounded px-2 py-1">
          No size row of this option at the store in the run{opt?.STATUS ? ` — it is ${opt.STATUS} here` : ''}{opt?.REASON ? ` (${reasonInfo(opt.REASON).label})` : ''}: the sizes show its MSA only.
        </div>
      )}
      {!state || state.status === 'loading' ? <Loading text="Reading the sizes of the option at this store (the first option of a MAJ_CAT reads its store rows — up to half a minute)…" />
        : state.status === 'error' ? <div className="text-xs text-red-600 py-3">Not available: {state.error}</div> : (
          <ReviewTable key={`osz|${st}|${name}`} tableId="store-option-sizes" rows={rows} columns={cols} rowKey={r => r.VAR_ART}
                       unit="sizes" totals={n => `Total · ${n} sizes`} defaultSort={{ k: 'SZ', dir: 'asc' }} maxHeight={maxHeight}
                       csvName={`msa_vs_alloc_${st}_${name.replace(/\s+/g, '_')}_sizes`} emptyText="No sizes" />
        )}
    </div>
  )
}
const sumBy = (rows, k) => rows.reduce((t, r) => t + Number(r[k] || 0), 0)
const CLAMP2 = { display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }
// Two lines of a long text; the whole of it on hover.
const Clamp2 = ({ label, text }) => (text
  ? <HoverTip label={label || ''} tip={text} className="block"><span className="whitespace-pre-line" style={CLAMP2}>{text}</span></HoverTip>
  : null)
const storesIn = (rows) => new Set(rows.map(r => r.WERKS)).size

function ArticleDrill({ d, mc, batchId, grid = 'MJ', back, backLabel, onBack, onPick }) {
  const ctx = useContext(WhyCtx)
  const [st, setSt] = useState({ status: 'loading' })
  const [rule, setRule] = useState(null)        // STAGE|REASON picked in the rules table
  useEffect(() => {
    let live = true
    setSt(s => (s.data && s.ga === d.ga && s.clr === d.clr ? s : { status: 'loading' }))
    setRule(null)
    msaAllocReviewAPI.sizeFitDetail({ batch_id: batchId, maj_cat: mc, gen_art: d.ga, clr: d.clr, rdc: d.rdc, var_art: d.v || undefined, grid })
      .then(r => live && setSt({ status: 'ready', data: r.data?.data, ga: d.ga, clr: d.clr }))
      .catch(e => live && setSt({ status: 'error', error: e.response?.data?.detail || e.message }))
    return () => { live = false }
  }, [batchId, mc, d.ga, d.clr, d.rdc, d.v, grid])

  const data = st.data
  const sizes = data?.sizes || []
  const me = useMemo(() => {
    const pick = d.v ? sizes.filter(v => v.VAR_ART === d.v) : sizes       // a size: one row per RDC (every RDC: summed)
    if (d.v && pick.length <= 1) return pick[0] || null
    const t = { SZ: d.v ? pick[0].SZ : null, SHARE: d.v ? pick[0].SHARE : null, FIT: 0, REASONS: [] }
    ;['MSA', 'USED', 'LEFT', 'SIZE_NEED', 'LIST_NEED', 'FIT_SIZE', 'FIT_LISTING', 'OVER_PLAN', 'NOT_ASKED', 'NO_NEED'].forEach(k => { t[k] = sumBy(pick, k) })
    t.FIT = t.FIT_SIZE + t.FIT_LISTING
    return t
  }, [sizes, d.v])
  const rows = useMemo(() => (data?.rows || []).map((r, i) => ({
    ...r, _i: i, ST_NAME: ctx?.storeNames?.[r.WERKS] || '', RULE: r.REASON ? reasonInfo(r.REASON).label : '',
    _k: r.STAGE === 'PLAN_MET' ? 'PLAN_MET|' : `${r.STAGE}|${r.REASON || ''}`,
  })), [data, ctx?.storeNames])
  const rules = useMemo(() => {
    const m = {}
    rows.forEach(r => {
      const e = m[r._k] || (m[r._k] = { k: r._k, STAGE: r.STAGE, REASON: r.REASON, rows: [] })
      e.rows.push(r)
    })
    return Object.values(m).map(e => ({ ...e, REASON: e.STAGE === 'PLAN_MET' ? '' : e.REASON, STORES: storesIn(e.rows), NEED: sumBy(e.rows, 'NEED'),
                                        GO: sumBy(e.rows, 'COULD_GO'), SHIP: sumBy(e.rows, 'SHIP_QTY') }))
      .sort((a, b) => grpOf(a.STAGE) - grpOf(b.STAGE) || b.GO - a.GO)
  }, [rows])

  const title = `${d.ga} ${d.clr}${d.v && me?.SZ ? ` · size ${me.SZ}` : ''}`
  const head = (
    <div className="flex flex-wrap items-center gap-2 text-[12px]">
      <button onClick={onBack} className="inline-flex items-center gap-1 text-indigo-700 hover:text-indigo-900 font-medium">
        <ArrowLeft className="w-3.5 h-3.5" />{backLabel || `MSA articles of ${back}`}
      </button>
      <ChevronRight className="w-3 h-3 text-gray-400" />
      {d.v
        ? <button onClick={() => onPick(null)} className="text-indigo-700 hover:text-indigo-900">{d.ga} {d.clr} (all sizes)</button>
        : <span className="font-semibold text-gray-800">{d.ga} {d.clr} (all sizes)</span>}
      {d.v && <><ChevronRight className="w-3 h-3 text-gray-400" /><span className="font-semibold text-gray-800">size {me?.SZ || d.v}</span></>}
      <span className="text-gray-500 truncate max-w-[420px]" title={d.desc || ''}>{d.desc}</span>
      <span className="text-gray-400">· RDC {d.rdc}</span>
    </div>
  )
  if (st.status === 'loading') return <div className="space-y-2">{head}<Loading text="Reading this MAJ_CAT's store rows (first time about 20 s, then every option opens at once)…" /></div>
  if (st.status === 'error') return <div className="space-y-2">{head}<div className="text-red-600 py-4">Not available: {st.error}</div></div>
  if (!me) return <div className="space-y-2">{head}<div className="text-gray-500 py-4">This size has no MSA row at RDC {d.rdc}.</div></div>

  const part = (s) => rows.filter(r => r.STAGE === s)
  const [inAlloc, before, planMet, shipped, noNeed] = DRILL_ORDER.map(part)
  const planOf = grid === 'MJ' ? 'MAJ_CAT' : `${grid} value`
  const what = d.v ? `size ${me.SZ || d.v}` : 'this option'
  const shown = rule ? rows.filter(r => r._k === rule) : rows
  const picked = rule && rules.find(x => x.k === rule)

  const sizeCols = [
    { k: 'SZ', l: 'SIZE', cls: 'font-medium text-indigo-700', sortVal: r => r.VAR_ART }, { k: 'VAR_ART', l: 'ARTICLE' },
    { k: 'MSA', l: 'MSA', num: true }, { k: 'USED', l: 'USED', num: true },
    { k: 'LEFT', l: 'STOCK LEFT', num: true, cls: 'font-semibold' },
    { k: 'SIZE_NEED', l: 'STILL NEEDED · IN ALLOCATION', num: true, tip: 'Σ (SZ_REQ − shipped) of the stores the option reached the allocator in.' },
    { k: 'LIST_NEED', l: 'STILL NEEDED · BEFORE ALLOCATION (EST.)', num: true, render: r => q1(r.LIST_NEED), tip: 'Option need of the stores the option never reached the allocator in × this size\'s share.' },
    { k: 'SHARE_PCT', l: 'SIZE SHARE', num: true, pct: true, total: false, tip: 'This size\'s share of the option\'s size requirement (Σ SZ_REQ of the size ÷ the option\'s, over the sizes with stock).' },
    { k: 'FIT', l: 'COULD STILL GO', num: true, cls: 'font-semibold', render: r => q1(r.FIT) },
    { k: 'BLOCK', l: 'BLOCKED BY', why: true, sortVal: r => r.BLOCK_Q, render: r => <BlockCell r={r} name={`size ${r.SZ}`} /> },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, render: r => q1(r.NO_NEED) },
  ]
  const sizeRows = sizes.map(v => {
    const b = blockOf(v)
    return { ...v, _fit: v, SHARE_PCT: (v.SHARE || 0) * 100, BLOCK: b ? `${b.area} · ${b.rule}` : '', BLOCK_Q: b ? b.q : 0 }
  })
  const storeCols = [
    { k: 'WERKS', l: 'STORE', cls: 'font-medium' },
    { k: 'ST_NAME', l: 'STORE NAME', cls: 'max-w-[160px] truncate' },
    { k: 'RDC', l: 'STORE RDC' },
    { k: 'SRC_RDC', l: 'DRAWN FROM', tip: 'RDC the allocator took (or would take) the stock from — SRC_RDC.' },
    ...(d.v ? [] : [{ k: 'SZ', l: 'SIZE' }]),
    { k: 'STAGE', l: 'WHERE IT STOPPED', sortVal: r => DRILL_ORDER.indexOf(r.STAGE),
      render: r => <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${DRILL_STAGE[r.STAGE].cls}`}>{DRILL_STAGE[r.STAGE].l}</span> },
    { k: 'RULE', l: 'RULE', why: true, render: r => (r.REASON
      ? <HoverTip label={reasonInfo(r.REASON).label} tip={reasonInfo(r.REASON).why} className="inline-flex items-center gap-1"><Swatch c={AREA_BY[areaOf(r.REASON).k].c} />{r.RULE}</HoverTip>
      : <span className="text-gray-300">—</span>) },
    { k: 'OPT_TYPE', l: 'OPT TYPE' },
    { k: 'ST_RANK', l: 'STORE RANK', num: true, total: false, tip: 'Store priority in the run (lower goes first).' },
    { k: 'OPT_MBQ', l: 'OPTION MBQ', num: true, total: false },
    { k: 'OPT_STK', l: 'OPTION STOCK', num: true, total: false, tip: 'Store stock of the option (listing STK_TTL) — shown for stores the option never reached the allocator in.' },
    { k: 'OPT_REQ', l: 'OPTION NEED', num: true, total: false, tip: 'What the store asked for the whole option, all sizes (OPT_REQ; listing OPT_REQ_ROD for stores before allocation).' },
    { k: 'SZ_MBQ', l: 'SIZE MBQ', num: true, total: false },
    { k: 'SZ_STK', l: 'SIZE STOCK', num: true, total: false },
    { k: 'SZ_REQ', l: 'SIZE NEED', num: true, tip: 'SZ_REQ: size MBQ − size stock at the store (allocator).' },
    { k: 'SHIP_QTY', l: 'SHIPPED', num: true },
    { k: 'NEED', l: 'ASKED', num: true, cls: 'font-semibold',
      render: r => <>{q1(r.NEED)}{r.EST && r.NEED > 0 && <span className="ml-0.5 text-[9px] text-gray-400">est.</span>}</>,
      tip: 'In allocation: size need − shipped. Before allocation (est.): option need × the size share of the option\'s sizes with stock.' },
    { k: 'GRID_NEED', l: `NEED LEFT IN THE ${grid === 'MJ' ? 'MAJ_CAT' : grid}`, num: true, total: false,
      tip: `The store's need left in the article's ${planOf} after the run: plan − stock − shipped. Its asks only count up to this.` },
    { k: 'COULD_GO', l: 'COULD STILL GO', num: true, cls: 'font-semibold', render: r => q1(r.COULD_GO),
      tip: 'This store\'s part of the article\'s could still go: what it asked within its need left, scaled down when less stock is left than all stores need.' },
    { k: 'ALLOC_ROUND', l: 'ROUND', num: true, total: false },
    { k: 'ALLOC_STATUS', l: 'STATUS' },
    { k: 'REMARKS', l: 'ALLOCATOR REMARK', cls: 'max-w-[460px] truncate' },
  ]
  const ruleRow = (x) => {
    const stopped = x.STAGE === 'ALLOC' || x.STAGE === 'LISTING'
    const a = stopped ? AREA_BY[areaOf(x.REASON).k] : null
    const info = stopped ? reasonInfo(x.REASON) : null
    const on = rule === x.k
    return (
      <tr key={x.k} onClick={() => setRule(on ? null : x.k)}
          className={`border-t border-gray-100 cursor-pointer align-top ${on ? 'bg-indigo-50' : 'hover:bg-gray-50'} ${stopped ? '' : 'text-gray-500'}`}>
        <td className="px-2 py-1.5 whitespace-nowrap"><span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${DRILL_STAGE[x.STAGE].cls}`}>{DRILL_STAGE[x.STAGE].l}</span></td>
        <td className="px-2 py-1.5 whitespace-nowrap">{a ? <span className="inline-flex items-center gap-1"><Swatch c={a.c} />{a.l}</span> : '—'}</td>
        <td className="px-2 py-1.5 font-medium text-gray-800">{info ? info.label : (x.STAGE === 'SHIPPED' ? `Got ${fmt(x.SHIP)} pcs this run` : x.STAGE === 'PLAN_MET' ? `Asked, but needs nothing more in the ${planOf}` : 'Holds its size MBQ already')}</td>
        <td className="px-2 py-1.5 text-gray-600 min-w-[260px] max-w-[460px]"><Clamp2 label={info?.label} text={info ? info.why : DRILL_STAGE[x.STAGE].tip} /></td>
        <td className="px-2 py-1.5 text-right font-mono">{fmt(x.STORES)}</td>
        <td className="px-2 py-1.5 text-right font-mono">{stopped || x.STAGE === 'PLAN_MET' ? q1(x.NEED) : '—'}{x.STAGE === 'LISTING' && <span className="ml-0.5 text-[9px] text-gray-400">est.</span>}</td>
        <td className="px-2 py-1.5 text-right font-mono font-semibold">{stopped ? q1(x.GO) : '—'}</td>
        <td className="px-2 py-1.5 text-right font-mono">{stopped && me.FIT ? pct(x.GO / me.FIT * 100) : ''}</td>
        <td className="px-2 py-1.5 text-gray-600 min-w-[200px] max-w-[320px]"><Clamp2 label="What to do" text={info?.fix || a?.act || ''} /></td>
      </tr>
    )
  }
  const goSum = rules.reduce((t, x) => t + x.GO, 0)

  return (
    <div className="space-y-3">
      {head}
      <div className="grid grid-cols-3 sm:grid-cols-7 gap-1.5">
        <BigNum l="MSA" v={me.MSA} sub="run-time FNL_Q" />
        <BigNum l="Used this run" v={me.USED} sub={`${storesIn(shipped)} stores got it`} />
        <BigNum l="Stock left" v={me.LEFT} cls="text-red-700" />
        <BigNum l="Still needed · in allocation" v={me.SIZE_NEED} sub={`${storesIn(inAlloc)} stores`} />
        <BigNum l="Still needed · before alloc (est.)" v={me.LIST_NEED} sub={`${storesIn(before)} stores`} />
        <BigNum l="Could still go" v={me.FIT} cls="text-indigo-700" sub={`within the stores' ${planOf} need`} />
        <BigNum l="No store needs" v={me.NO_NEED} sub={`plan met ${kfmt(me.OVER_PLAN)} · not asked ${kfmt(me.NOT_ASKED)}`} />
      </div>

      <div className="rounded-lg border border-indigo-100 bg-indigo-50/40 px-3 py-2 text-[12px] text-gray-700 space-y-0.5">
        <div><b>{fmt(me.LEFT)}</b> of {what} is still in the warehouse{d.rdc === 'ALL' ? ' (every RDC)' : ` at ${d.rdc}`} after the run used {fmt(me.USED)} of its {fmt(me.MSA)} MSA — {storesIn(shipped)} stores got {fmt(sumBy(shipped, 'SHIP_QTY'))}.</div>
        <div>• <b>{storesIn(inAlloc)} stores</b> reached the allocator and still needed <b>{q1(me.SIZE_NEED)}</b> of {what}; a rule kept it back (<i>In allocation</i>).</div>
        <div>• <b>{storesIn(before)} stores</b> never got this option to the allocator (<i>Before allocation</i>); {d.v
          ? <>by this size's <b>{pct((me.SHARE || 0) * 100)}</b> share of the option's size mix they would take about <b>{q1(me.LIST_NEED)}</b>.</>
          : <>by each size's share of the option's size mix they would take about <b>{q1(me.LIST_NEED)}</b>.</>}</div>
        {planMet.length > 0 && <div>• <b>{storesIn(planMet)} stores</b> asked for {q1(sumBy(planMet, 'NEED'))} of {what}, but their {planOf} plan is already met (need left 0) — not counted (<i>Plan already met</i>).</div>}
        {noNeed.length > 0 && <div>• <b>{storesIn(noNeed)} stores</b> did not ask for {d.v ? what : 'one or more of its sizes'} — they already hold the size MBQ.</div>}
        <div>So <b>{q1(me.FIT)}</b> could still go — what the stores asked for, each up to its need left in the {planOf}; <b>{q1(me.NO_NEED)}</b> no store needs ({q1(me.OVER_PLAN)} asked beyond a met plan, {q1(me.NOT_ASKED)} not asked).</div>
      </div>

      {!d.v && sizes.length > 0 && (
        <div className="space-y-1">
          <div className="text-[11px] font-semibold text-gray-700">Sizes of this option — click a size for its stores</div>
          <ReviewTable key={`drill-sz|${d.ga}|${d.clr}|${d.rdc}`} tableId="why-drill-sizes" rows={sizeRows} columns={sizeCols}
                       onRowClick={(r) => onPick(r.VAR_ART)} rowKey={r => r.VAR_ART} unit="sizes" totals={n => `Total · ${n}`}
                       defaultSort={{ k: 'SZ', dir: 'asc' }} csvName={`sizes_${batchId}_${d.ga}_${d.clr}`} maxHeight="30vh" />
        </div>
      )}
      {d.v && sizes.length > 1 && (
        <div className="flex flex-wrap items-center gap-1 text-[11px] text-gray-500">
          Other sizes:
          {sizes.map(v => (
            <button key={v.VAR_ART} onClick={() => onPick(v.VAR_ART)}
                    className={`px-1.5 py-0.5 rounded border ${v.VAR_ART === d.v ? 'border-indigo-500 bg-indigo-600 text-white' : 'border-gray-200 bg-white hover:bg-indigo-50 text-gray-700'}`}>
              {v.SZ || v.VAR_ART} <span className="font-mono opacity-75">{kfmt(v.FIT)}</span>
            </button>
          ))}
          <span className="text-gray-400">(could still go)</span>
        </div>
      )}

      <div className="space-y-1">
        <div className="text-[11px] font-semibold text-gray-700">What stopped the {q1(me.FIT)} — click a rule to see its stores below</div>
        <div className="overflow-auto border border-gray-200 rounded-lg bg-white">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 text-[10px] uppercase tracking-wider text-gray-500">
              <tr>
                <th className="px-2 py-1.5 text-left">Where it stopped</th><th className="px-2 py-1.5 text-left">Cause</th>
                <th className="px-2 py-1.5 text-left">Rule</th><th className="px-2 py-1.5 text-left">What it means</th>
                <th className="px-2 py-1.5 text-right">Stores</th><th className="px-2 py-1.5 text-right">Asked</th>
                <th className="px-2 py-1.5 text-right">Could still go</th><th className="px-2 py-1.5 text-right">% of could go</th>
                <th className="px-2 py-1.5 text-left">What to do</th>
              </tr>
            </thead>
            <tbody>
              {rules.map(ruleRow)}
              <tr className="border-t border-indigo-100 bg-indigo-50/60 font-semibold">
                <td className="px-2 py-1.5" colSpan={4}>Total · {storesIn(rows)} stores</td>
                <td className="px-2 py-1.5 text-right font-mono">{fmt(storesIn(rows))}</td>
                <td className="px-2 py-1.5 text-right font-mono">{q1(sumBy(inAlloc, 'NEED') + sumBy(before, 'NEED') + sumBy(planMet, 'NEED'))}</td>
                <td className="px-2 py-1.5 text-right font-mono">{q1(goSum)}</td>
                <td className="px-2 py-1.5 text-right" colSpan={2}>
                  <CheckLine label="= article's could still go" got={goSum} want={me.FIT} />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div className="space-y-1">
        <div className="flex items-center gap-2 text-[11px]">
          <span className="font-semibold text-gray-700">Store by store</span>
          {picked && (
            <button onClick={() => setRule(null)} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-600 text-white">
              {DRILL_STAGE[picked.STAGE].l}{picked.REASON ? ` · ${reasonInfo(picked.REASON).label}` : ''}<X className="w-3 h-3" />
            </button>
          )}
          <span className="text-gray-500">{picked ? 'only the stores of this rule' : 'every store this option or size touched'} — hover a rule for what it means; the remark is the allocator's own note.</span>
        </div>
        <ReviewTable key={`drill-st|${d.ga}|${d.clr}|${d.rdc}|${d.v}|${rule}`} tableId="why-drill-stores" rows={shown} columns={storeCols}
                     rowKey={r => r._i} unit="store rows" totals={n => `Total · ${n}`}
                     defaultSort={{ k: 'COULD_GO', dir: 'desc' }} cap={3000} maxHeight="50vh"
                     csvName={`stores_${batchId}_${d.ga}_${d.clr}${d.v ? `_${me.SZ || d.v}` : ''}`} />
      </div>
    </div>
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   Stores behind a grid value's COULD STILL GO or NO STORE NEEDS (GET
   /size-fit/value-stores, msa_alloc_fit.value_stores). Could still go (on the
   grid's plan): every store that still needs the value and asked for its sizes
   left — what it could still take within its need left, the rule that stopped
   it, its plan and stock; a rule click narrows the stores. No store needs: the
   sizes holding it (asked beyond a met plan, or not asked) and the stores whose
   plan for the value is met (or that have none) — the stores to review.
───────────────────────────────────────────────────────────────────────── */
const SEG_CHIP = {
  MET: { l: 'Plan met', cls: 'bg-amber-50 text-amber-800',
         tip: 'After the run the store holds its plan for this value (stock + shipped ≥ MBQ at growth): need left 0, so nothing more counts as could still go here.' },
  NO_PLAN: { l: 'No plan', cls: 'bg-pink-50 text-pink-700', tip: 'The store has no plan for this value (MBQ 0).' },
  SHORT: { l: 'Still needs it', cls: 'bg-emerald-50 text-emerald-700', tip: 'After the run the store still holds less of this value than its plan (need left > 0).' },
  NO_ROW: { l: 'Not in the grid', cls: 'bg-gray-100 text-gray-500', tip: 'The grid has no row of this value for the store (no plan and no stock).' },
}
const vsCache = new Map()

// `total` (rounded) whole pieces over `weights`, largest remainder — the page's
// side of msa_alloc_fit.apportion.
function splitWhole(total, weights) {
  const n = Math.round(total)
  const sw = weights.reduce((t, v) => t + v, 0)
  if (n <= 0 || sw <= 0) return weights.map(() => 0)
  const raw = weights.map(v => v * n / sw)
  const out = raw.map(v => Math.floor(v + 1e-9))
  raw.map((v, i) => [v - out[i], v, i]).sort((a, b) => b[0] - a[0] || b[1] - a[1] || a[2] - b[2])
    .slice(0, n - out.reduce((t, v) => t + v, 0)).forEach(([, , i]) => { out[i] += 1 })
  return out
}

/* A rule in plain words with the store's own numbers: the grid rows the rule
   weighed (CTX: the store's plan, stock and need in every grid for the option). */
const gridLabel = (c) => (c.GRID === 'MJ' ? 'MAJ_CAT' : `${c.GRID} ${c.VAL}`)
const planTxt = (c) => {
  const over = Number(c.STK || 0) - Number(c.MBQ || 0)
  return `plan ${fmt(c.MBQ)}, stock ${fmt(c.STK)}${over > 0 ? ` (${fmt(over)} over plan)` : `, need ${fmt(c.REQ_OP)}`}`
}
const primaryOf = (ctx) => (ctx || []).filter(c => c.GRID === 'MJ' || c.GROUP === 'Primary')
const capGrid = (code) => code.replace(/^(SEC|PRIMARY)_CAP_PRE_?/, '').replace(/^MJ_/, '') || 'MJ'
// The grids a rule names at this store (to highlight them).
function gridsNamed(code, ctx) {
  const by = Object.fromEntries((ctx || []).map(c => [c.GRID, c]))
  const out = new Set()
  String(code || '').split(' + ').map(x => x.trim()).forEach(c => {
    if (c === 'R06_PRI_100') primaryOf(ctx).filter(x => Number(x.REQ_OP || 0) <= 0).forEach(x => out.add(x.GRID))
    else if (c === 'SKIP_PRI_BROKEN') primaryOf(ctx).filter(x => Number(x.REQ_REM || 0) <= 0).forEach(x => out.add(x.GRID))
    else if (/^(SEC|PRIMARY)_CAP_PRE/.test(c) && by[capGrid(c)]) out.add(capGrid(c))
    else if (/^SEC_CAP_(MBQ_ZERO|NULL|GRID_NULL) /.test(c)) out.add(c.split(' ')[1])
    else if (['R09_HEADROOM_TRIVIAL', 'NO_DISPLAY', 'TBL_MJ_REQ_GATE_FAIL', 'MBQ_CAP', 'MBQ_CAP_TBL', 'SKIP_MJ_EXHAUSTED', 'SKIP_STORE_BROKEN'].includes(c)) out.add('MJ')
  })
  return out
}
/* basis = the run's MJ need check (store-options need_basis). OPT_NEED: the
   MAJ_CAT side of the checks compares MAJ_CAT need left with half the option's
   own need, not half a display — R09 with half of OPT_REQ = MAX(OPT_MBQ −
   STK_TTL, 0) (the listing's figures, known here), the plan check with half of
   the option's need for its next shipment (not kept by the run, so not shown);
   the price-range grid stays on half a display. DISPLAY / absent: as before. */
function explainRule(code, ctx, o = {}, basis = 'DISPLAY') {
  const by = Object.fromEntries((ctx || []).map(c => [c.GRID, c]))
  const mj = by.MJ || {}
  const prim = primaryOf(ctx)
  const half = mj.ACS_D ? 0.5 * Number(mj.ACS_D) : null
  const onNeed = basis === 'OPT_NEED'
  return String(code || '').split(' + ').map(x => x.trim()).filter(Boolean).map(c => {
    if (c === 'R06_PRI_100') {
      const full = prim.filter(x => Number(x.REQ_OP || 0) <= 0)
      return `Primary grid full — ${(full.length ? full : prim).map(x => `${gridLabel(x)}: ${planTxt(x)}`).join('; ')}`
    }
    if ((c === 'SKIP_PRI_BROKEN' || c === 'REVALIDATION_SKIP') && onNeed) {
      // MAJ_CAT always listed (its bar is not in the run's data); other primary grids when below half a display.
      const low = prim.filter(x => x.GRID === 'MJ' || (half != null ? Number(x.REQ_REM || 0) < half : Number(x.REQ_REM || 0) <= 0))
      return `${reasonInfo(c).label} — ${(low.length ? low : prim).map(x => `${gridLabel(x)}: need left ${fmt(x.REQ_REM)}${x.GRID === 'MJ'
        ? ' (bar: half of this option\'s need for its next shipment)'
        : half != null ? ` (bar: half a display = ${fmt(half)})` : ''}`).join('; ')}`
    }
    if (c === 'SKIP_PRI_BROKEN' || c === 'REVALIDATION_SKIP') {
      const low = prim.filter(x => (half != null ? Number(x.REQ_REM || 0) < half : Number(x.REQ_REM || 0) <= 0))
      return `${reasonInfo(c).label} — ${(low.length ? low : prim).map(x => `${gridLabel(x)}: need left ${fmt(x.REQ_REM)}`).join('; ')}${half != null ? ` (half a display = ${fmt(half)})` : ''}`
    }
    if (c === 'R09_HEADROOM_TRIVIAL' && onNeed) {
      const need = Math.max(Math.round(Number(o.OPT_MBQ || 0) - Number(o.OPT_STK || 0)), 0)
      return `Category near target — MAJ_CAT ${planTxt(mj)}; room ${fmt(Number(mj.MBQ || 0) - Number(mj.STK || 0))}, less than half of this option's need for one round (MBQ ${fmt(o.OPT_MBQ)} − stock ${fmt(o.OPT_STK)} = ${fmt(need)}; half = ${(0.5 * need).toLocaleString('en-IN', { maximumFractionDigits: 1 })})`
    }
    if (c === 'R09_HEADROOM_TRIVIAL') {
      return `Category near target — MAJ_CAT ${planTxt(mj)}; room ${fmt(Number(mj.MBQ || 0) - Number(mj.STK || 0))}${half != null ? `, less than half a display (${fmt(half)})` : ''}`
    }
    if (/^(SEC|PRIMARY)_CAP_PRE/.test(c)) {
      const x = by[capGrid(c)]
      return x ? `${gridLabel(x)} at its cap — plan ${fmt(x.MBQ_ORIG)} at 100%${x.CAP_PCT ? `, cap ${Math.round(x.CAP_PCT)}%` : ''}, stock ${fmt(x.STK)}, shipped ${fmt(x.SHIP_QTY)} (the allocator remark has the ceiling)` : reasonInfo(c).label
    }
    if (/^SEC_CAP_(MBQ_ZERO|NULL) /.test(c)) {
      const x = by[c.split(' ')[1]]
      return x ? `${gridLabel(x)} has no plan at the store (MBQ ${fmt(x.MBQ_ORIG)})` : reasonInfo(c).label
    }
    if (['TBL_SIZE_LT_60', 'R07_VAR_RATIO_TBL', 'R07_SIZE_RATIO_LIVE', 'R07_SIZE_CONT_LIVE'].includes(c)) {
      return `${reasonInfo(c).label} — ${fmt(o.SIZES_STOCK)} of the option's ${fmt(o.SIZES_TOTAL)} sizes have warehouse stock`
    }
    if (c === 'NO_DISPLAY') return `No display for the MAJ_CAT at the store (display ${fmt(mj.DISP_Q)})`
    if (['TBL_MJ_REQ_GATE_FAIL', 'MBQ_CAP', 'MBQ_CAP_TBL', 'SKIP_MJ_EXHAUSTED', 'SKIP_STORE_BROKEN'].includes(c)) {
      return `${reasonInfo(c).label} — MAJ_CAT ${planTxt(mj)}, need left ${fmt(mj.REQ_REM)}`
    }
    return reasonInfo(c).label
  }).join(' · ')
}
// The store's row in each grid (plan, stock, need), the grids a rule named in red.
const ctxCols = [
  { k: 'GRID_L', l: 'GRID', cls: 'font-medium' },
  { k: 'VAL', l: 'VALUE' },
  { k: 'CHECK_L', l: 'ALLOCATOR' },
  { k: 'MBQ', l: 'PLAN (MBQ)', num: true, total: false, tip: 'The store\'s plan for the value: MBQ at the run\'s growth % (listing <grid>_MBQ).' },
  { k: 'MBQ_ORIG', l: 'PLAN AT 100%', num: true, total: false, tip: 'MBQ before growth (listing <grid>_MBQ_ORIG) — the base of the grid caps.' },
  { k: 'STK', l: 'STOCK', num: true, total: false, tip: 'The store\'s stock of the value before the run (listing <grid>_STK_TTL; MAJ_CAT: MJ_STK_TTL_ORIG).' },
  { k: 'OVER', l: 'OVER PLAN', num: true, total: false, render: c => (c.OVER > 0 ? <span className="text-amber-700 font-semibold">{kfmt(c.OVER)}</span> : '—') },
  { k: 'REQ_OP', l: 'NEED AT START', num: true, total: false },
  { k: 'SHIP_QTY', l: 'SHIPPED', num: true, total: false },
  { k: 'REQ_REM', l: 'NEED LEFT', num: true, total: false },
  { k: 'STATE', l: 'STATUS', render: c => <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${c.STATE === 'Full' ? 'bg-red-50 text-red-700' : c.STATE === 'No plan' ? 'bg-pink-50 text-pink-700' : 'bg-emerald-50 text-emerald-700'}`}>{c.STATE}</span> },
]
const ctxRows = (ctx) => (ctx || []).map(c => ({
  ...c, GRID_L: c.GRID === 'MJ' ? 'MAJ_CAT' : c.GRID, OVER: Number(c.STK || 0) - Number(c.MBQ || 0),
  CHECK_L: c.GRID === 'MJ' || c.GROUP === 'Primary' ? 'Checked · primary' : c.CHECKED ? `Checked · cap ${Math.round(c.CAP_PCT || 130)}%` : 'Not checked',
  STATE: Number(c.MBQ || 0) <= 0 ? 'No plan' : Number(c.REQ_OP || 0) <= 0 ? 'Full' : 'Short',
}))

function ValueStores({ batchId, mc, grid, row, kind, setKind, onBack }) {
  const gv = grid === 'MJ' ? '' : row.GRID_VAL
  const ck = `${batchId}|${mc}|${grid}|${gv}`
  const [st, setSt] = useState(() => (vsCache.has(ck) ? { status: 'ready', data: vsCache.get(ck) } : { status: 'loading' }))
  const [store, setStore] = useState(null)          // the store opened: its options
  const [opts, setOpts] = useState(null)            // { status, data } of that store
  const [opt, setOpt] = useState(null)              // the option opened: its sizes
  const [allSeg, setAllSeg] = useState(false)       // No store needs: every store of the value, not only plan met / no plan
  useEffect(() => {
    setStore(null); setOpt(null)
    if (vsCache.has(ck)) { setSt({ status: 'ready', data: vsCache.get(ck) }); return undefined }
    let live = true
    setSt({ status: 'loading' })
    msaAllocReviewAPI.valueStores({ batch_id: batchId, maj_cat: mc, grid, ...(grid === 'MJ' ? {} : { grid_val: gv }) })
      .then(r => { const d = r.data?.data; vsCache.set(ck, d); if (live) setSt({ status: 'ready', data: d }) })
      .catch(e => live && setSt({ status: 'error', error: e.response?.data?.detail || e.message }))
    return () => { live = false }
  }, [ck]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setStore(null); setOpt(null) }, [kind])
  useEffect(() => {
    setOpt(null)
    if (!store) { setOpts(null); return undefined }
    let live = true
    setOpts({ status: 'loading' })
    msaAllocReviewAPI.storeOptions({ batch_id: batchId, maj_cat: mc, grid, werks: store.WERKS, ...(grid === 'MJ' ? {} : { grid_val: gv }) })
      .then(r => live && setOpts({ status: 'ready', data: r.data?.data }))
      .catch(e => live && setOpts({ status: 'error', error: e.response?.data?.detail || e.message }))
    return () => { live = false }
  }, [store]) // eslint-disable-line react-hooks/exhaustive-deps

  const data = st.data
  const basis = opts?.data?.need_basis || 'DISPLAY'   // the run's MJ need check, for the why lines
  const label = grid === 'MJ' ? mc : `${grid} ${row.GRID_VAL}`
  const withRule = (r) => ({ ...r, RULE: r.TOP_REASON ? reasonInfo(r.TOP_REASON).label : '' })
  const stores = useMemo(() => (data?.stores || []).map(r => ({ ...withRule(r), SEG_L: SEG_CHIP[r.SEG]?.l || r.SEG })), [data])
  const goStores = useMemo(() => stores.filter(r => r.GO > 0), [stores])

  const crumb = (txt, onClick) => (onClick
    ? <><button onClick={onClick} className="text-indigo-700 hover:text-indigo-900 font-medium">{txt}</button><ChevronRight className="w-3 h-3 text-gray-400" /></>
    : <span className="font-semibold text-gray-800">{txt}</span>)
  const head = (
    <div className="flex flex-wrap items-center gap-1.5 text-[12px]">
      <button onClick={onBack} className="inline-flex items-center gap-1 text-indigo-700 hover:text-indigo-900 font-medium">
        <ArrowLeft className="w-3.5 h-3.5" />{grid === 'MJ' ? 'MAJ_CAT' : `${grid} values`}
      </button>
      <ChevronRight className="w-3 h-3 text-gray-400" />
      {crumb(`${label} · ${kind === 'GO' ? 'could still go' : 'no store needs'} ${kfmt(kind === 'GO' ? row.FIT : row.NO_NEED)}`,
             store ? () => setStore(null) : null)}
      {store && crumb(`${store.WERKS} ${store.ST_NAME || ''} · ${kfmt(store.GO)}`, opt ? () => setOpt(null) : null)}
      {opt && crumb(`${opt.GEN_ART_NUMBER} ${opt.CLR} · ${kfmt(opt.GO)}`, null)}
      {!store && (
        <span className="inline-flex rounded-md border border-gray-300 overflow-hidden text-xs ml-2">
          {[['GO', 'Could still go', row.FIT], ['NO_NEED', 'No store needs', row.NO_NEED]].map(([k, l, v]) => (
            <button key={k} onClick={() => setKind(k)}
                    className={`px-2.5 py-1 ${kind === k ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
              {l} <span className="font-mono">{kfmt(v)}</span>
            </button>
          ))}
        </span>
      )}
    </div>
  )
  if (st.status === 'loading') return <div className="space-y-2">{head}<Loading text="Reading this MAJ_CAT (first time about half a minute, then at once for everyone)…" /></div>
  if (st.status === 'error') return <div className="space-y-2">{head}<div className="text-red-600 py-4">Not available: {st.error}</div></div>

  const ruleCell = (r) => (r.TOP_REASON
    ? <HoverTip label={`What stopped ${fmt(r.GO)}`} tip={fitTip({ REASONS: r.RULES, FIT: r.GO })}>
        <Swatch c={AREA_BY[areaOf(r.TOP_REASON).k].c} /> {r.RULE}{r.RULES.length > 1 && <span className="text-gray-400"> +{r.RULES.length - 1}</span>}
      </HoverTip>
    : <span className="text-gray-300">—</span>)
  const stageCell = (sg) => (sg ? <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${DRILL_STAGE[sg]?.cls}`}>{DRILL_STAGE[sg]?.l}</span> : '—')
  const vname = grid === 'MJ' ? 'MAJ_CAT' : row.GRID_VAL
  const planCols = [
    { k: 'MBQ', l: `${vname} PLAN (MBQ)`, num: true, tip: `The store's plan for ${label}: MBQ at the run's growth % (listing ${grid}_MBQ).` },
    { k: 'GRID_STK', l: 'STOCK', num: true, tip: `The store's stock of ${label} before the run (listing ${grid === 'MJ' ? 'MJ_STK_TTL_ORIG' : `${grid}_STK_TTL`}).` },
    { k: 'REQ_OP', l: 'NEED AT START', num: true, tip: `Plan − stock (0 when the stock covers the plan) — listing ${grid}_REQ.` },
    { k: 'SHIP_QTY', l: 'SHIPPED', num: true, tip: `What the run sent the store in ${label}.` },
    { k: 'REQ_REM', l: 'NEED LEFT', num: true, tip: 'Need at start − shipped: the most the store could still take of the value.' },
  ]

  // Level 3 — the sizes of one option at one store
  if (store && opt) {
    const named = new Set((opt.RULES || []).flatMap(r => [...gridsNamed(r.REASON, opt.CTX)]))
    const lst = opt.sizes.find(z => z.STAGE === 'LISTING')
    // Before allocation the option's MBQ and need are split over its sizes by the
    // size mix, in whole pieces that add up to the option's figure (est.).
    const lz = opt.sizes.filter(z => z.STAGE === 'LISTING')
    const shares = lz.map(z => Number(z.SHARE || 0))
    const estM = lst ? splitWhole(Number(lst.OPT_MBQ || 0) * shares.reduce((t, v) => t + v, 0), shares) : []
    const estQ = lst ? splitWhole(Number(lst.OPT_REQ || 0) * shares.reduce((t, v) => t + v, 0), shares) : []
    const szRows = opt.sizes.map(z => {
      const j = lz.indexOf(z)
      return j >= 0 ? { ...z, SZM: estM[j], SZQ: estQ[j], EST: true } : { ...z, SZM: z.SZ_MBQ, SZQ: z.SZ_REQ, EST: false }
    })
      .map(z => ({ ...z, WHY: explainRule(z.REASON, opt.CTX, opt, basis), SHARE_PCT: Number(z.SHARE || 0) * 100 }))
    const est = (v, z) => <>{fmt(v)}{z.EST && <span className="ml-0.5 text-[9px] text-gray-400">est.</span>}</>
    const dupSz = Object.entries(opt.sizes.filter(z => z.STAGE === 'ALLOC').reduce((m, z) => ({ ...m, [z.SZ]: (m[z.SZ] || 0) + 1 }), {}))
      .filter(([, n]) => n > 1).map(([sz]) => sz)
    const sizeCols = [
      { k: 'SZ', l: 'SIZE', cls: 'font-medium', sortVal: z => z.VAR_ART }, { k: 'VAR_ART', l: 'SIZE ARTICLE' },
      { k: 'GO', l: 'COULD STILL GO', num: true, cls: 'font-semibold' },
      { k: 'STAGE', l: 'WHERE IT STOPPED', render: z => stageCell(z.STAGE), sortVal: z => z.STAGE },
      { k: 'WHY', l: 'WHY AT THIS STORE', cls: 'text-gray-700 min-w-[320px]', render: z => <Clamp2 label={reasonInfo(z.REASON).label} text={z.WHY} /> },
      { k: 'SHARE_PCT', l: 'SIZE SHARE', num: true, pct: true, sum: true, tip: 'The size\'s share of the option\'s size mix (Σ SZ_REQ of the size ÷ the option\'s, over the sizes with stock).' },
      { k: 'SZM', l: 'SIZE MBQ', num: true, render: z => est(z.SZM, z),
        tip: 'The store\'s target of the size (allocator SZ_MBQ). est. = the option never reached the allocator at the store, so it has no size rows: the option MBQ split over its sizes by the size mix (whole pieces that add up to the option MBQ).' },
      { k: 'SZ_STK', l: 'SIZE STOCK', num: true, total: false, render: z => (z.EST ? <span className="text-gray-300" title="Not known: the option never reached the allocator at this store.">—</span> : fmt(z.SZ_STK)) },
      { k: 'SZQ', l: 'SIZE NEED', num: true, render: z => est(z.SZQ, z),
        tip: 'Size MBQ − size stock (allocator SZ_REQ). est. = the option need split over its sizes by the size mix (adds up to the option need).' },
      { k: 'SHIP_QTY', l: 'SHIPPED', num: true },
      { k: 'MSA', l: 'WAREHOUSE STOCK (RUN)', num: true, total: false, tip: 'The size\'s MSA at run time (FNL_Q).' },
      { k: 'LEFT', l: 'WAREHOUSE STOCK LEFT', num: true, total: false, tip: 'MSA − used this run.' },
      { k: 'REMARK', l: 'ALLOCATOR REMARK', cls: 'max-w-[420px] truncate' },
    ]
    return (
      <div className="space-y-2">
        {head}
        <div className="text-[12px] text-gray-700">
          {opt.DESC} · option at {store.WERKS}: MBQ <b>{fmt(opt.OPT_MBQ)}</b>, stock <b>{opt.OPT_STK == null ? '—' : fmt(opt.OPT_STK)}</b>, need <b>{fmt(opt.OPT_REQ)}</b>
          {lst ? ' (never reached the allocator)' : <>, size need <b>{fmt(opt.OPT_SZ_REQ)}</b>, shipped <b>{fmt(opt.OPT_SHIP)}</b></>}
          {' '}· {fmt(opt.SIZES_STOCK)} of {fmt(opt.SIZES_TOTAL)} sizes in the warehouse
        </div>
        {!lst && Number(opt.OPT_SZ_REQ) > Number(opt.OPT_REQ) && (
          <div className="text-[11px] text-amber-700">
            Size need {fmt(opt.OPT_SZ_REQ)} is above the option need {fmt(opt.OPT_REQ)}: each size MBQ rounds up on its own
            {dupSz.length > 0 && <> and {dupSz.join(', ')} {dupSz.length > 1 ? 'have' : 'has'} more than one variant article, each with its own size MBQ</>} (allocator SZ_MBQ) — the allocator ships to the size need.
          </div>
        )}
        <div className="text-[11px] font-semibold text-gray-700">{store.WERKS} in every grid of this option — the grids the rule named in red</div>
        <ReviewTable key={`vs-ctx|${ck}|${store.WERKS}|${opt.GEN_ART_NUMBER}|${opt.CLR}`} tableId="why-store-grids" rows={ctxRows(opt.CTX)} columns={ctxCols}
                     rowKey={c => c.GRID} unit="grids" rowCls={c => (named.has(c.GRID) ? 'bg-red-50' : c.CHECKED ? '' : 'text-gray-400')}
                     csvName={`store_grids_${batchId}_${mc}_${store.WERKS}_${opt.GEN_ART_NUMBER}_${opt.CLR}`} maxHeight="34vh" />
        <div className="text-[11px] font-semibold text-gray-700 pt-1">Sizes</div>
        <ReviewTable key={`vs-sz|${ck}|${store.WERKS}|${opt.GEN_ART_NUMBER}|${opt.CLR}`} tableId="why-value-sizes" rows={szRows} columns={sizeCols}
                     rowKey={z => `${z.VAR_ART}|${z.STAGE}|${z.REASON}`} unit="sizes" totals={n => `Total · ${n}`}
                     defaultSort={{ k: 'SZ', dir: 'asc' }} csvName={`could_go_sizes_${batchId}_${mc}_${store.WERKS}_${opt.GEN_ART_NUMBER}_${opt.CLR}`} maxHeight="40vh" />
      </div>
    )
  }

  // Level 2 — the options of one store
  if (store) {
    const all = opts?.data?.options || []
    const optRows = all.map(o => {
      return { ...withRule(o), OPT: `${o.GEN_ART_NUMBER} ${o.CLR}`, WHY: (o.RULES || []).map(r => explainRule(r.REASON, o.CTX, o, basis)).join(' · '),
               SIZES_IN: `${fmt(o.SIZES_STOCK)} / ${fmt(o.SIZES_TOTAL)}` }
    })
    // The grids every option of the value shares at this store: the MAJ_CAT and the value's own.
    const shared = (all[0]?.CTX || []).filter(c => c.GRID === 'MJ' || c.GRID === grid)
    const optCols = [
      { k: 'OPT', l: 'OPTION (GEN_ART · CLR)', cls: 'font-medium text-indigo-700', render: o => <>{o.OPT}<ArticleImageButton ga={o.GEN_ART_NUMBER} clr={o.CLR} /></> },
      { k: 'DESC', l: 'DESC', cls: 'max-w-[260px] truncate' },
      { k: 'GO', l: 'COULD STILL GO', num: true, cls: 'font-semibold' },
      { k: 'TOP_STAGE', l: 'WHERE IT STOPPED', render: o => stageCell(o.TOP_STAGE), sortVal: o => o.TOP_STAGE },
      { k: 'WHY', l: 'WHY AT THIS STORE', cls: 'text-gray-700 min-w-[340px]', render: o => <Clamp2 label={o.RULE} text={o.WHY} />,
        tip: 'Every rule that stopped it, with the store\'s own plan, stock and need in the grid the rule weighed.' },
      { k: 'OPT_MBQ', l: 'OPTION MBQ', num: true, total: false, tip: 'The store\'s target of the whole option (OPT_MBQ — the allocator\'s, the listing\'s before allocation).' },
      { k: 'OPT_STK', l: 'OPTION STOCK', num: true, total: false, tip: 'The store\'s stock of the option (listing STK_TTL; in allocation OPTION MBQ − OPTION NEED, the same figure).' },
      { k: 'OPT_REQ', l: 'OPTION NEED', num: true, total: false, tip: 'MAX(OPTION MBQ − OPTION STOCK, 0) — OPT_REQ (listing OPT_REQ_ROD before allocation).' },
      { k: 'OPT_SZ_REQ', l: 'SIZE NEED', num: true, total: false, tip: 'Σ the option\'s size needs at the store (allocator SZ_REQ, all its size rows) — what the allocator works on; before allocation the option need. Can be above the option need: each size MBQ rounds on its own, and a size with 2 variant articles gets its MBQ on each.' },
      { k: 'OPT_SHIP', l: 'SHIPPED', num: true, total: false, tip: 'What the run sent the store of the option. Could still go ≤ the sizes\' need left, size by size (size need − shipped of each size).' },
      { k: 'SIZES_IN', l: 'SIZES IN WAREHOUSE', tip: 'Sizes of the option with warehouse stock at run time / all its sizes.' },
      { k: 'SIZES', l: 'SIZES', num: true, total: false, tip: 'Sizes that could still go here.' },
    ]
    return (
      <div className="space-y-2">
        {head}
        <div className="text-[12px] text-gray-700">
          <b>{store.WERKS} {store.ST_NAME}</b> could still take <b>{fmt(store.GO)}</b> of {label} (need left {fmt(store.REQ_REM)}) in these options. Click an option for its sizes and every grid.
        </div>
        {opts?.status === 'ready' && shared.length > 0 && (
          <ReviewTable key={`vs-ctx2|${ck}|${store.WERKS}`} tableId="why-store-grids" rows={ctxRows(shared)} columns={ctxCols}
                       rowKey={c => c.GRID} unit="grids" rowCls={c => (c.STATE === 'Full' ? 'bg-red-50' : '')}
                       csvName={`store_grids_${batchId}_${mc}_${store.WERKS}`} maxHeight="20vh" />
        )}
        {!opts || opts.status === 'loading' ? <Loading text="Reading the store's options…" />
          : opts.status === 'error' ? <div className="text-red-600 py-4">Not available: {opts.error}</div>
          : <ReviewTable key={`vs-opts|${ck}|${store.WERKS}`} tableId="why-value-store-opts" rows={optRows} columns={optCols}
                         rowKey={o => `${o.GEN_ART_NUMBER}|${o.CLR}`} onRowClick={setOpt} unit="options" totals={n => `Total · ${n}`}
                         defaultSort={{ k: 'GO', dir: 'desc' }} csvName={`could_go_options_${batchId}_${mc}_${grid}_${gv}_${store.WERKS}`} maxHeight="50vh" />}
      </div>
    )
  }

  // Level 1 — the stores
  const met = stores.filter(r => r.SEG === 'MET').length, noPlan = stores.filter(r => r.SEG === 'NO_PLAN').length
  const goCols = [
    { k: 'WERKS', l: 'STORE', cls: 'font-medium text-indigo-700' },
    { k: 'ST_NAME', l: 'STORE NAME' },
    { k: 'RDC', l: 'STORE RDC' },
    ...planCols,
    { k: 'GO', l: 'COULD STILL GO', num: true, cls: 'font-semibold',
      tip: 'What the store asked for in the value\'s sizes still in the warehouse, up to its NEED LEFT and the sizes\' stock left — whole pieces.' },
    { k: 'OPTS', l: 'OPTIONS', num: true, total: false },
    { k: 'RULE', l: 'STOPPED BY', why: true, render: ruleCell, tip: 'The rule that stopped most of it; hover for every rule.' },
  ]
  const nnCols = [
    { k: 'WERKS', l: 'STORE', cls: 'font-medium' },
    { k: 'ST_NAME', l: 'STORE NAME' },
    { k: 'RDC', l: 'STORE RDC' },
    { k: 'SEG_L', l: 'STATUS', sortVal: r => ['SHORT', 'MET', 'NO_PLAN'].indexOf(r.SEG),
      render: r => <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${SEG_CHIP[r.SEG]?.cls}`}>{r.SEG_L}</span> },
    ...planCols,
    { k: 'OVER', l: 'OVER PLAN', num: true, sortVal: r => Number(r.GRID_STK || 0) - Number(r.MBQ || 0), sortNum: true,
      render: r => { const o = Number(r.GRID_STK || 0) - Number(r.MBQ || 0); return <span className={o > 0 ? 'text-amber-700 font-semibold' : ''}>{kfmt(o)}</span> },
      tip: 'Stock − plan before the run: above 0 the store already holds more of the value than its plan.' },
  ]
  const sizeCols = [
    { k: 'OPT', l: 'OPTION', cls: 'font-medium' }, { k: 'SZ', l: 'SIZE', sortVal: r => r.VAR_ART },
    { k: 'VAR_ART', l: 'SIZE ARTICLE' },
    { k: 'LEFT', l: 'STOCK LEFT', num: true },
    { k: 'FIT', l: 'COULD STILL GO', num: true },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, cls: 'font-semibold' },
  ]
  const nnStores = (allSeg ? stores : stores.filter(r => r.SEG === 'MET' || r.SEG === 'NO_PLAN'))
    .map(r => ({ ...r, OVER: Number(r.GRID_STK || 0) - Number(r.MBQ || 0) }))
  return (
    <div className="space-y-2">
      {head}
      {kind === 'GO' ? (
        <>
          <div className="text-[12px] text-gray-700">
            <b>{fmt(goStores.length)} stores</b> still need {label} and asked for its sizes in the warehouse: <b>{fmt(data.FIT)}</b> pcs could still go — each store up to its need left. Click a store for its options.
          </div>
          <ReviewTable key={`vs-go|${ck}`} tableId="why-value-go" rows={goStores} columns={goCols} rowKey={r => r.WERKS}
                       onRowClick={setStore} unit="stores" totals={n => `Total · ${n}`} defaultSort={{ k: 'GO', dir: 'desc' }}
                       csvName={`could_go_stores_${batchId}_${mc}_${grid}_${gv}`} maxHeight="60vh" />
        </>
      ) : (
        <>
          <div className="text-[12px] text-gray-700">
            <b>{fmt(data.NO_NEED)}</b> pcs of {label}'s stock left no store needs on the {grid === 'MJ' ? 'MAJ_CAT' : grid} plan. <b>{fmt(met)}</b> stores already hold their {label} plan and <b>{fmt(noPlan)}</b> have none — below, most over plan first.
          </div>
          <ReviewTable key={`vs-nn|${ck}|${allSeg}`} tableId="why-value-nn" rows={nnStores} columns={nnCols} rowKey={r => r.WERKS}
                       unit="stores" totals={n => `Total · ${n}`} defaultSort={{ k: 'OVER', dir: 'desc' }}
                       csvName={`no_need_stores_${batchId}_${mc}_${grid}_${gv}`} maxHeight="44vh" />
          <label className="inline-flex items-center gap-1 text-[11px] text-gray-600 cursor-pointer">
            <input type="checkbox" checked={allSeg} onChange={() => setAllSeg(v => !v)} /> include stores that still need {label}
          </label>
          <div className="text-[11px] font-semibold text-gray-700 pt-1">Sizes holding the {kfmt(data.NO_NEED)}</div>
          <ReviewTable key={`vs-sizes|${ck}`} tableId="why-value-nn-sizes" rows={(data.sizes || []).map(v => ({ ...v, OPT: `${v.GEN_ART_NUMBER} ${v.CLR}` }))}
                       columns={sizeCols} rowKey={r => `${r.VAR_ART}|${r.RDC}`} unit="sizes" totals={n => `Total · ${n}`}
                       defaultSort={{ k: 'NO_NEED', dir: 'desc' }} csvName={`no_store_needs_sizes_${batchId}_${mc}_${grid}_${gv}`} maxHeight="34vh" />
        </>
      )}
    </div>
  )
}

// Stock left of a grid: what the stores could still take on its plan, and the rest.
function FitBar({ go, rest }) {
  const tot = (go || 0) + (rest || 0) || 1
  return (
    <div className="flex h-3 w-full min-w-[160px] rounded overflow-hidden bg-gray-100">
      {go > 0 && <div title={`Could still go: ${fmt(go)}`} style={{ width: `${go / tot * 100}%`, background: '#1baf7a' }} className="border-r border-white" />}
      {rest > 0 && <div title={`No store needs: ${fmt(rest)}`} style={{ width: `${rest / tot * 100}%`, background: '#eda100' }} />}
    </div>
  )
}
const FIT_PARTS = [
  { l: 'Could still go', c: '#1baf7a', tip: 'Stock left the stores could still take on the grid\'s plan: sizes they asked for, each store up to its need left.' },
  { l: 'No store needs', c: '#eda100', tip: 'Stock left beyond what the stores need on the grid\'s plan.' },
]

function GridRoomView({ data, meta, mc, batchId, onOpenValue }) {
  const ctx = useContext(WhyCtx)
  const grids = useMemo(() => roomGrids(data, meta), [data, meta])
  const ranked = grids.filter(g => g.checked && g.grid !== 'MJ').sort((a, b) => b.NO_ROOM - a.NO_ROOM)
  const [pick, setPick] = useState(null)
  const [vs, setVs] = useState(null)           // { row, kind: 'GO' | 'NO_NEED' } — stores behind a value's figure
  const vsRef = useRef(null)
  const sel = grids.find(g => g.grid === (pick || ranked[0]?.grid || grids[0]?.grid))
  useEffect(() => { setVs(null) }, [sel?.grid, mc])
  useEffect(() => { if (vs) vsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }, [vs?.row?.GRID_VAL, vs?.kind]) // eslint-disable-line react-hooks/exhaustive-deps
  // Could still go of the selected grid (each store's asks capped at its need
  // left in the value) and of the MAJ_CAT (the "Size by size" line).
  useEffect(() => { if (sel && ctx) { ctx.ensureFit(mc, sel.grid); ctx.ensureFit(mc, 'MJ') } }, [sel?.grid, mc]) // eslint-disable-line react-hooks/exhaustive-deps
  const fit = sel ? ctx?.fit?.[`${mc}|${sel.grid}`] : null
  const mfit = ctx?.fit?.[`${mc}|MJ`]
  const fitRows = fit?.status === 'ready' ? (fit.data.grids?.[sel.grid] || []) : null
  const values = useMemo(() => {
    if (!sel) return []
    const by = Object.fromEntries((fitRows || []).map(f => [f.GRID_VAL, f]))
    return sel.values.map(v => {
      if (!fitRows) return { ...v, FIT: null, NO_NEED: null, OVER_PLAN: null, NOT_ASKED: null, ASKED: null }
      const f = by[v.GRID_VAL]
      const b = blockOf(f)
      return { ...v, _fit: f, FIT: f ? f.FIT : 0, NO_NEED: f ? f.NO_NEED : 0, OVER_PLAN: f ? f.OVER_PLAN : 0,
               NOT_ASKED: f ? f.NOT_ASKED : 0, ASKED: f ? f.ASKED : 0, BLOCK: b ? `${b.area} · ${b.rule}` : '', BLOCK_Q: b ? b.q : 0 }
    })
  }, [sel, fitRows])
  if (!data) return <Loading text="Loading every grid of this MAJ_CAT…" />
  const mjFit = mfit?.status === 'ready' ? mfit.data.grids?.MJ?.[0] : null
  const mj = grids.find(g => g.grid === 'MJ')
  const unchecked = grids.filter(g => !g.checked).map(g => g.grid)
  // Every grid's could still go comes with any one grid's read (one read per MAJ_CAT).
  const allFits = (fit?.status === 'ready' && fit.data.grids) || (mfit?.status === 'ready' && mfit.data.grids) || null
  const gsum = (gn) => {
    const vs = allFits?.[gn]
    return vs ? { FIT: vs.reduce((t, v) => t + v.FIT, 0), NO_NEED: vs.reduce((t, v) => t + v.NO_NEED, 0) } : { FIT: null, NO_NEED: null }
  }
  const gridRows = grids.map(g => ({ ...g, CHECK: gridCheckLabel(g.meta, g.grid, g.applies), ...gsum(g.grid) }))
  const necks = allFits ? gridRows.filter(g => g.checked && g.grid !== 'MJ' && g.NO_NEED > 0).sort((a, b) => b.NO_NEED - a.NO_NEED) : []
  const gridCols = [
    { k: 'grid', l: 'GRID', cls: 'font-semibold',
      render: g => <>{g.grid}{necks[0]?.grid === g.grid && <span className="ml-1 px-1 rounded bg-red-50 text-red-700 text-[9px] font-semibold">BOTTLENECK</span>}</> },
    { k: 'CHECK', l: 'ALLOCATOR',
      render: g => <span title={g.applies === false ? `GH_${g.grid} = 0 for this MAJ_CAT in the run: the allocator skipped this grid.` : undefined}>{g.CHECK}</span> },
    { k: 'MSA_LEFT', l: 'STOCK LEFT', num: true },
    { k: 'BAR', l: 'STOCK LEFT ON THIS GRID\'S PLAN', cls: 'w-[28%] min-w-[180px]', sortVal: g => g.NO_NEED, sortNum: true,
      render: g => (g.FIT == null ? <span className="text-gray-300">…</span> : <FitBar go={g.FIT} rest={g.NO_NEED} />),
      tip: 'Could still go (green) and no store needs (amber) of the stock left, on this grid\'s plan. Sorts by NO STORE NEEDS.' },
    { k: 'FIT', l: 'COULD STILL GO', num: true, render: g => (g.FIT == null ? <span className="text-gray-300">…</span> : kfmt(g.FIT)),
      tip: 'Σ of the grid\'s values: what the stores asked for in the sizes left, each store up to its need left in the value — whole pieces.' },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, cls: 'font-semibold', render: g => (g.NO_NEED == null ? <span className="text-gray-300">…</span> : kfmt(g.NO_NEED)),
      tip: 'Stock left − could still go: stock no store needs on this grid\'s plan.' },
    { k: 'REQ_LEFT', l: 'STILL NEEDED', num: true, tip: 'What the stores still need in this grid after the run: Σ over its values of plan − stock − shipped (MJ: the MAJ_CAT\'s). Grids are separate plans, so their totals differ.' },
    { k: 'REQ_NO_STOCK', l: 'NEEDED, NO STOCK IN ITS VALUE', num: true,
      tip: 'What the stores still need in this grid\'s values where no stock is left.' },
  ]
  // COULD STILL GO / NO STORE NEEDS of a value open its stores (not the value's own analysis);
  // the total row (no GRID_VAL) stays a plain number.
  const figLink = (r, kind, v) => (v > 0 && r.GRID_VAL != null
    ? <button onClick={(e) => { e.stopPropagation(); setVs({ row: r, kind }) }}
              title={kind === 'GO' ? 'Stores that asked for this stock and did not get it' : 'Sizes no store asked for, and the stores where this value needs nothing'}
              className="underline decoration-dotted decoration-indigo-400 underline-offset-2 hover:text-indigo-700">{kfmt(v)}</button>
    : kfmt(v))
  const valCols = sel ? [
    { k: 'GRID_VAL', l: sel.grid === 'MJ' ? 'MAJ_CAT' : sel.grid, cls: 'font-medium text-indigo-700' },
    { k: 'STATUS', l: 'STATUS', sortVal: r => ROOM_STATUS[r.STATUS]?.l, render: r => <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium whitespace-nowrap ${ROOM_STATUS[r.STATUS]?.cls}`}>{ROOM_STATUS[r.STATUS]?.l}</span> },
    { k: 'WHAT', l: 'WHAT IT MEANS · WHAT TO DO', cls: 'text-gray-600 whitespace-normal min-w-[280px]', render: r => ROOM_STATUS[r.STATUS]?.what(sel.attr, sel.checked) },
    { k: 'REQ_OP', l: 'NEED AT START', num: true, tip: 'Σ over the stores of the value\'s plan − stock before the run (0 where the stock covers the plan) — listing <grid>_REQ.' },
    { k: 'SHIP_QTY', l: 'SHIPPED', num: true },
    { k: 'REQ_REM', l: 'STILL NEEDED', num: true, cls: 'font-semibold',
      tip: `Need at start − shipped, store by store: what the stores still need in this ${sel.grid === 'MJ' ? 'MAJ_CAT' : `${sel.grid} value`} after the run. COULD STILL GO is capped by each store's part of this.` },
    { k: 'MSA_QTY', l: 'MSA', num: true }, { k: 'LEFT', l: 'STOCK LEFT', num: true, cls: 'font-semibold' },
    { k: 'FIT', l: 'COULD STILL GO', num: true, cls: 'font-semibold', render: r => (r.FIT == null ? <span className="text-gray-300">…</span> : figLink(r, 'GO', r.FIT)),
      tip: `Stock left the stores could still take on the ${sel.grid === 'MJ' ? 'MAJ_CAT' : sel.grid} plan: what they asked for in its sizes left, each store only up to its need left in this ${sel.grid === 'MJ' ? 'MAJ_CAT' : 'value'} (plan − stock − shipped), and no more than each size's stock left. BLOCKED BY shows the rule that stopped it. Click the value for those stores.` },
    { k: 'BLOCK', l: 'BLOCKED BY', why: true, sortVal: r => r.BLOCK_Q, render: r => <BlockCell r={r} />,
      tip: 'The rule that stopped most of COULD STILL GO; hover for every rule with its quantity.' },
    { k: 'NO_NEED', l: 'NO STORE NEEDS', num: true, render: r => (r.NO_NEED == null ? <span className="text-gray-300">…</span> : figLink(r, 'NO_NEED', r.NO_NEED)),
      tip: 'Stock left − could still go: asked for by stores whose plan for the value is already met, or in sizes nobody asked for. Click the value for those sizes and the stores where this value needs nothing.' },
    { k: 'SHORT', l: 'STORES SHORT', num: true, tip: 'Stores that still need the value after the run (STILL NEEDED > 0 at the store).' },
  ] : []
  return (
    <div className="space-y-3">
      {data.mj_split_ready === false && (
        <div className="rounded border border-amber-200 bg-amber-50 px-3 py-1.5 text-[11px] text-amber-900 inline-flex items-center gap-1.5">
          <Loader2 className="w-3 h-3 animate-spin" />Working out the MAJ_CAT split of this batch's grid values (one time, about a minute) — until then a value's need is its own grid requirement. This view refreshes by itself.
        </div>
      )}
      <div className="rounded-lg border border-indigo-100 bg-indigo-50/40 px-3 py-2 space-y-1 text-[12px] text-gray-700">
        {mj && (
          <div>• <b>MAJ_CAT:</b> {kfmt(mj.MSA_LEFT)} stock left, stores still need {kfmt(mj.REQ_LEFT)}.{' '}
            {mjFit ? <>
              <b>{kfmt(mjFit.FIT)}</b> could still go (sizes stores asked for, within that need) — stopped by{' '}
              {fitCauses(mjFit).slice(0, 3).map(([k, q], i) => <span key={k}>{i ? ', ' : ''}<b>{AREA_BY[k].l}</b> {kfmt(q)}</span>)};{' '}
              <b>{kfmt(mjFit.NO_NEED)}</b> no store needs ({kfmt(mjFit.OVER_PLAN)} asked by stores whose MAJ_CAT plan is met, {kfmt(mjFit.NOT_ASKED)} in sizes nobody asked for).
              {mfit.data.pooled && <span className="text-gray-500"> Stock is matched over both RDCs (this run drew across RDCs).</span>}
            </> : mfit?.status === 'loading' ? <span className="text-gray-400 inline-flex items-center gap-1"><Loader2 className="w-3 h-3 animate-spin" />Matching the stock left to the stores' size needs and plans (first time up to 2 minutes)…</span>
              : mfit?.status === 'error' ? <span className="text-red-600">Size check not available: {mfit.error}</span> : null}
          </div>
        )}
        {fit?.status === 'loading' && sel?.grid !== 'MJ' && <div className="text-gray-400 inline-flex items-center gap-1"><Loader2 className="w-3 h-3 animate-spin" />Matching {sel.grid}'s stock left to the stores' size needs and plans (first time up to 2 minutes)…</div>}
        {fit?.status === 'error' && sel?.grid !== 'MJ' && <div className="text-red-600">Size check of {sel.grid} not available: {fit.error}</div>}
        {necks.slice(0, 3).map((g, i) => (
          <div key={g.grid}>• {i === 0 ? <b>Main bottleneck — {g.grid}</b> : <b>{g.grid}</b>} ({gridCheckLabel(g.meta, g.grid, g.applies).toLowerCase()}):{' '}
            <b>{kfmt(g.NO_NEED)}</b> of the stock left ({pct(g.MSA_LEFT ? g.NO_NEED / g.MSA_LEFT * 100 : null)}) no store needs on this grid's plan; {kfmt(g.FIT)} could still go.
            {g.REQ_NO_STOCK > 0 && <> Stores still need <b>{kfmt(g.REQ_NO_STOCK)}</b> in {g.grid} values where no stock is left.</>}
          </div>
        ))}
        {unchecked.length > 0 && <div className="text-gray-500">• {unchecked.join(', ')} {unchecked.length === 1 ? 'is' : 'are'} not checked by the allocator for this MAJ_CAT (Grid Builder setting, or GH_&lt;grid&gt; = 0 in the run), so {unchecked.length === 1 ? 'it does' : 'they do'} not hold stock back — shown for the mix only.</div>}
      </div>

      <div className="flex flex-wrap items-center gap-3 text-[10px] text-gray-500">
        {FIT_PARTS.map(r => (
          <HoverTip key={r.l} label={r.l} tip={r.tip} className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-sm" style={{ background: r.c }} />{r.l}</HoverTip>
        ))}
      </div>
      <ReviewTable key={`rooms|${mc}`} tableId="why-room-grids" rows={gridRows} columns={gridCols}
                   onRowClick={g => setPick(g.grid)} rowKey={g => g.grid} activeKey={sel?.grid} unit="grids"
                   rowCls={g => (g.checked ? '' : 'text-gray-400')} csvName={`grid_room_${mc}`} maxHeight="40vh" />
      {sel && vs && (
        <div ref={vsRef}>
          <ValueStores batchId={batchId} mc={mc} grid={sel.grid} row={vs.row} kind={vs.kind}
                       setKind={k => setVs(v => ({ ...v, kind: k }))} onBack={() => setVs(null)} />
        </div>
      )}
      {sel && (
        <div className={`space-y-1 ${vs ? 'hidden' : ''}`}>
          <div className="text-[11px] text-gray-600"><b>{sel.grid}</b> values of {mc} — click a value for what stopped it, its stores, options and MSA articles; click COULD STILL GO or NO STORE NEEDS for the stores behind that figure.</div>
          <ReviewTable key={`room|${mc}|${sel.grid}`} tableId="why-room-fit" rows={values} columns={valCols}
                       onRowClick={sel.grid === 'MJ' ? undefined : (r) => onOpenValue(r, sel.grid)}
                       rowKey={r => r.GRID_VAL} unit="values" totals={n => `Total · ${n}`}
                       defaultSort={{ k: 'LEFT', dir: 'desc' }} csvName={`grid_room_${mc}_${sel.grid}`} maxHeight="44vh" />
        </div>
      )}
    </div>
  )
}

/* ─────────────────────────────────────────────────────────────────────────
   Opening store stock (OP_STK) by SLOC — hover card and analysis on every
   OP_STK value. National MJ comes with the batch; a MAJ_CAT's stores, a grid's
   values and a store's MAJ_CATs are worked out on first hover
   (GET /msa-alloc-review/sloc, backend msa_alloc_sloc.py).
───────────────────────────────────────────────────────────────────────── */
const SLOC_GROUPS = [
  ['Store location', '#2a78d6'], ['In transit (STO)', '#eb6834'], ['Pipeline (PTL)', '#1baf7a'],
  ['Hub', '#eda100'], ['Pending allocation', '#e87ba4'], ['Other', '#9ca3af'],
]
const slocGroup = (code) => {
  const c = String(code)
  if (/^\d{4}$/.test(c)) return 'Store location'
  if (c === 'PEND_ALC') return 'Pending allocation'
  if (/^HUB/.test(c)) return 'Hub'
  if (/_STO_/.test(c)) return 'In transit (STO)'
  if (/_PTL_/.test(c)) return 'Pipeline (PTL)'
  return 'Other'
}
const groupColor = (g) => (SLOC_GROUPS.find(x => x[0] === g) || SLOC_GROUPS[5])[1]

function stockScope(r, kind, grid, werks) {
  const leaves = (r._rows || [r]).filter(x => !x._group)
  const n = leaves.length
  const one = leaves[0] || {}
  const gv = (x) => (grid !== 'MJ' && x.GRID_VAL != null ? ` · ${grid} ${x.GRID_VAL}` : '')
  let title
  if (!r._group) {
    title = kind === 'nat' ? r.MAJ_CAT
      : kind === 'val' ? `${r.MAJ_CAT}${gv(r)}`
      : kind === 'store' ? `${r.WERKS}${r.ST_NAME ? ` ${r.ST_NAME}` : ''} · ${r.MAJ_CAT}${gv(r)}`
      : `${werks} · ${r.MAJ_CAT}${gv(r)}`
  } else {
    title = kind === 'nat' ? (r.MAJ_CAT ? `${r.MAJ_CAT} (${n} MAJ_CATs)` : `All shown (${n} MAJ_CATs)`)
      : kind === 'val' ? `${one.MAJ_CAT} · all ${grid} values`
      : kind === 'store' ? `${one.MAJ_CAT}${grid !== 'MJ' ? ` · ${grid} ${one.GRID_VAL}` : ''} · ${n} stores`
      : `${werks} · ${n} rows`
  }
  return { kind, grid, werks, leaves, title, key: `${kind}|${grid}|${werks || ''}|${title}|${n}` }
}

// SLOC rows of one leaf, or { pending } / { error }.
function stockRowsOf(l, scope, ctx) {
  const { kind, grid, werks } = scope
  if (kind === 'nat') {
    const m = ctx.sloc.mj
    if (m.status === 'error') return { error: m.error }
    if (m.status !== 'ready') return { pending: true }
    return { rows: m.byMc[l.MAJ_CAT] || [] }
  }
  const key = kind === 'sview' ? `${grid}|w:${werks}` : `${grid}|mc:${l.MAJ_CAT}`
  const e = ctx.sloc.scoped[key]
  if (!e || e.status === 'loading') return { pending: true }
  if (e.status === 'error') return { error: e.error }
  const sameVal = (x) => grid === 'MJ' || x.GRID_VAL === l.GRID_VAL
  return { rows: e.rows.filter(x => (kind === 'val' ? x.GRID_VAL === l.GRID_VAL
    : kind === 'store' ? x.WERKS === l.WERKS && sameVal(x)
    : x.MAJ_CAT === l.MAJ_CAT && sameVal(x))) }
}

function stockStats(scope, ctx) {
  const total = sumOf(scope.leaves, 'OP_STK')
  const bySloc = {}
  const perLeaf = []
  let pending = false
  let error = null
  scope.leaves.forEach(l => {
    const got = stockRowsOf(l, scope, ctx)
    if (got.pending) { pending = true; return }
    if (got.error) { error = got.error; return }
    const mine = {}
    got.rows.forEach(x => {
      const q = Number(x.QTY || 0)
      bySloc[x.SLOC] = (bySloc[x.SLOC] || 0) + q
      mine[x.SLOC] = (mine[x.SLOC] || 0) + q
    })
    perLeaf.push({ leaf: l, slocs: mine })
  })
  const slocs = Object.entries(bySloc).map(([SLOC, QTY]) => ({ SLOC, QTY, GROUP: slocGroup(SLOC), SHARE: total ? QTY / total * 100 : null }))
    .sort((a, b) => b.QTY - a.QTY)
  const groups = SLOC_GROUPS.map(([g, c]) => ({ g, c, QTY: sumOf(slocs.filter(x => x.GROUP === g), 'QTY') })).filter(x => x.QTY)
  const split = sumOf(slocs, 'QTY')
  return { total, slocs, groups, split, rest: total - split, perLeaf, pending, error }
}

function ensureStock(scope, ctx) {
  if (scope.kind === 'nat') return
  if (scope.kind === 'sview') { ctx.ensureSloc(scope.grid, { werks: scope.werks }); return }
  ;[...new Set(scope.leaves.map(l => l.MAJ_CAT))].forEach(mcName => ctx.ensureSloc(scope.grid, { mc: mcName }))
}

function GroupBar({ groups, total }) {
  return (
    <div className="flex h-2.5 w-full rounded overflow-hidden bg-gray-100">
      {groups.map(x => <div key={x.g} title={`${x.g}: ${fmt(x.QTY)}`} style={{ width: `${total ? x.QTY / total * 100 : 0}%`, background: x.c }} className="border-r border-white last:border-r-0" />)}
    </div>
  )
}

function StockCard({ scope, rect }) {
  const ctx = useContext(WhyCtx)
  const s = stockStats(scope, ctx)
  const w = 380
  const left = Math.max(8, Math.min(rect.left - 60, window.innerWidth - w - 8))
  const pos = window.innerHeight - rect.bottom < 320 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }
  const top = s.slocs.slice(0, 8)
  return (
    <div className="fixed z-[80] pointer-events-none bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug"
         style={{ left, width: w, ...pos }}>
      <div className="pb-1">
        <div className="font-semibold text-gray-800 truncate">Opening store stock · {scope.title}</div>
        <div className="mt-0.5">OP_STK <span className="font-mono font-semibold text-gray-900">{kfmt(s.total)}</span> at run start, by SLOC</div>
      </div>
      <div className="px-3 py-2 space-y-1">
        {s.pending ? (
          <div className="flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the run's stock by SLOC{scope.kind === 'nat' ? '…' : ' (first time takes up to ~20 s)…'}</div>
        ) : s.error ? <div className="text-red-600">Not available: {s.error}</div> : (
          <>
            {s.groups.length > 0 && <GroupBar groups={s.groups} total={s.total} />}
            <div className="flex flex-wrap gap-x-3 text-[10px]">
              {s.groups.map(x => <span key={x.g} className="inline-flex items-center gap-1"><span className="w-2 h-2 rounded-sm" style={{ background: x.c }} />{x.g} <span className="font-mono text-gray-800">{pct(s.total ? x.QTY / s.total * 100 : null)}</span></span>)}
            </div>
            {top.map(x => (
              <div key={x.SLOC} className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-sm shrink-0" style={{ background: groupColor(x.GROUP) }} />
                <span className="font-medium text-gray-800 truncate">{x.SLOC}</span>
                <span className="ml-auto font-mono text-gray-900">{kfmt(x.QTY)}</span>
                <span className="w-10 text-right text-gray-400">{pct(x.SHARE)}</span>
              </div>
            ))}
            {s.slocs.length > top.length && <div className="text-[10px] text-gray-400">+ {s.slocs.length - top.length} more SLOCs</div>}
            {Math.abs(s.rest) >= 1 && <div className="text-[10px] text-gray-400">Not in a SLOC column: {kfmt(s.rest)}</div>}
          </>
        )}
      </div>
      <div className="px-3 py-1.5 border-t border-gray-100 text-[10px] text-indigo-600">Click the value for every SLOC and the split by {scope.leaves.length > 1 ? 'row' : scope.kind === 'nat' || scope.kind === 'val' ? 'store' : 'SLOC'}</div>
    </div>
  )
}

/* OP_STK value: hover → card, click → analysis. kind: nat (MJ national),
   val (grid value of a MAJ_CAT), store (store of a MAJ_CAT drill), sview
   (MAJ_CAT of the store view). */
function OpStkCell({ r, kind, grid = 'MJ', werks }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const timer = useRef(null)
  useEffect(() => () => clearTimeout(timer.current), [])
  if (!ctx || r == null) return kfmt(r?.OP_STK)
  const scope = () => stockScope(r, kind, grid, werks)
  const enter = (e) => {
    const el = e.currentTarget
    clearTimeout(timer.current)
    timer.current = setTimeout(() => { ensureStock(scope(), ctx); setRect(el.getBoundingClientRect()) }, 250)
  }
  const leave = () => { clearTimeout(timer.current); setRect(null) }
  return (
    <span onMouseEnter={enter} onMouseLeave={leave}
          onClick={(e) => { e.stopPropagation(); leave(); const sc = scope(); ensureStock(sc, ctx); ctx.openStock(sc) }}
          className="cursor-pointer underline decoration-dotted decoration-sky-500 underline-offset-2 hover:text-indigo-700">
      {kfmt(r.OP_STK)}
      {rect && createPortal(<StockCard scope={scope()} rect={rect} />, document.body)}
    </span>
  )
}

/* MJ_REQ_REM of a store (Stores tab): hover → its need left grid by grid
   (GET /size-fit/store-grids) as a table — per grid whether the run checks it,
   values short, plan, stock, shipped, need left, the MSA left and the options
   left passing the TBL size check, and the options that would fill it
   (CEIL(need left ÷ the store's option MBQ), user 2026-11-26). The card
   stays open while the pointer is on it; hovering a grid row opens a second card
   with every value of that grid at the store. */
// hand-drawn hover tables (rows that open a second card, clickable counts) draw with the shared hover
// look (HoverTable.jsx HT, user 2026-12-09: "hover should be looks like same msa rem opts")
const HT_TH = HT.th
const HT_TD = `${HT.td} whitespace-nowrap`
const HT_NUM = `${HT_TD} ${HT.num}`

const remOptsTxt = (o, k = 'OPTS_OK', n = 'OPTS_LEFT') => (o[n] == null ? '—' : o[n] > 0
  ? <span><span className={o[k] > 0 ? 'text-emerald-700 font-semibold' : 'text-red-600 font-semibold'}>{fmt(o[k])}</span><span className="text-gray-400">/{fmt(o[n])}</span></span>
  : '0')

// MSA REM OPTS of a store's grid / value (user 2026-11-26: "add hover in every where where msa rem opts"): hover =
// the options behind the figure — keys = 'GEN_ART|CLR' of the options with MSA left there (store-grids REM_KEYS)
function RemOptsHover({ mc, keys, label }) {
  const ctx = useContext(WhyCtx)
  const s = useOptRemOptions(ctx.xs.batchId, mc)
  if (s.status !== 'ready') {
    return <span className="flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />{s.status === 'error' ? `Not available: ${s.error}` : 'Reading the options…'}</span>
  }
  const want = keys ? new Set(keys) : null
  const opts = s.data.items.filter(o => !want || want.has(`${o.GEN_ART_NUMBER}|${String(o.CLR || '').trim().toUpperCase()}`))
    .sort((a, b) => (b.PASS - a.PASS) || (b.LEFT_Q - a.LEFT_Q))
  const ok = opts.filter(o => o.PASS)
  const top = opts.slice(0, 20)
  const sum = (rows, k) => rows.reduce((t, o) => t + Number(o[k] || 0), 0)
  return (
    <HoverTable
      title={`${mc}${label ? ` · ${label}` : ''} · ${fmt(ok.length)} of ${fmt(opts.length)} options with MSA left pass the TBL size check`}
      head={['GEN ART', 'CLR', 'MSA LEFT', 'SIZES LEFT', 'SIZE CONT % LEFT', 'TBL CHECK', 'SIZES GONE', 'CAN COVER']}
      align={['left', 'left', 'right', 'right', 'right', 'left', 'left', 'right']}
      rows={top.map(o => [o.GEN_ART_NUMBER, o.CLR, kfmt(o.LEFT_Q), `${o.SIZES_LEFT}/${o.SIZES}`,
                          o.SHARE == null ? '—' : `${(o.SHARE * 100).toFixed(1)}%`, orCheckCell(o), o.SZ_GONE || '—',
                          o.CAN_COVER > 0 ? fmt(o.CAN_COVER) : '—'])}
      foot={[['Passing', '', kfmt(sum(ok, 'LEFT_Q')), '', '', fmt(ok.length), '', fmt(sum(ok, 'CAN_COVER'))],
             ['All', '', kfmt(sum(opts, 'LEFT_Q')), '', '', fmt(opts.length), '', fmt(sum(opts, 'CAN_COVER'))]]}
      note={`${opts.length > top.length ? `Top ${top.length} of ${opts.length} (passing first, most MSA left). ` : ''}Options with MSA left ≥ 1 (every RDC). TBL check = the run's size check on the sizes left (${orCheckText(ctx.optRem?.check)}). Can cover = FLOOR(MSA left ÷ the option's average OPT_MBQ).`} />
  )
}

function RemOptsCell({ o, mc, keys, label, k = 'OPTS_OK', n = 'OPTS_LEFT' }) {
  const h = useHoverRect()
  if (!o || o[n] == null) return '—'
  if (!(o[n] > 0) || !mc) return remOptsTxt(o, k, n)          // a 0 has no hover
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close(true)}
          className="cursor-help underline decoration-dotted decoration-amber-500 underline-offset-2 whitespace-nowrap">
      {remOptsTxt(o, k, n)}
      {h.rect && createPortal(
        <FloatCard at={{ x: h.rect.left, y: h.rect.bottom, top: h.rect.top }} width={700} className="p-2">
          <RemOptsHover mc={mc} keys={keys} label={label} />
        </FloatCard>, document.body)}
    </span>
  )
}

// Full screen of a card with two levels (grids → values; user 2026-11-26: "hover in hover not working in
// case of full screen", "add display option as like others"): both as the page's tables (Columns, Display,
// Autofit, Fit to screen, Export) side by side — stacked on a narrow screen. The row under the pointer on
// the left picks what the right shows (its first cell carries data-pick); a click keeps it.
function usePick() {
  const [p, setP] = useState(null)
  return {
    grid: p?.grid, pinned: !!p?.pinned,
    hover: (g) => setP(x => (x?.pinned || x?.grid === g ? x : { grid: g })),
    click: (g) => setP(x => (x?.grid === g && x.pinned ? { grid: g } : { grid: g, pinned: true })),
    release: () => setP(x => (x ? { grid: x.grid } : x)),
    pin: () => setP(x => (x ? { grid: x.grid, pinned: true } : x)),     // keep the grid shown now
    clear: () => setP(null),
  }
}

// A card opened full screen (grids → values; user 2026-11-27: "in full screen mode when click on any grid than open new
// model with there grid values"): the grids fill the card; a grid clicked opens its values as a window on top of them
// (← back / Esc back to the grids; Esc again closes the card) — the same pattern as the MAJ_CAT → store → option windows.
// Inside the card every table is already full screen: its Exit full screen closes the card (onClose).
// win = a grid is open; winTitle, onBack (close it) come from the card.
function FullSplit({ left, right, win, winTitle, onBack, onClose }) {
  const host = useMemo(() => ({ full: true, toggle: () => onClose?.() }), [onClose])
  useEffect(() => {
    if (!win) return undefined
    const k = (e) => {
      if (e.key !== 'Escape' || document.querySelector('.fixed.z-\\[66\\]')) return   // a table's popup closes first
      e.stopImmediatePropagation()                                                   // the values only, not the card
      onBack?.()
    }
    window.addEventListener('keydown', k, true)
    return () => window.removeEventListener('keydown', k, true)
  }, [win, onBack])
  return (
    <GhFullHost.Provider value={host}>
      <div className="flex-1 min-h-0 overflow-auto p-2">{left}</div>
      {win && right && (
        <DrillWindow z={10} back="grids" onBack={onBack} onExit={onClose} exitLabel="Close" title={winTitle || 'Values'}>
          {right}
        </DrillWindow>
      )}
    </GhFullHost.Provider>
  )
}

function PickHead({ text }) {
  return (
    <div className="px-2 py-1 mb-1 rounded bg-violet-50 font-semibold text-gray-800 text-[11px] flex items-center gap-2">
      <span>{text}</span>
    </div>
  )
}

const FULL_H = 'calc(100vh - 250px)'
const NC = (k, l, x = {}) => ({ k, l, num: true, ...x })

// the store's MJ_REQ_REM card, full screen: grids | the picked grid's values
function StoreGridFull({ grids, werks, metaOf, mc, onClose }) {
  const pk = usePick()
  // the same way on as the drills (user 2026-11-27: "same feature in case of full screen than same working pattern as
  // earlier"): a value opens the store's drill on that grid with the value picked (its options → an option's sizes),
  // › beside a grid opens it on that grid's tab (MJ: its options) — in full screen each in its own window
  const ctx = useContext(WhyCtx)
  const open = ctx?.openStoreAt ? (g, v) => (e) => { e.stopPropagation(); ctx.openStoreAt(werks, mc, g, v) } : null
  const rows = useMemo(() => grids.map(g => ({ ...g, CHECKED: gridCheckLabel(metaOf(g), g.GRID, g.APPLIES) })), [grids]) // eslint-disable-line react-hooks/exhaustive-deps
  const picked = rows.find(g => g.GRID === pk.grid)
  const hasRem = grids.some(g => g.OPTS_LEFT != null)
  const rem = hasRem ? [NC('OPTS_OK', 'MSA REM OPTS', { total: false,
    render: o => (o._group ? '' : <RemOptsCell o={o} mc={mc} keys={o.REM_KEYS} label={`${picked?.GRID || ''} ${o.VAL ?? ''}`.trim()} />),
    tip: 'Options with MSA left that pass the run\'s TBL size check / all options with MSA left' })] : []
  const gcols = [
    { k: 'GRID', l: 'GRID', cls: 'font-medium', render: g => (
      <span data-pick={g.GRID} className="inline-flex items-center gap-1">{g.GRID}
        {open && !g._group && (
          <button onClick={open(g.GRID, null)} title={g.GRID === 'MJ' ? `Open ${werks}'s drill: its options in ${mc}` : `Open ${werks}'s drill on ${g.GRID}: every value at the store`}
                  className="px-0.5 rounded text-indigo-500 hover:text-indigo-800 hover:bg-indigo-50"><ChevronRight className="w-3.5 h-3.5" /></button>
        )}
      </span>) },
    { k: 'CHECKED', l: 'CHECKED', render: g => <span className={g.CHECKED.startsWith('Checked') ? 'text-indigo-700' : 'text-gray-400'}>{g.CHECKED}</span> },
    NC('SHORT', 'VALUES SHORT / ALL', { total: false, render: g => `${g.SHORT}/${g.VALUES}`,
      tip: 'Values of the grid the store is short in (need left > 0) / every value it has a plan row in' }),
    NC('MBQ', 'PLAN'), NC('STK', 'STOCK'), NC('SHIP_QTY', 'SHIPPED'), NC('REQ_REM', 'NEED LEFT', { cls: 'font-semibold' }),
    NC('MSA_LEFT', 'MSA LEFT', { total: false, cls: 'text-emerald-700',
      tip: 'MSA left of the options in the values the store is short in (of this grid)', render: g => (g.REQ_REM > 0 ? kfmt(Math.max(g.MSA_LEFT || 0, 0)) : '—') }),
    ...(hasRem ? [NC('OPTS_OK', 'MSA REM OPTS', { total: false,
      render: g => (g.REQ_REM > 0 ? <RemOptsCell o={g} mc={mc} keys={g.REM_KEYS} label={`${g.GRID} · values short`} /> : '—'),
      tip: "In the values the store is short in: options with MSA left that pass the run's TBL size check / all options with MSA left" })] : []),
    NC('OPTS', 'OPTIONS', { cls: 'font-semibold text-violet-700', render: g => (g.REQ_REM > 0 ? fmt(g.OPTS) : '—'),
      tip: 'Σ CEIL(need left ÷ the store\'s option MBQ) over the short values' }),
  ]
  const vcols = picked ? [
    { k: 'VAL', l: picked.GRID, cls: 'font-medium', render: v => (v._group || !open ? (v.VAL || '—') : (
      <button onClick={open(picked.GRID, v.VAL)} title={`Open ${werks}'s options in ${picked.GRID} ${v.VAL || ''} (the store's drill; an option opens its sizes)`}
              className="text-indigo-700 hover:underline">{v.VAL || '—'}</button>)) },
    NC('MBQ', 'PLAN'), NC('STK', 'STOCK'), NC('SHIP_QTY', 'SHIPPED'), NC('REQ_REM', 'NEED LEFT', { cls: 'font-semibold' }),
    NC('MSA', 'MSA AT RUN'), NC('MSA_LEFT', 'MSA LEFT', { cls: 'text-emerald-700' }), ...rem,
    NC('OPT_MBQ', 'PCS / OPTION', { total: false, tip: 'The store\'s option MBQ: average OPT_MBQ of its options in the value (ACS_D only where it has none)',
      render: v => (v.OPTS_BASIS === 'ACS_D' ? (v.ACS_D ? `${kfmt(v.ACS_D)} ACS` : '—') : (v.OPT_MBQ ? Number(v.OPT_MBQ).toFixed(1) : '—')) }),
    NC('OPTS', 'OPTIONS', { cls: 'font-semibold text-violet-700', tip: 'CEIL(need left ÷ pcs / option)',
      render: v => (v._group ? fmt(v.OPTS) : v.REQ_REM > 0 ? (v.OPTS == null ? '?' : fmt(v.OPTS)) : '—') }),
  ] : []
  return (
    <FullSplit win={pk.pinned && !!picked} winTitle={picked ? `${picked.GRID} at ${werks} · ${mc}` : ''}
      onBack={pk.clear} onClose={onClose}
      left={<ReviewTable key="sg-grids" tableId="store-grids" rows={rows} columns={gcols} rowKey={g => g.GRID} activeKey={pk.grid}
                         onRowClick={g => pk.click(g.GRID)} maxHeight={FULL_H} csvName={`store_grids_${werks}`} emptyText="No grids" />}
      right={picked ? (
        <>
          <PickHead pk={pk} text={`${picked.GRID} at ${werks} · ${picked.SHORT} of ${picked.VALUES} values short · ${picked.CHECKED}`} />
          <ReviewTable key={`sg-vals|${picked.GRID}`} tableId="store-grid-values" rows={picked.ROWS} columns={vcols} rowKey={v => v.VAL}
                       defaultSort={{ k: 'REQ_REM', dir: 'desc' }} totals={n => `Total · ${n} values`} maxHeight={FULL_H}
                       csvName={`store_grid_values_${werks}_${picked.GRID}`} emptyText="No values" />
        </>
      ) : <div className="px-3 py-3 text-gray-400">Point at a grid on the left for its values at this store.</div>} />
  )
}

// the excess grid-by-grid card, full screen: grids | the picked grid's values
function XsSplitFull({ grids, mc, werks, xd, open, onClose }) {
  const pk = usePick()
  const rows = useMemo(() => grids.map(g => ({ ...g, LIMIT: xsLimitOf(g),
    CHECKED: g.GRID === 'MJ' ? '—' : !g.PLANNED ? 'no plan — not counted' : g.ACTIVE ? 'Y' : g.ACTIVE === false ? 'N' : '?' })), [grids])
  const picked = rows.find(g => g.GRID === pk.grid && g.PLANNED && g.rows?.length)
  const S = (k, l, only) => NC(k, l, { render: v => (v._group ? kfmt(v[k]) : open(picked, v, only, v[k])) })
  const gcols = [
    { k: 'GRID', l: 'GRID', cls: 'font-medium', render: g => <span data-pick={g.GRID}>{g.GRID === 'MJ' ? 'MAJ_CAT' : g.GRID}</span> },
    { k: 'LIMIT', l: 'LIMIT' }, { k: 'CHECKED', l: 'CHECKED' },
    NC('VALUES_EXC', 'VALUES OVER', { total: false, render: g => (g.GRID === 'MJ' ? '—' : `${fmt(g.VALUES_EXC)}/${fmt(g.VALUES_N)}`) }),
    ...(werks ? [] : [NC('STORES_EXC', 'STORES >LIMIT')]), NC('EXC', 'EXCESS >LIMIT', { cls: 'font-semibold text-orange-700' }),
    ...(werks ? [] : [NC('STORES_EXC_X', `STORES >DISP+${xd}D`)]), NC('EXC_X', `EXCESS >DISP+${xd}D`, { cls: 'font-semibold text-orange-700' }),
    NC('RET', 'GRT QTY', { cls: 'text-emerald-700' }), ...(werks ? [] : [NC('STORES_SHORT', 'SHORT STORES')]),
    NC('SHORT', 'NEED LEFT', { cls: 'text-amber-700' }),
  ]
  const vname = picked ? { k: 'GRID_VAL', l: picked.GRID === 'MJ' ? 'MAJ_CAT' : picked.GRID, cls: 'font-medium',
    render: v => (v._group ? '' : <>{picked.GRID === 'MJ' ? mc : v.GRID_VAL || '—'}{!(v.NAT_PLAN > 0) && <span className="ml-1 text-[10px] text-red-600" title="No store has a plan for this value: all its stock is excess">planned nowhere</span>}</>) } : null
  const vcols = !picked ? [] : werks ? [
    vname, NC('DISP_Q', 'DISPLAY'), NC('MBQ_ORIG', 'PLAN 100%'), NC('LIM', 'LIMIT'), NC('LIM_X', `DISP+${xd}D`),
    NC('OP_STK', 'STORE STOCK'), NC('SHIP_QTY', 'IN TRANSIT'), NC('CL_STK', 'STOCK AFTER RUN', { cls: 'font-semibold' }),
    NC('EXC', 'EXCESS >LIMIT', { cls: 'font-semibold text-orange-700' }), NC('EXC_X', `EXCESS >DISP+${xd}D`, { cls: 'font-semibold text-orange-700' }),
    NC('RET', 'GRT QTY', { cls: 'text-emerald-700' }), NC('REQ_REM', 'NEED LEFT', { cls: 'text-amber-700' }),
  ] : [
    vname, NC('NAT_PLAN', 'PLAN 100%', { tip: 'The value\'s plan at all stores (MBQ@100%)' }),
    S('STORES_EXC', 'STORES >LIMIT', 'exc'), NC('EXC', 'EXCESS >LIMIT', { cls: 'font-semibold text-orange-700' }),
    S('STORES_EXC_X', `STORES >DISP+${xd}D`, 'exc_x'), NC('EXC_X', `EXCESS >DISP+${xd}D`, { cls: 'font-semibold text-orange-700' }),
    S('STORES_RET', 'GRT STORES', 'ret'), NC('RET', 'GRT QTY', { cls: 'text-emerald-700' }), NC('NOPLAN_RET', 'OF WHICH NO PLAN'),
    S('STORES_SHORT', 'SHORT STORES', 'short'), NC('SHORT', 'NEED LEFT', { cls: 'text-amber-700' }), NC('CAN_GO', 'CAN GO', { cls: 'font-semibold' }),
  ]
  return (
    <FullSplit win={pk.pinned && !!picked} winTitle={picked ? `${picked.GRID === 'MJ' ? 'MAJ_CAT' : picked.GRID} · excess${werks ? ` at ${werks}` : ''} · ${mc}` : ''}
      onBack={pk.clear} onClose={onClose}
      left={<ReviewTable key="xs-grids" tableId={`excess-split${werks ? '-store' : ''}`} rows={rows} columns={gcols} rowKey={g => g.GRID}
                         activeKey={pk.grid} onRowClick={g => pk.click(g.GRID)} maxHeight={FULL_H} csvName={`excess_grids_${mc}${werks ? `_${werks}` : ''}`} />}
      right={picked ? (
        <>
          <PickHead pk={pk} text={`${picked.GRID === 'MJ' ? 'MAJ_CAT' : picked.GRID} · ${picked.LIMIT}${werks ? ` · values at ${werks}` : ' · a store count opens those stores'}`} />
          <ReviewTable key={`xs-vals|${picked.GRID}`} tableId={`excess-split-values${werks ? '-store' : ''}`} rows={picked.rows} columns={vcols}
                       rowKey={v => v.GRID_VAL} defaultSort={{ k: 'EXC', dir: 'desc' }} totals={n => `Total · ${n} values`}
                       maxHeight={FULL_H} csvName={`excess_values_${mc}_${picked.GRID}${werks ? `_${werks}` : ''}`} emptyText="No values" />
        </>
      ) : <div className="px-3 py-3 text-gray-400">Point at a grid on the left for its values{werks ? ' at this store' : ''}.</div>} />
  )
}

// every value of one grid at the store: plan, stock, shipped, need left, the value's MSA (at the run / left),
// its options left passing the TBL size check, the store's option MBQ and the options that fill the need
function GridValuesTable({ g, mc }) {
  const sum = (k) => g.ROWS.reduce((t, v) => t + Number(v[k] || 0), 0)
  const hasRem = g.ROWS.some(v => v.OPTS_LEFT != null)
  return (
    <table data-hn-skip="" className={HT.table}>
      <thead className="sticky top-0 uppercase">
        <tr>
          <th className={`${HT_TH} text-left`}>{g.GRID}</th><th className={`${HT_TH} text-right`}>Plan</th>
          <th className={`${HT_TH} text-right`}>Stock</th><th className={`${HT_TH} text-right`}>Shipped</th>
          <th className={`${HT_TH} text-right`}>Need left</th>
          <th className={`${HT_TH} text-right`} title="MSA of the value's options at the run (every RDC when the run pooled them)">MSA at run</th>
          <th className={`${HT_TH} text-right`} title="MSA of the value's options left after the run">MSA left</th>
          {hasRem && <th className={`${HT_TH} text-right`} title="Options with MSA left that pass the run's TBL size check / all options with MSA left">MSA rem opts</th>}
          <th className={`${HT_TH} text-right`} title="The store's option MBQ: average OPT_MBQ of its options in the value (ACS_D only where it has none)">Pcs / option</th>
          <th className={`${HT_TH} text-right`} title="CEIL(need left ÷ pcs / option)">Options</th>
        </tr>
      </thead>
      <tbody>
        {g.ROWS.map(v => (
          <tr key={v.VAL} className={`border-t border-gray-100 ${v.REQ_REM > 0 ? 'text-gray-800' : 'text-gray-400'}`}>
            <td className={`${HT_TD} font-medium`}>{v.VAL || '—'}</td>
            <td className={HT_NUM}>{kfmt(v.MBQ)}</td><td className={HT_NUM}>{kfmt(v.STK)}</td>
            <td className={HT_NUM}>{kfmt(v.SHIP_QTY)}</td>
            <td className={`${HT_NUM} font-semibold`}>{kfmt(v.REQ_REM)}</td>
            <td className={HT_NUM}>{v.MSA == null ? '—' : kfmt(v.MSA)}</td>
            <td className={`${HT_NUM} ${v.MSA_LEFT > 0 ? 'text-emerald-700 font-semibold' : ''}`}>{v.MSA_LEFT == null ? '—' : kfmt(Math.max(v.MSA_LEFT, 0))}</td>
            {hasRem && <td className={HT_NUM}><RemOptsCell o={v} mc={mc} keys={v.REM_KEYS} label={`${g.GRID} ${v.VAL || ''}`} /></td>}
            <td className={HT_NUM}>{v.OPTS_BASIS === 'ACS_D'
              ? (v.ACS_D ? <span title="No option MBQ at the store: ACS_D">{kfmt(v.ACS_D)} <span className="text-amber-600">ACS</span></span> : '—')
              : (v.OPT_MBQ ? Number(v.OPT_MBQ).toFixed(1) : '—')}</td>
            <td className={`${HT_NUM} font-semibold text-violet-700`}>{v.REQ_REM > 0 ? (v.OPTS == null ? <span className="text-amber-600" title="No option MBQ or ACS_D">?</span> : fmt(v.OPTS)) : '—'}</td>
          </tr>
        ))}
        <tr className="bg-gray-50 font-semibold text-gray-800">
          <td className={HT_TD}>Total · {g.VALUES} values</td>
          <td className={HT_NUM}>{kfmt(sum('MBQ'))}</td><td className={HT_NUM}>{kfmt(sum('STK'))}</td>
          <td className={HT_NUM}>{kfmt(sum('SHIP_QTY'))}</td><td className={HT_NUM}>{kfmt(sum('REQ_REM'))}</td>
          <td className={HT_NUM}>{kfmt(sum('MSA'))}</td><td className={HT_NUM}>{kfmt(sum('MSA_LEFT'))}</td>
          {hasRem && <td className={HT_NUM}><RemOptsCell o={{ OPTS_OK: sum('OPTS_OK'), OPTS_LEFT: sum('OPTS_LEFT') }} mc={mc}
                                                    keys={[...new Set(g.ROWS.flatMap(v => v.REM_KEYS || []))]} label={`${g.GRID} · every value`} /></td>}
          <td className={HT_NUM}></td><td className={`${HT_NUM} text-violet-700`}>{fmt(g.OPTS)}</td>
        </tr>
      </tbody>
    </table>
  )
}

function GridValuesCard({ g, werks, label, at, mc }) {
  const w = Math.min(820, window.innerWidth - 16)
  const left = at.left - w - 8 >= 8 ? at.left - w - 8 : Math.min(at.right + 8, window.innerWidth - w - 8)
  const maxH = Math.round(window.innerHeight * 0.7)
  const top = Math.max(8, Math.min(at.top, window.innerHeight - Math.min(maxH, 110 + 20 * g.ROWS.length) - 8))
  return (
    <div className="fixed z-[81] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug flex flex-col"
         style={{ left, top, width: w, maxHeight: maxH }}>
      <div className="pb-1 shrink-0">
        <div className="font-semibold text-gray-800">{g.GRID} at {werks}</div>
        <div className="mt-0.5">{g.SHORT} of {g.VALUES} values short · <span className={label.startsWith('Checked') ? 'text-indigo-700' : 'text-gray-500'}>{label}</span></div>
      </div>
      <div className="overflow-auto"><GridValuesTable g={g} mc={mc} /></div>
    </div>
  )
}

function StoreGridCard({ werks, mc, rem, rect, onEnter, onLeave, full, onClose }) {
  const ctx = useContext(WhyCtx)
  const [pick, setPick] = useState(null)          // { grid, at: the card's left / right and the row's top }
  const cardRef = useRef(null)
  useEffect(() => { if (full) ctx.ensureStoreGrids(mc, werks) }, [full, mc, werks]) // eslint-disable-line react-hooks/exhaustive-deps
  const s = ctx.storeGrids[`${mc}|${werks}`]
  const w = Math.min(900, window.innerWidth - 16)
  const box = full ? null : { left: Math.max(8, Math.min(rect.left - 280, window.innerWidth - w - 8)), width: w,
    ...(window.innerHeight - rect.bottom < 360 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }) }
  const shell = cardShell(full, box)
  const metaOf = (g) => ({ group: g.GROUP, sec_cap: g.SEC_CAP, sec_cap_pct: g.CAP_PCT })
  const grids = s?.status === 'ready' ? s.data.grids : []
  const mj = grids.find(g => g.GRID === 'MJ')
  const picked = pick && grids.find(g => g.GRID === pick.grid)
  const hasRem = grids.some(g => g.OPTS_LEFT != null)
  const hoverRow = (g, e) => {
    if (g.GRID === 'MJ' || !g.ROWS?.length) { setPick(null); return }
    const c = cardRef.current?.getBoundingClientRect()
    setPick({ grid: g.GRID, at: { left: c?.left ?? box.left, right: c?.right ?? box.left + w, top: e.currentTarget.getBoundingClientRect().top } })
  }
  return (
    <div ref={cardRef} onMouseEnter={full ? undefined : onEnter} onMouseLeave={full ? undefined : () => { setPick(null); onLeave() }}
         onClick={(e) => e.stopPropagation()} className={shell.className} style={shell.style}>
      <div className="pb-1 shrink-0 flex items-start gap-2">
        <div className="min-w-0">
          <div className="font-semibold text-gray-800 truncate">{werks}{ctx.storeNames?.[werks] ? ` ${ctx.storeNames[werks]}` : ''} · {mc}</div>
          <div className="mt-0.5">MJ_REQ_REM <span className="font-mono font-semibold text-gray-900">{kfmt(rem)}</span> — need left in each grid at this store · {full ? 'click a grid for its values (a window on top; ← back or Esc) · a value (or › beside a grid) opens the store\'s drill there' : 'hover a grid for its values'}</div>
          {mj && <div className="mt-0.5">MAJ_CAT: MSA at the run <span className="font-mono font-semibold text-gray-900">{kfmt(mj.MSA_ALL ?? mj.MSA)}</span> · left <span className="font-mono font-semibold text-emerald-700">{kfmt(Math.max((mj.MSA_LEFT_ALL ?? mj.MSA_LEFT) || 0, 0))}</span>{s.data.pooled ? ' (every RDC, pooled run)' : s.data.rdc ? ` (at ${s.data.rdc})` : ''}{hasRem && <> · options left passing the TBL size check <RemOptsCell o={mj} mc={mc} keys={mj.REM_KEYS_ALL} label="every option" k="OPTS_OK_ALL" n="OPTS_LEFT_ALL" /></>}{s.data.opt_mbq ? <> · store option MBQ {Number(s.data.opt_mbq).toFixed(1)}</> : null}</div>}
        </div>
        <CardFullBtn full={full} onClose={onClose} onExpand={() => { onLeave?.(); ctx.openFull({ kind: 'storegrid', mc, werks, rem }) }} />
      </div>
      <div className={full ? 'flex-1 min-h-0 flex flex-col' : ''}>
        {!s || s.status === 'loading' ? (
          <div className="px-3 py-2 flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the store's grids (first open of a MAJ_CAT takes up to a minute)…</div>
        ) : s.status === 'error' ? <div className="px-3 py-2 text-red-600">Not available: {s.error}</div>
          : full ? <StoreGridFull grids={grids} werks={werks} metaOf={metaOf} mc={mc} onClose={onClose} /> : (
            <table data-hn-skip="" className={HT.table}>
              <thead className="uppercase">
                <tr>
                  <th className={`${HT_TH} text-left`}>Grid</th><th className={`${HT_TH} text-left`}>Checked</th>
                  <th className={`${HT_TH} text-right`} title="Values of the grid the store is short in (need left > 0) / every value it has a plan row in">Values short / all</th><th className={`${HT_TH} text-right`}>Plan</th>
                  <th className={`${HT_TH} text-right`}>Stock</th><th className={`${HT_TH} text-right`}>Shipped</th>
                  <th className={`${HT_TH} text-right`}>Need left</th>
                  <th className={`${HT_TH} text-right`} title="MSA left of the options in the values the store is short in (of this grid)">MSA left</th>
                  {hasRem && <th className={`${HT_TH} text-right`} title="In the values the store is short in: options with MSA left that pass the run's TBL size check / all with MSA left">MSA rem opts</th>}
                  <th className={`${HT_TH} text-right`} title="Σ CEIL(need left ÷ the store's option MBQ) over the short values">Options</th>
                  <th className={HT_TH}></th>
                </tr>
              </thead>
              <tbody>
                {grids.map(g => {
                  const label = gridCheckLabel(metaOf(g), g.GRID, g.APPLIES)
                  const on = label.startsWith('Checked')
                  return (
                    <tr key={g.GRID} onMouseEnter={(e) => hoverRow(g, e)}
                        className={`border-t border-gray-100 ${pick?.grid === g.GRID ? 'bg-violet-50' : 'hover:bg-gray-50'} ${g.REQ_REM > 0 ? 'text-gray-800' : 'text-gray-400'}`}>
                      <td className={`${HT_TD} font-medium`}>{g.GRID}</td>
                      <td className={`${HT_TD} ${on ? 'text-indigo-700' : 'text-gray-400'}`}>{label}</td>
                      <td className={HT_NUM}>{g.SHORT}/{g.VALUES}</td>
                      <td className={HT_NUM}>{kfmt(g.MBQ)}</td><td className={HT_NUM}>{kfmt(g.STK)}</td>
                      <td className={HT_NUM}>{kfmt(g.SHIP_QTY)}</td>
                      <td className={`${HT_NUM} font-semibold`}>{kfmt(g.REQ_REM)}</td>
                      <td className={`${HT_NUM} text-emerald-700`}>{g.MSA_LEFT == null || !(g.REQ_REM > 0) ? '—' : kfmt(Math.max(g.MSA_LEFT, 0))}</td>
                      {hasRem && <td className={HT_NUM}>{g.REQ_REM > 0 ? <RemOptsCell o={g} mc={mc} keys={g.REM_KEYS} label={`${g.GRID} · values short`} /> : '—'}</td>}
                      <td className={`${HT_NUM} font-semibold text-violet-700`}>{g.REQ_REM > 0 ? fmt(g.OPTS) : '—'}{g.NO_ACS > 0 && <span className="text-amber-600" title="values without an option MBQ or ACS_D">*</span>}</td>
                      <td className={`${HT_TD} text-gray-300`}>{g.GRID !== 'MJ' && g.ROWS?.length ? <ChevronRight className="w-3 h-3" /> : null}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
        )}
      </div>
      <div className="pt-1 text-[10px] text-gray-400 shrink-0">
        Need left = plan − stock − shipped in the grid value. Options = CEIL(need left ÷ the store&apos;s option MBQ) per value — the average OPT_MBQ of its options in the value (else of all its options; ACS_D only where it has none). MSA = the value&apos;s options at the run and left after it{s?.data?.pooled === false && s?.data?.rdc ? `, at the store's RDC ${s.data.rdc}` : ', every RDC'}; MSA rem opts = those left (≥ 1) that pass the run&apos;s TBL size check / all left. A grid&apos;s MSA left and rem opts count only the values the store is short in. A grid stops dispatch only when it is checked.
      </div>
      {!full && picked && <GridValuesCard g={picked} werks={werks} mc={mc} at={pick.at} label={gridCheckLabel(metaOf(picked), picked.GRID, picked.APPLIES)} />}
    </div>
  )
}

function MjRemCell({ r, mc }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  if (!ctx || !mc || !r.WERKS) return kfmt(r.MJ_REQ_REM)          // the TOTAL row: a plain sum
  const keep = () => clearTimeout(closeT.current)
  const closeSoon = () => {                     // time to move the pointer onto the card
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => { ctx.ensureStoreGrids(mc, r.WERKS); setRect(el.getBoundingClientRect()) }, 250)
  }
  return (
    <span onMouseEnter={enter} onMouseLeave={closeSoon}
          className="cursor-help underline decoration-dotted decoration-violet-500 underline-offset-2">
      {kfmt(r.MJ_REQ_REM)}
      {rect && createPortal(<StoreGridCard werks={r.WERKS} mc={mc} rem={r.MJ_REQ_REM} rect={rect} onEnter={keep} onLeave={closeSoon} />, document.body)}
    </span>
  )
}

/* PLAN STORES / STORES SHORT of the MAJ_CAT table: hover → the stores by plan
   (DISP_Q > 0 = the MAJ_CAT is planned at the store) and where they stand after
   the run (GET /plan-stores), as a table; a group / total row adds up its
   MAJ_CATs (store × MAJ_CAT pairs). A store count > 0 opens the MAJ_CAT with
   only those stores (Table Standard 7.7); a drill-through group row skips to
   its MAJ_CATs; a 0 is plain. */
const PLAN_STATUS_ORDER = ['SHORT', 'NOTHING SHIPPED', 'MET', 'NO NEED']
const SHORT_STATUS = ['SHORT', 'NOTHING SHIPPED']
const PLAN_SUMS = ['STORES', 'SHIP_STORES', 'DISP_Q', 'MBQ', 'OP_STK', 'REQ_OP', 'SHIP_QTY', 'REQ_REM']
const leafMcs = (r) => (r._group ? (r._rows || []).flatMap(leafMcs) : [r.MAJ_CAT])
function planRowsOf(byMc, mcs) {
  const by = new Map()
  for (const mc of mcs) for (const p of byMc[mc] || []) {
    const k = `${p.PLANNED ? 1 : 0}|${p.STORE_STATUS}`
    if (!by.has(k)) by.set(k, { PLANNED: !!p.PLANNED, STORE_STATUS: p.STORE_STATUS, ...Object.fromEntries(PLAN_SUMS.map(x => [x, 0])) })
    const t = by.get(k)
    PLAN_SUMS.forEach(x => { t[x] += Number(p[x] || 0) })
  }
  return [...by.values()].sort((a, b) => (b.PLANNED - a.PLANNED)
    || PLAN_STATUS_ORDER.indexOf(a.STORE_STATUS) - PLAN_STATUS_ORDER.indexOf(b.STORE_STATUS))
}
const sumPlan = (rows) => Object.fromEntries(PLAN_SUMS.map(x => [x, rows.reduce((s, p) => s + p[x], 0)]))

function StoreCountCard({ r, k, rect, onEnter, onLeave }) {
  const ctx = useContext(WhyCtx)
  const s = ctx.planSplit
  const mcs = leafMcs(r)
  const one = !r._group
  const rows = s.status === 'ready' ? planRowsOf(s.byMc, mcs) : []
  const w = Math.min(720, window.innerWidth - 16)
  const left = Math.max(8, Math.min(rect.left - 360, window.innerWidth - w - 8))
  const pos = window.innerHeight - rect.bottom < 320 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }
  // a store count: a link that opens just those stores (one MAJ_CAT only)
  const open = (n, sf) => (one && n > 0
    ? <button onClick={(e) => { e.stopPropagation(); onLeave(true); ctx.openCount(r, sf) }}
              className="font-semibold text-indigo-700 underline decoration-dotted underline-offset-2 hover:decoration-solid">{kfmt(n)}</button>
    : kfmt(n))
  const mine = (p) => (k === 'PLAN_STORES' ? p.PLANNED : SHORT_STATUS.includes(p.STORE_STATUS))
  const figs = (t) => [kfmt(t.SHIP_STORES), kfmt(t.DISP_Q), kfmt(t.MBQ), kfmt(t.OP_STK), kfmt(t.REQ_OP), kfmt(t.SHIP_QTY), kfmt(t.REQ_REM)]
  const planned = sumPlan(rows.filter(p => p.PLANNED))
  const short = sumPlan(rows.filter(p => SHORT_STATUS.includes(p.STORE_STATUS)))
  const all = sumPlan(rows)
  const foot = [
    ['Planned', 'all', open(planned.STORES, 'plan'), ...figs(planned)],
    ['Short', 'SHORT + NOTHING SHIPPED', open(short.STORES, 'short'), ...figs(short)],
    ['All stores', '', open(all.STORES, ''), ...figs(all)],
  ]
  return (
    <div onMouseEnter={onEnter} onMouseLeave={() => onLeave()} onClick={(e) => e.stopPropagation()}
         className="fixed z-[80] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug cursor-default"
         style={{ left, width: w, ...pos }}>
      {s.status !== 'ready' ? (
        s.status === 'error'
          ? <div className="text-red-600">Not available: {s.error}</div>
          : <div className="flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the stores of the batch…</div>
      ) : (
        <HoverTable
          title={one ? `${r.MAJ_CAT} · its ${kfmt(all.STORES)} stores by plan and result`
            : `${r.MAJ_CAT || 'All'} · ${fmt(mcs.length)} MAJ_CATs · store × MAJ_CAT pairs by plan and result`}
          head={['PLAN', 'STATUS AFTER RUN', 'STORES', 'GOT STOCK', 'DISP_Q', 'MBQ', 'OP_STK', 'REQ_OP', 'SHIP', 'MJ_REQ_REM']}
          align={['left', 'left', 'right', 'right', 'right', 'right', 'right', 'right', 'right', 'right']}
          rows={rows.map(p => [
            <span className={mine(p) ? 'font-semibold text-gray-900' : 'text-gray-500'}>{p.PLANNED ? 'Planned' : 'Not planned'}</span>,
            <Chip text={p.STORE_STATUS} map={STATUS_STYLE} />,
            open(p.STORES, `${p.PLANNED ? 'plan' : 'noplan'}.${p.STORE_STATUS}`), ...figs(p)])}
          foot={foot}
          note={`Planned = DISP_Q > 0 (a display plan for the MAJ_CAT at the store). GOT STOCK = stores shipped in this run. MBQ = after the run's growth (REQ_OP = MBQ − stock). NO NEED = stock already at MBQ (REQ_OP 0) · MET = need filled.${one ? ' Click a store count for just those stores.' : r._skip ? ' Click the figure for this group\'s MAJ_CATs.' : ' Open a MAJ_CAT for its stores.'}`} />
      )}
    </div>
  )
}

function StoreCountCell({ r, k }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  const v = Number(r[k] || 0)
  if (!ctx || !(v > 0)) return kfmt(r[k])                    // a 0 has no hover and no link
  const keep = () => clearTimeout(closeT.current)
  const closeSoon = (now) => {                               // time to move the pointer onto the card
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    if (now) setRect(null)
    else closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => { ctx.ensurePlanSplit(); setRect(el.getBoundingClientRect()) }, 250)
  }
  const can = !r._group || r._skip                           // one MAJ_CAT, or a drill-through group row
  return (
    <span onMouseEnter={enter} onMouseLeave={() => closeSoon()}
          onClick={can ? (e) => { e.stopPropagation(); closeSoon(true); ctx.openCount(r, k === 'PLAN_STORES' ? 'plan' : 'short') } : undefined}
          className={`underline decoration-dotted underline-offset-2 ${can ? 'cursor-pointer text-indigo-700 decoration-indigo-400 hover:decoration-solid' : 'cursor-help decoration-gray-400'}`}>
      {kfmt(v)}
      {rect && createPortal(<StoreCountCard r={r} k={k} rect={rect} onEnter={keep} onLeave={closeSoon} />, document.body)}
    </span>
  )
}

// Stores tab narrowed by a store count clicked in the MAJ_CAT table (?sf=):
// 'plan' | 'noplan' | 'short' | 'over' | '' (all), optionally '.<STORE_STATUS>'
function storeSetOf(sf) {
  if (!sf) return null
  const [p, status] = sf.split('.')
  if (p === 'fill') {                                          // stores below FILL_MIN, or one fill band
    return status
      ? { label: `stores filled ${String(FILL_BAND_LABEL[status] || status).toLowerCase()} after the run`, test: s => s.FILL_BAND === status }
      : { label: `stores filled below ${FILL_MIN}% after the run`, test: s => Number(s.FILL_LOW) > 0 }
  }
  const base = p === 'plan' ? (s => Number(s.DISP_Q) > 0)
    : p === 'noplan' ? (s => !(Number(s.DISP_Q) > 0))
    : p === 'short' ? (s => SHORT_STATUS.includes(s.STORE_STATUS))
    : p === 'over' ? (s => Number(s.OVER_100) > 0) : null
  if (!base) return null
  const label = { plan: 'planned stores (DISP_Q > 0)', noplan: 'stores not planned (DISP_Q = 0)', short: 'short stores',
                  over: 'stores shipped over 100% of plan' }[p]
  return { label: status ? `${label} · ${status}` : label, test: status ? (s => base(s) && s.STORE_STATUS === status) : base }
}

/* OVER 100% — shipped above 100 % of plan, bottom-up (user 2026-11-25: "over
   100% should be bottom up"): measured on every shipped size (store × variant,
   the grain the allocator ships) — room = MAX(SZ_MBQ − SZ_STK, 0), over =
   MAX(SHIP − room, 0) — and added up to the option, grid value, store and
   MAJ_CAT, so every grid adds up to the MAJ_CAT. Why: PACK (within one pack
   above the room), ROUNDS (a 2nd+ round), OTHER. The MAJ_CAT figure is read for
   the whole batch on its own (GET /over-sizes); hovering it shows every grid
   (GET /size-fit/over-plan) and a grid row opens its values beside it. A
   store's figure (Stores tab) shows that store's grids; a group / total row
   lists its MAJ_CATs. */
const leafRows = (r) => (r._group ? (r._rows || []).flatMap(leafRows) : [r])
const OVER_WHY = [['OVER_ROUNDS', 'Extra rounds'], ['OVER_PACK', 'Pack size'], ['OVER_OTHER', 'Other']]
const pctOf = (a, b) => (b > 0 ? pct(a / b * 100) : '—')

/* FILL % and STORES FILL <80% — fill after the run, bottom-up (user 2026-11-26):
   per store MIN(MAX(stock + shipped, 0), MBQ) ÷ MBQ (stock above the MBQ is not
   counted), a MAJ_CAT / group / total = Σ ÷ Σ MBQ over its stores (backend
   mar.store_fill / fill_by_majcat). MAJ_CAT table: the count = its stores below
   FILL_MIN; hover = its stores by fill band, a band's count opens those stores;
   a group row sums them (store × MAJ_CAT) and a drill row opens its MAJ_CATs.
   Store rows (Stores tab, store view): FILL % of the row and LOW below FILL_MIN;
   their total counts the rows below it. */
const FILL_BAND_ROWS = [['FILL_LT50', 'LT50', 'Below 50%'], ['FILL_LT80', 'LT80', `50% – ${FILL_MIN}%`],
                        ['FILL_LT100', 'LT100', `${FILL_MIN}% – 100%`], ['FILL_FULL', 'FULL', 'Full (100%)']]
const FILL_BAND_LABEL = Object.fromEntries(FILL_BAND_ROWS.map(([, b, l]) => [b, l]))

function FillPctCell({ r }) {
  const v = r.FILL_PCT
  if (v == null) return <span className="text-gray-300">—</span>
  return <span className={v < FILL_MIN ? 'text-red-600 font-semibold' : ''}>{pct(v)}</span>
}

function FillBandsCard({ r, rect, onEnter, onLeave }) {
  const ctx = useContext(WhyCtx)
  const one = !r._group
  const planned = FILL_BAND_ROWS.reduce((s, [k]) => s + Number(r[k] || 0), 0)
  const w = Math.min(460, window.innerWidth - 16)
  const left = Math.max(8, Math.min(rect.left - 200, window.innerWidth - w - 8))
  const pos = window.innerHeight - rect.bottom < 240 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }
  const open = (n, sf) => (one && n > 0
    ? <button onClick={(e) => { e.stopPropagation(); onLeave(true); ctx.openCount(r, sf) }}
              className="font-semibold text-indigo-700 underline decoration-dotted underline-offset-2 hover:decoration-solid">{kfmt(n)}</button>
    : kfmt(n))
  return (
    <div onMouseEnter={onEnter} onMouseLeave={() => onLeave()} onClick={(e) => e.stopPropagation()}
         className="fixed z-[80] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug cursor-default"
         style={{ left, width: w, ...pos }}>
      <HoverTable
        title={one ? `${r.MAJ_CAT} · its ${kfmt(planned)} planned stores by fill after the run`
          : `${r.MAJ_CAT || 'All'} · ${fmt(leafRows(r).length)} MAJ_CATs · store × MAJ_CAT pairs by fill after the run`}
        head={['FILL AFTER RUN', one ? 'STORES' : 'STORE × MAJ_CAT', '% OF PLANNED']}
        align={['left', 'right', 'right']}
        rows={FILL_BAND_ROWS.map(([k, b, l]) => [
          <span className={b === 'LT50' || b === 'LT80' ? 'font-semibold text-red-700' : 'text-gray-600'}>{l}</span>,
          open(Number(r[k] || 0), `fill.${b}`), pctOf(Number(r[k] || 0), planned)])}
        foot={[[`Below ${FILL_MIN}%`, open(Number(r.FILL_LOW || 0), 'fill'), pctOf(Number(r.FILL_LOW || 0), planned)],
               ['Planned (MBQ > 0)', kfmt(planned), planned ? '100.0%' : '—']]}
        note={`Per store: MIN(stock + shipped, MBQ) ÷ MBQ — stock above the MBQ is not counted (MBQ 100, stock 150 → 100). FILL % = Σ ÷ Σ MBQ.${one ? ' Click a count for just those stores.' : r._skip ? ' Click the figure for this group\'s MAJ_CATs.' : ' Open a MAJ_CAT for its stores.'}`} />
    </div>
  )
}

function FillLowCell({ r, store }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  const v = Number(r.FILL_LOW || 0)
  if (store) {                                                 // a store row: LOW; the total row: the rows below FILL_MIN
    if (!r._group) return v > 0 ? <span className="px-1 py-0.5 rounded bg-red-50 text-red-700 text-[10px] font-semibold">LOW</span> : ''
    return v > 0 ? <span className="text-red-700 font-semibold">{kfmt(v)}</span> : kfmt(v)
  }
  if (!ctx || !(v > 0)) return kfmt(v)                         // a 0 has no hover and no link
  const keep = () => clearTimeout(closeT.current)
  const closeSoon = (now) => {
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    if (now) setRect(null)
    else closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => setRect(el.getBoundingClientRect()), 250)
  }
  const can = !r._group || r._skip                             // one MAJ_CAT, or a drill-through group row
  return (
    <span onMouseEnter={enter} onMouseLeave={() => closeSoon()}
          onClick={can ? (e) => { e.stopPropagation(); closeSoon(true); ctx.openCount(r, 'fill') } : undefined}
          className={`underline decoration-dotted underline-offset-2 text-red-700 ${can ? 'cursor-pointer decoration-red-400 hover:decoration-solid' : 'cursor-help decoration-gray-400'}`}>
      {kfmt(v)}
      {rect && createPortal(<FillBandsCard r={r} rect={rect} onEnter={keep} onLeave={closeSoon} />, document.body)}
    </span>
  )
}

function OverValuesCard({ g, werks, label, at }) {
  const w = Math.min(640, window.innerWidth - 16)
  const left = at.left - w - 8 >= 8 ? at.left - w - 8 : Math.min(at.right + 8, window.innerWidth - w - 8)
  const maxH = Math.round(window.innerHeight * 0.7)
  const top = Math.max(8, Math.min(at.top, window.innerHeight - Math.min(maxH, 110 + 20 * g.ROWS.length) - 8))
  return (
    <div className="fixed z-[81] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug flex flex-col"
         style={{ left, top, width: w, maxHeight: maxH }}>
      <div className="pb-1 shrink-0">
        <div className="font-semibold text-gray-800">{g.GRID} {werks ? `at ${werks}` : '· all stores'}</div>
        <div className="mt-0.5">{g.VALUES_OVER} of {g.VALUES} values have sizes shipped over 100% of their plan · <span className={label.startsWith('Checked') ? 'text-indigo-700' : 'text-gray-500'}>{label}</span></div>
      </div>
      <div className="overflow-auto">
        <table data-hn-skip="" className={HT.table}>
          <thead className="sticky top-0 uppercase">
            <tr>
              <th className={`${HT_TH} text-left`}>{g.GRID}</th><th className={`${HT_TH} text-right`}>Ship</th>
              <th className={`${HT_TH} text-right`}>Over 100%</th><th className={`${HT_TH} text-right`}>% of ship</th>
              {OVER_WHY.map(([k, l]) => <th key={k} className={`${HT_TH} text-right`}>{l}</th>)}
              <th className={`${HT_TH} text-right`}>Sizes over</th>
              {!werks && <th className={`${HT_TH} text-right`}>Stores over</th>}
            </tr>
          </thead>
          <tbody>
            {g.ROWS.map(v => (
              <tr key={v.VAL} className={`border-t border-gray-100 ${v.OVER > 0 ? 'text-gray-800' : 'text-gray-400'}`}>
                <td className={`${HT_TD} font-medium`}>{v.VAL || '—'}</td>
                <td className={HT_NUM}>{kfmt(v.SHIP_QTY)}</td>
                <td className={`${HT_NUM} font-semibold text-violet-700`}>{v.OVER > 0 ? kfmt(v.OVER) : '—'}</td>
                <td className={HT_NUM}>{v.OVER > 0 ? pctOf(v.OVER, v.SHIP_QTY) : '—'}</td>
                {OVER_WHY.map(([k]) => <td key={k} className={HT_NUM}>{v[k] > 0 ? kfmt(v[k]) : '—'}</td>)}
                <td className={HT_NUM}>{v.SIZES_OVER > 0 ? fmt(v.SIZES_OVER) : '—'}</td>
                {!werks && <td className={HT_NUM}>{v.STORES_OVER > 0 ? fmt(v.STORES_OVER) : '—'}</td>}
              </tr>
            ))}
            <tr className="bg-gray-50 font-semibold text-gray-800">
              <td className={HT_TD}>Total · {g.VALUES} values</td>
              <td className={HT_NUM}>{kfmt(g.SHIP_QTY)}</td><td className={`${HT_NUM} text-violet-700`}>{kfmt(g.OVER)}</td>
              <td className={HT_NUM}>{pctOf(g.OVER, g.SHIP_QTY)}</td>
              {OVER_WHY.map(([k]) => <td key={k} className={HT_NUM}>{kfmt(g[k])}</td>)}
              <td className={HT_NUM}>{fmt(g.SIZES_OVER)}</td>
              {!werks && <td className={HT_NUM}>{fmt(g.STORES_OVER)}</td>}
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  )
}

function OverPlanCard({ mc, werks, rect, onEnter, onLeave }) {
  const ctx = useContext(WhyCtx)
  const [pick, setPick] = useState(null)          // { grid, at: the card's left / right and the row's top }
  const cardRef = useRef(null)
  const s = ctx.overPlan[`${mc}|${werks || ''}`]
  const w = Math.min(760, window.innerWidth - 16)
  const left = Math.max(8, Math.min(rect.left - 320, window.innerWidth - w - 8))
  const pos = window.innerHeight - rect.bottom < 360 ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }
  const metaOf = (g) => ({ group: g.GROUP, sec_cap: g.SEC_CAP, sec_cap_pct: g.CAP_PCT })
  const grids = s?.status === 'ready' ? s.data.grids : []
  const mj = grids.find(g => g.GRID === 'MJ')
  const picked = pick && grids.find(g => g.GRID === pick.grid)
  const hoverRow = (g, e) => {
    if (!g.ROWS?.length) { setPick(null); return }
    const c = cardRef.current?.getBoundingClientRect()
    setPick({ grid: g.GRID, at: { left: c?.left ?? left, right: c?.right ?? left + w, top: e.currentTarget.getBoundingClientRect().top } })
  }
  return (
    <div ref={cardRef} onMouseEnter={onEnter} onMouseLeave={() => { setPick(null); onLeave() }} onClick={(e) => e.stopPropagation()}
         className="fixed z-[80] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug cursor-default"
         style={{ left, width: w, ...pos }}>
      <div className="pb-1">
        <div className="font-semibold text-gray-800 truncate">{werks ? `${werks}${ctx.storeNames?.[werks] ? ` ${ctx.storeNames[werks]}` : ''} · ` : ''}{mc} · shipped over 100% of plan, bottom-up from the sizes</div>
        {mj && <div className="mt-0.5">Shipped <span className="font-mono font-semibold text-gray-900">{kfmt(mj.SHIP_QTY)}</span> · over 100% <span className="font-mono font-semibold text-violet-700">{kfmt(mj.OVER)}</span> ({pctOf(mj.OVER, mj.SHIP_QTY)}) in {fmt(mj.SIZES_OVER)} sizes{!werks ? ` at ${fmt(mj.STORES_OVER)} stores` : ''} · each grid splits the same {kfmt(mj.OVER)} by its values · hover a grid for them</div>}
      </div>
      {!s || s.status === 'loading' ? (
        <div className="px-3 py-2 flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the MAJ_CAT&apos;s shipped sizes…</div>
      ) : s.status === 'error' ? <div className="px-3 py-2 text-red-600">Not available: {s.error}</div> : (
        <table data-hn-skip="" className={HT.table}>
          <thead className="uppercase">
            <tr>
              <th className={`${HT_TH} text-left`}>Grid</th><th className={`${HT_TH} text-left`}>Checked</th>
              <th className={`${HT_TH} text-right`}>Ship</th><th className={`${HT_TH} text-right`}>Over 100%</th>
              {OVER_WHY.map(([k, l]) => <th key={k} className={`${HT_TH} text-right`}>{l}</th>)}
              <th className={`${HT_TH} text-right`}>Values over</th><th className={HT_TH}></th>
            </tr>
          </thead>
          <tbody>
            {grids.map(g => {
              const label = gridCheckLabel(metaOf(g), g.GRID, g.APPLIES)
              const on = label.startsWith('Checked')
              return (
                <tr key={g.GRID} onMouseEnter={(e) => hoverRow(g, e)}
                    className={`border-t border-gray-100 ${pick?.grid === g.GRID ? 'bg-violet-50' : 'hover:bg-gray-50'} ${on ? 'text-gray-800' : 'text-gray-400'}`}>
                  <td className={`${HT_TD} font-medium`}>{g.GRID}</td>
                  <td className={`${HT_TD} ${on ? 'text-indigo-700' : 'text-gray-400'}`}>{label}</td>
                  <td className={HT_NUM}>{kfmt(g.SHIP_QTY)}</td>
                  <td className={`${HT_NUM} font-semibold ${on ? 'text-violet-700' : ''}`}>{g.OVER > 0 ? kfmt(g.OVER) : '—'}</td>
                  {OVER_WHY.map(([k]) => <td key={k} className={HT_NUM}>{g[k] > 0 ? kfmt(g[k]) : '—'}</td>)}
                  <td className={HT_NUM}>{g.VALUES_OVER}/{g.VALUES}</td>
                  <td className={`${HT_TD} text-gray-300`}>{g.ROWS?.length ? <ChevronRight className="w-3 h-3" /> : null}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
      <div className="pt-1 text-[10px] text-gray-400">
        Bottom-up: every shipped size (store × size) — over 100% = shipped − room, room = size plan (SZ_MBQ) − size stock, not below 0 — added up to the option, the grid value, the store and the MAJ_CAT, so every grid adds up to the same total. Extra rounds = shipped in a 2nd or later round; Pack size = within one pack above the room.
      </div>
      {picked && <OverValuesCard g={picked} werks={werks} at={pick.at} label={gridCheckLabel(metaOf(picked), picked.GRID, picked.APPLIES)} />}
    </div>
  )
}

// a group / total row: its MAJ_CATs, most shipped over 100 % of plan first
function OverGroupTable({ r }) {
  const all = leafRows(r)
  const leaves = all.filter(x => Number(x.OVER_100) > 0).sort((a, b) => b.OVER_100 - a.OVER_100)
  const top = leaves.slice(0, 15)
  const sum = (k) => all.reduce((s, x) => s + Number(x[k] || 0), 0)
  const ship = sum('SHIP_QTY')
  return (
    <HoverTable
      title={`${r.MAJ_CAT || 'All'} · ${fmt(leaves.length)} MAJ_CATs with sizes shipped over 100% of plan`}
      head={['MAJ_CAT', 'SHIP', 'OVER 100%', '% OF SHIP', 'EXTRA ROUNDS', 'PACK SIZE', 'STORES OVER']}
      align={['left', 'right', 'right', 'right', 'right', 'right', 'right']}
      rows={top.map(x => [x.MAJ_CAT, kfmt(x.SHIP_QTY), kfmt(x.OVER_100), pctOf(x.OVER_100, x.SHIP_QTY),
                          kfmt(x.OVER_ROUNDS), kfmt(x.OVER_PACK), fmt(x.OVER_STORES)])}
      foot={['Total', kfmt(ship), kfmt(sum('OVER_100')), pctOf(sum('OVER_100'), ship), kfmt(sum('OVER_ROUNDS')),
             kfmt(sum('OVER_PACK')), fmt(sum('OVER_STORES'))]}
      note={`${leaves.length > top.length ? `Top ${top.length} of ${leaves.length}. ` : ''}Bottom-up from the shipped sizes. Stores over: store × MAJ_CAT. Hover a MAJ_CAT's figure for its grids.${r._skip ? ' Click the figure for this group\'s MAJ_CATs.' : ''}`} />
  )
}

function OverCell({ r }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  if (ctx && ctx.overMc.status !== 'ready')                  // the batch's figures are still being read
    return ctx.overMc.status === 'error' ? <span className="text-gray-300" title={`Not available: ${ctx.overMc.error}`}>—</span>
      : <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" />
  const v = Number(r.OVER_100 || 0)
  if (!ctx || !(v > 0)) return kfmt(r.OVER_100)               // a 0 has no hover and no link
  const one = !r._group
  const keep = () => clearTimeout(closeT.current)
  const closeSoon = (now) => {
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    if (now) setRect(null)
    else closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => { if (one) ctx.ensureOverPlan(r.MAJ_CAT); setRect(el.getBoundingClientRect()) }, 250)
  }
  const can = one || r._skip
  return (
    <span onMouseEnter={enter} onMouseLeave={() => closeSoon()}
          onClick={can ? (e) => { e.stopPropagation(); closeSoon(true); ctx.openCount(r, 'over') } : undefined}
          className={`underline decoration-dotted underline-offset-2 ${can ? 'cursor-pointer text-violet-700 decoration-violet-400 hover:decoration-solid' : 'cursor-help decoration-gray-400'}`}>
      {kfmt(v)}
      {rect && createPortal(one
        ? <OverPlanCard mc={r.MAJ_CAT} rect={rect} onEnter={keep} onLeave={closeSoon} />
        : <FloatCard at={{ x: rect.left, y: rect.bottom, top: rect.top }} width={460} className="p-2"><OverGroupTable r={r} /></FloatCard>,
      document.body)}
    </span>
  )
}

// Stores tab: one store's OVER 100% (MAJ_CAT); hover = that store's grids
function StoreOverCell({ r, mc }) {
  const ctx = useContext(WhyCtx)
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  const v = Number(r.OVER_100 || 0)
  if (!ctx || !mc || !r.WERKS || !(v > 0)) return kfmt(r.OVER_100)   // the TOTAL row, a 0
  const keep = () => clearTimeout(closeT.current)
  const closeSoon = () => {
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => { ctx.ensureOverPlan(mc, r.WERKS); setRect(el.getBoundingClientRect()) }, 250)
  }
  return (
    <span onMouseEnter={enter} onMouseLeave={closeSoon}
          className="cursor-help text-violet-700 underline decoration-dotted decoration-violet-400 underline-offset-2">
      {kfmt(v)}
      {rect && createPortal(<OverPlanCard mc={mc} werks={r.WERKS} rect={rect} onEnter={keep} onLeave={closeSoon} />, document.body)}
    </span>
  )
}

function StockModal({ scope, onClose, batchId }) {
  const ctx = useContext(WhyCtx)
  const single = scope.leaves.length === 1
  const leaf = scope.leaves[0]
  // A MAJ_CAT (or a grid value) alone: also split by store.
  const byStore = single && (scope.kind === 'nat' || scope.kind === 'val')
  useEffect(() => { if (byStore) ctx.ensureSloc(scope.grid, { mc: leaf.MAJ_CAT }) }, [scope.key]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const s = stockStats(scope, ctx)
  const storeE = byStore ? ctx.sloc.scoped[`${scope.grid}|mc:${leaf.MAJ_CAT}`] : null
  const pivot = useMemo(() => {
    if (byStore) {
      if (!storeE || storeE.status !== 'ready') return null
      const rows = storeE.rows.filter(x => scope.kind === 'nat' || x.GRID_VAL === leaf.GRID_VAL)
      const m = {}
      rows.forEach(x => {
        const e = m[x.WERKS] || (m[x.WERKS] = { NAME: x.WERKS, ST_NAME: ctx.storeNames[x.WERKS] || '', TOTAL: 0 })
        e[`S_${x.SLOC}`] = (e[`S_${x.SLOC}`] || 0) + Number(x.QTY || 0)
        e.TOTAL += Number(x.QTY || 0)
      })
      return Object.values(m)
    }
    if (single) return null
    return s.perLeaf.map(({ leaf: l, slocs }) => {
      const e = { NAME: scope.kind === 'val' ? l.GRID_VAL : scope.kind === 'store' ? l.WERKS : l.MAJ_CAT,
                  ST_NAME: scope.kind === 'store' ? (l.ST_NAME || ctx.storeNames[l.WERKS] || '') : '', OP_STK: l.OP_STK, TOTAL: 0 }
      Object.entries(slocs).forEach(([k, q]) => { e[`S_${k}`] = q; e.TOTAL += q })
      return e
    })
  }, [byStore, storeE, single, s.perLeaf, scope, leaf, ctx.storeNames])
  const pivotCols = useMemo(() => {
    const first = byStore || scope.kind === 'store' ? 'STORE' : scope.kind === 'val' ? scope.grid : 'MAJ_CAT'
    return [
      { k: 'NAME', l: first, cls: 'font-medium' },
      ...(first === 'STORE' ? [{ k: 'ST_NAME', l: 'STORE NAME' }] : []),
      ...(!byStore ? [{ k: 'OP_STK', l: 'OP_STK', num: true }] : []),
      { k: 'TOTAL', l: 'Σ SLOCS', num: true, cls: 'font-semibold' },
      ...s.slocs.map(x => ({ k: `S_${x.SLOC}`, l: x.SLOC, num: true, tip: `${x.SLOC} — ${x.GROUP}` })),
    ]
  }, [byStore, scope, s.slocs])

  return (
    <ModalFrame onClose={onClose} head={<>
      <Warehouse className="w-4 h-4 text-sky-600" />
      <div className="min-w-0">
        <div className="text-sm font-semibold text-gray-900 truncate">Opening store stock by SLOC · {scope.title}</div>
        <div className="text-[11px] text-gray-500">OP_STK at run start = Σ the store SLOC columns counted as stock (store SLOC settings: STK, Active), from the run's listing</div>
      </div>
    </>}>
      <div className="flex-1 overflow-auto p-3 space-y-3">
        {s.pending ? <Loading text="Reading the run's stock by SLOC (first time takes up to ~20 s)…" /> : s.error ? (
          <div className="text-red-600 py-4">Not available: {s.error}</div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <span>OP_STK <span className="font-mono font-semibold text-gray-900">{kfmt(s.total)}</span></span>
              {s.groups.map(x => (
                <span key={x.g} className="inline-flex items-center gap-1"><span className="w-2.5 h-2.5 rounded-sm" style={{ background: x.c }} />{x.g} <span className="font-mono text-gray-900">{kfmt(x.QTY)}</span> <span className="text-gray-400">{pct(s.total ? x.QTY / s.total * 100 : null)}</span></span>
              ))}
              {Math.abs(s.rest) >= 1 && <span className="text-gray-400">Not in a SLOC column {kfmt(s.rest)}</span>}
            </div>
            <GroupBar groups={s.groups} total={s.total} />
            <table className="w-full max-w-3xl">
              <thead className="bg-gray-50 text-[10px] uppercase tracking-wider text-gray-500">
                <tr><th className="px-2 py-1.5 text-left">SLOC</th><th className="px-2 py-1.5 text-left">Kind</th>
                  <th className="px-2 py-1.5 text-right">Stock</th><th className="px-2 py-1.5 text-right">Share</th><th className="px-2 py-1.5 w-[35%]" /></tr>
              </thead>
              <tbody>
                {s.slocs.map(x => (
                  <tr key={x.SLOC} className="border-t border-gray-100">
                    <td className="px-2 py-1 font-medium">{x.SLOC}</td>
                    <td className="px-2 py-1 text-gray-500"><span className="inline-block w-2 h-2 rounded-sm mr-1" style={{ background: groupColor(x.GROUP) }} />{x.GROUP}</td>
                    <td className="px-2 py-1 text-right font-mono" title={fmt(x.QTY)}>{kfmt(x.QTY)}</td>
                    <td className="px-2 py-1 text-right font-mono">{pct(x.SHARE)}</td>
                    <td className="px-2 py-1"><div className="h-1.5 rounded bg-gray-100"><div className="h-1.5 rounded" style={{ width: `${Math.max(1, x.SHARE || 0)}%`, background: groupColor(x.GROUP) }} /></div></td>
                  </tr>
                ))}
              </tbody>
            </table>
            {(byStore || !single) && (
              <div className="space-y-1">
                <div className="text-[11px] text-gray-600 font-semibold">{byStore ? 'By store' : `By ${scope.kind === 'store' ? 'store' : scope.kind === 'val' ? 'value' : 'MAJ_CAT'}`}</div>
                {!pivot ? <Loading text="Reading the stores' stock by SLOC (first time takes up to ~20 s)…" /> : (
                  <ReviewTable key={`sloc-pivot|${scope.key}`} tableId={`sloc-${byStore ? 'store' : scope.kind}`} rows={pivot} columns={pivotCols}
                               rowKey={r => r.NAME} unit="rows" totals={n => `Total · ${n}`}
                               defaultSort={{ k: 'TOTAL', dir: 'desc' }} csvName={`opening_stock_by_sloc_${batchId}`} maxHeight="48vh" />
                )}
              </div>
            )}
          </>
        )}
      </div>
    </ModalFrame>
  )
}

/* KPI cards: each one filters the tree to the MAJ_CATs it counts and sorts by it. */
const FOCUS = [
  { id: 'req',    label: 'Opening req',         k: 'REQ_OP',   test: r => r.REQ_OP > 0,   what: 'with requirement' },
  { id: 'stk',    label: 'Opening store stock', k: 'OP_STK',   test: r => r.OP_STK > 0,   what: 'with store stock' },
  { id: 'msa',    label: 'MSA at run time',     k: 'MSA_QTY',  test: r => r.MSA_QTY > 0,  what: 'with MSA' },
  { id: 'ship',   label: 'Shipped',             k: 'SHIP_QTY', test: r => r.SHIP_QTY > 0, what: 'that shipped' },
  { id: 'msarem', label: 'MSA left',            k: 'MSA_REM',  test: r => r.MSA_REM > 0,  what: 'with MSA left' },
  { id: 'reqrem', label: 'Req left',            k: 'REQ_REM',  test: r => r.REQ_REM > 0,  what: 'still short' },
  { id: 'short',  label: 'Stores short',        k: 'STORES_SHORT', count: true, test: r => r.STORES_SHORT > 0, what: 'with short stores' },
  { id: 'left',   label: 'Stock left + short',  k: 'STOCK_LEFT_SHORT', count: true, sortK: 'REQ_REM',
    test: r => !!r.STOCK_LEFT_SHORT, what: 'flagged ⚠' },
  { id: 'fill',   label: `Stores fill <${FILL_MIN}%`, k: 'FILL_LOW', count: true,
    test: r => Number(r.FILL_LOW) > 0, what: `with stores below ${FILL_MIN}% fill` },
]

function KpiCard({ def, value, sub, n, active, onClick, tip }) {
  return (
    <button onClick={onClick} title={[sub, `${kfmt(n)} MAJ_CATs ${def.what}`].filter(Boolean).join(' · ')}
            className={`flex-1 basis-0 min-w-[118px] text-left rounded-lg px-2.5 py-1.5 border transition-colors ${active ? 'border-indigo-500 ring-1 ring-indigo-500 bg-indigo-50' : 'border-gray-200 bg-white hover:border-indigo-300 hover:bg-indigo-50/30'}`}>
      <HoverTip label={def.label} tip={tip} className="block text-[10px] uppercase tracking-wider text-gray-500 truncate">{def.label}</HoverTip>
      <div className="text-base font-semibold text-gray-900 leading-tight">{value}</div>
      <div className="text-[10px] text-gray-500 truncate">{sub || ' '}</div>
      <div className={`text-[10px] truncate ${active ? 'text-indigo-700' : 'text-gray-400'}`}>{kfmt(n)} MAJ_CATs {def.what}</div>
    </button>
  )
}

// Module full screen, one window per drill (user 2026-11-27: "in case of full screen and click on maj_cat than open new
// model next one and when click on that than same open in new model"): a MAJ_CAT's drill, then a store's, each covers
// the screen above the one it came from; Back (or Esc) returns to it, Exit full screen leaves them all (the drills
// then show below the table as without full screen). Inside the module, so its tables' Full screen buttons are the module's.
function DrillWindow({ z, back, onBack, onExit, title, children, exitLabel }) {
  return (
    <div className="fixed inset-0 bg-white overflow-auto px-3 pb-3" style={{ zIndex: z, margin: 0 }} aria-label={title}>
      <div className="sticky top-0 z-20 -mx-3 mb-3 px-3 py-1.5 bg-indigo-600 text-white flex flex-wrap items-center gap-x-2 gap-y-1 text-xs shadow">
        <button onClick={onBack} title="Back to the window under this one (Esc)"
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
          <ArrowLeft className="w-3.5 h-3.5" /> {back}
        </button>
        <span className="font-semibold">{title}</span>
        <span className="text-indigo-100">full screen · Esc goes back one window</span>
        <button onClick={onExit} title={exitLabel ? 'Close this window and the one under it' : 'Leave full screen: the drills show below the table again'}
                className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
          {exitLabel ? <X className="w-3.5 h-3.5" /> : <Minimize2 className="w-3.5 h-3.5" />} {exitLabel || 'Exit full screen'}
        </button>
      </div>
      {children}
    </div>
  )
}

function Stat({ label, tip, value, sub }) {
  return (
    <div className="bg-gray-50 rounded-md px-2.5 py-1.5 min-w-0">
      <HoverTip label={label} tip={tip} className="block text-[10px] uppercase tracking-wider text-gray-500 truncate">{label}</HoverTip>
      <div className="text-sm font-semibold text-gray-900 leading-tight">{value}</div>
      {sub && <div className="text-[10px] text-gray-500 truncate">{sub}</div>}
    </div>
  )
}

function Loading({ text }) {
  return <div className="flex items-center gap-2 text-sm text-gray-500 py-6 justify-center"><Loader2 className="w-4 h-4 animate-spin" /> {text}</div>
}

const downloadBlob = (res, fallback) => {
  const cd = res.headers?.['content-disposition'] || ''
  const m = /filename=([^;]+)/.exec(cd)
  const name = m ? m[1].replace(/"/g, '') : fallback
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url; a.download = name; a.click()
  URL.revokeObjectURL(url)
}

const uniq = (rows, k) => [...new Set(rows.map(r => r[k]).filter(Boolean))].sort()

// The last session = an approved run (snapshot in HISTORY) whose review is built.
const isReadySession = b => b?.SNAPSHOT === 'HISTORY' && b?.BUILD_STATUS === 'DONE'

// a hover card's anchor: open after 250 ms on the cell, stay while the mouse is on the card
function useHoverRect(onOpen) {
  const [rect, setRect] = useState(null)
  const openT = useRef(null)
  const closeT = useRef(null)
  useEffect(() => () => { clearTimeout(openT.current); clearTimeout(closeT.current) }, [])
  const keep = () => clearTimeout(closeT.current)
  const close = (now) => {
    clearTimeout(openT.current)
    clearTimeout(closeT.current)
    if (now) setRect(null)
    else closeT.current = setTimeout(() => setRect(null), 250)
  }
  const enter = (e) => {
    keep()
    if (rect) return
    const el = e.currentTarget
    clearTimeout(openT.current)
    openT.current = setTimeout(() => { onOpen?.(); setRect(el.getBoundingClientRect()) }, 250)
  }
  return { rect, keep, close, enter }
}

// where a clickable card sits: under the cell, or above it when there is more room there
function cardBox(rect, w, need = 320) {
  const left = Math.max(8, Math.min(rect.left - Math.round(w / 3), window.innerWidth - w - 8))
  const below = window.innerHeight - rect.bottom
  const up = below < need && rect.top > below
  return { left, width: w, ...(up ? { bottom: window.innerHeight - rect.top + 6 } : { top: rect.bottom + 6 }),
           maxHeight: Math.max(180, (up ? rect.top : below) - 20) }
}

// how far over (msa_alloc_excess BAND_EXC / BAND_X)
const xsBands = (only, xd, grid) => (only === 'exc'
  ? [['P130', `100–130% of ${grid ? 'limit' : 'plan'}`], ['P150', '130–150%'], ['P200', '150–200%'], ['PMORE', 'over 200%'], ['NOPLAN', 'no plan at the store']]
  : [['X2', `${xd}–${2 * xd} days`], ['X4', `${2 * xd}–${4 * xd} days`], ['XMORE', `over ${4 * xd} days`],
     ['NOSALE', 'plan ≤ display (no sale/day)'], ['NOPLAN', 'no plan at the store']])
const xsBandLabel = (only, band, xd, grid) => (xsBands(only, xd, grid).find(([b]) => b === band) || [])[1] || band

// stores over 100% (over display + X days): how far over, band by band; a count opens those stores
function XsBandsCard({ r, only, xd, grid, rect, onEnter, onLeave, onOpen }) {
  const pre = only === 'exc' ? 'EB' : 'XB'
  const bands = xsBands(only, xd, grid)
  const n = bands.reduce((s, [b]) => s + Number(r[`${pre}_${b}_N`] || 0), 0)
  const q = bands.reduce((s, [b]) => s + Number(r[`${pre}_${b}_Q`] || 0), 0)
  const w = Math.min(470, window.innerWidth - 16)
  const box = cardBox(rect, w, 260)
  const cnt = (v, b) => (onOpen && v > 0
    ? <button onClick={(e) => { e.stopPropagation(); onLeave(true); onOpen(b) }}
              className="font-semibold text-indigo-700 underline decoration-dotted underline-offset-2 hover:decoration-solid">{kfmt(v)}</button>
    : kfmt(v))
  const what = r._group ? 'store × MAJ_CAT pairs' : grid ? 'stores of the value' : 'stores'
  const lim = grid ? 'its limit (plan 100% × the grid\'s cap)' : 'plan 100%'
  return (
    <div onMouseEnter={onEnter} onMouseLeave={() => onLeave()} onClick={(e) => e.stopPropagation()}
         className="fixed z-[80] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug cursor-default overflow-auto"
         style={box}>
      <HoverTable
        title={`${r.MAJ_CAT || 'All'}${grid && r.GRID ? ` · ${r.GRID} ${r.GRID_VAL}` : ''} · ${kfmt(n)} ${what} over ${only === 'exc' ? (grid ? 'the limit' : '100% of plan') : `display + ${xd} days`} — how far over`}
        head={[only === 'exc' ? 'STOCK AFTER RUN ÷ ' + (grid ? 'LIMIT' : 'PLAN') : 'DAYS OF SALE ABOVE DISPLAY', r._group ? 'PAIRS' : 'STORES', 'EXCESS', r._group ? '% OF PAIRS' : '% OF STORES']}
        align={['left', 'right', 'right', 'right']}
        rows={bands.map(([b, l]) => {
          const v = Number(r[`${pre}_${b}_N`] || 0)
          return [<span className={b === 'NOPLAN' || b === 'NOSALE' ? 'text-gray-500' : 'text-gray-800'}>{l}</span>,
                  cnt(v, b), kfmt(r[`${pre}_${b}_Q`]), pctOf(v, n)]
        })}
        foot={['Total', kfmt(n), kfmt(q), n ? '100.0%' : '—']}
        note={only === 'exc'
          ? `Stock after the run (store stock + what this run sends) ÷ ${lim}. No plan: the store has no plan for the ${grid ? 'value' : 'MAJ_CAT'}, so all its stock counts.${onOpen ? ' Click a count for just those stores.' : ''}`
          : `Days of sale above display = (stock after the run − display) ÷ sale/day, sale/day = (plan 100% − display) ÷ ALC_D. Plan ≤ display: no sale/day, all stock above display counts.${onOpen ? ' Click a count for just those stores.' : ''}`} />
    </div>
  )
}

// a store count with the bands card; onOpen(band | null) opens the stores (null: all of them)
function XsBandsCell({ r, k, only, xd, grid, onOpen, cls = 'text-indigo-700' }) {
  const h = useHoverRect()
  const v = Number(r[k] || 0)
  if (!(v > 0)) return kfmt(v)                                // a 0 has no hover and no link
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close()}
          onClick={onOpen ? (e) => { e.stopPropagation(); h.close(true); onOpen(null) } : undefined}
          className={`underline decoration-dotted underline-offset-2 ${onOpen ? `cursor-pointer font-semibold hover:decoration-solid ${cls}` : 'cursor-help decoration-gray-400'}`}>
      {kfmt(v)}
      {h.rect && createPortal(<XsBandsCard r={r} only={only} xd={xd} grid={grid} rect={h.rect} onEnter={h.keep} onLeave={h.close}
                                           onOpen={onOpen && !r._group ? onOpen : null} />, document.body)}
    </span>
  )
}

// GET /excess/split, kept per batch × X × basis × MAJ_CAT × store while the page is open
const XS_SPLIT = new Map()
function useXsSplit(batchId, xd, basis, mc, werks) {
  const key = `${batchId}|${xd}|${basis}|${mc}|${werks || ''}`
  const [, bump] = useState(0)
  useEffect(() => {
    let alive = true
    let e = XS_SPLIT.get(key)
    if (!e || e.status === 'error') {
      if (XS_SPLIT.size > 300) XS_SPLIT.clear()
      const p = msaAllocReviewAPI.excessSplit({ batch_id: batchId, maj_cat: mc, werks: werks || undefined, x_days: xd, basis })
        .then(r => { XS_SPLIT.set(key, { status: 'ready', data: r.data?.data }) })
        .catch(err => { XS_SPLIT.set(key, { status: 'error', error: err.response?.data?.detail || err.message }) })
      e = { status: 'loading', p }
      XS_SPLIT.set(key, e)
    }
    if (e.status === 'loading') e.p.then(() => { if (alive) bump(n => n + 1) })
    return () => { alive = false }
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps
  return XS_SPLIT.get(key) || { status: 'loading' }
}

const xsLimitOf = g => (g.KIND === 'MJ' ? 'MAJ_CAT 100%' : `${g.KIND === 'PRIMARY' ? 'Primary' : 'Cap'} ${Math.round(g.CAP_PCT || 0)}%`)

// one MAJ_CAT (at one store) grid by grid: which grid holds the excess; click a grid for its values
function XsSplitCard({ mc, werks, focus, basis = 'x', rect, onEnter, onLeave, full, onClose }) {
  const ctx = useContext(WhyCtx)
  const xd = ctx.xs.xDays
  const s = useXsSplit(ctx.xs.batchId, xd, basis, mc, werks)
  const [pick, setPick] = useState(null)
  const w = Math.min(werks ? 900 : 980, window.innerWidth - 16)
  const shell = cardShell(full, full ? null : cardBox(rect, w, 380))
  const grids = s.status === 'ready' ? s.data.grids : []
  const mj = grids.find(g => g.GRID === 'MJ')
  const picked = grids.find(g => g.GRID === pick)
  const name = werks ? ctx.storeNames?.[werks] : ''
  const F = (k) => (focus && (k === focus) ? 'bg-orange-50 text-orange-800' : '')
  const open = (g, v, only, n) => (!werks && n > 0
    ? <button onClick={(e) => { e.stopPropagation(); if (full) onClose?.(); else onLeave(true); ctx.openExcessAt({ mc, grid: g.GRID, gv: v.GRID_VAL, only, inactive: g.ACTIVE === false }) }}
              className="font-semibold text-indigo-700 underline decoration-dotted underline-offset-2 hover:decoration-solid">{kfmt(n)}</button>
    : (n > 0 ? kfmt(n) : '—'))
  const q = (n) => (n > 0 ? kfmt(n) : '—')
  const mjv = mj?.rows?.[0]
  return (
    <div onMouseEnter={full ? undefined : onEnter} onMouseLeave={full ? undefined : () => onLeave()} onClick={(e) => e.stopPropagation()}
         className={shell.className} style={shell.style}>
      <div className="pb-1 shrink-0">
        <div className="flex items-start gap-2">
          <div className="font-semibold text-gray-800 truncate">{werks ? `${werks}${name ? ` ${name}` : ''} · ` : ''}{mc} · excess after the run, grid by grid</div>
          <CardFullBtn full={full} onClose={onClose} onExpand={() => { onLeave?.(true); ctx.openFull({ kind: 'xssplit', mc, werks, focus, basis }) }} />
        </div>
        {mj && (werks && mjv
          ? <div className="mt-0.5">Stock after the run <span className="font-mono font-semibold text-gray-900">{kfmt(mjv.CL_STK)}</span> · plan 100% {kfmt(mjv.MBQ_ORIG)} · display + {xd}d {kfmt(mjv.LIM_X)} · over 100% <span className="font-mono font-semibold text-orange-700">{q(mjv.EXC)}</span> · over display + {xd}d <span className="font-mono font-semibold text-orange-700">{q(mjv.EXC_X)}</span> · GRT {q(mjv.RET)}</div>
          : <div className="mt-0.5">MAJ_CAT: over 100% <span className="font-mono font-semibold text-orange-700">{kfmt(mj.EXC)}</span> pcs at {fmt(mj.STORES_EXC)} stores · over display + {xd}d <span className="font-mono font-semibold text-orange-700">{kfmt(mj.EXC_X)}</span> at {fmt(mj.STORES_EXC_X)} · GRT {kfmt(mj.RET)} · short {fmt(mj.STORES_SHORT)} stores, need {kfmt(mj.SHORT)}</div>)}
      </div>
      <div className={full ? 'flex-1 min-h-0 flex flex-col' : 'overflow-auto'}>
        {s.status === 'loading' ? (
          <div className="px-3 py-2 flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the grids of the MAJ_CAT (first time for a batch up to a minute)…</div>
        ) : s.status === 'error' ? <div className="px-3 py-2 text-red-600">Not available: {s.error}</div>
          : full ? <XsSplitFull grids={grids} mc={mc} werks={werks} xd={xd} open={open} onClose={onClose} /> : (
          <>
            <table data-hn-skip="" className={HT.table}>
              <thead className="sticky top-0 uppercase">
                <tr>
                  <th className={`${HT_TH} text-left`}>Grid</th><th className={`${HT_TH} text-left`}>Limit</th>
                  <th className={`${HT_TH} text-left`}>Checked</th><th className={`${HT_TH} text-right`} title="Values over the limit / values planned or with stock">Values over</th>
                  {!werks && <th className={`${HT_TH} text-right ${F('exc')}`}>Stores &gt;limit</th>}
                  <th className={`${HT_TH} text-right ${F('exc')}`}>Excess &gt;limit</th>
                  {!werks && <th className={`${HT_TH} text-right ${F('exc_x')}`}>Stores &gt;disp+{xd}d</th>}
                  <th className={`${HT_TH} text-right ${F('exc_x')}`}>Excess &gt;disp+{xd}d</th>
                  <th className={`${HT_TH} text-right`}>GRT qty</th>
                  {!werks && <th className={`${HT_TH} text-right`}>Short stores</th>}
                  <th className={`${HT_TH} text-right`}>Need left</th><th className={HT_TH}></th>
                </tr>
              </thead>
              <tbody>
                {grids.map(g => {
                  const can = g.PLANNED && g.rows?.length
                  const off = !g.PLANNED || g.ACTIVE === false
                  return (
                    <tr key={g.GRID} onClick={can ? () => setPick(p => (p === g.GRID ? null : g.GRID)) : undefined}
                        className={`border-t border-gray-100 ${pick === g.GRID ? 'bg-orange-50' : can ? 'hover:bg-gray-50 cursor-pointer' : ''} ${off ? 'text-gray-400' : 'text-gray-800'}`}>
                      <td className={`${HT_TD} font-medium`}>{g.GRID === 'MJ' ? 'MAJ_CAT' : g.GRID}</td>
                      <td className={HT_TD}>{xsLimitOf(g)}</td>
                      <td className={HT_TD}>{g.GRID === 'MJ' ? '—' : g.ACTIVE ? <span className="text-indigo-700">Y</span> : g.ACTIVE === false ? 'N' : '?'}</td>
                      {!g.PLANNED ? (
                        <td className={`${HT_TD} italic`} colSpan={werks ? 5 : 8}>no plan for this MAJ_CAT — not counted</td>
                      ) : (
                        <>
                          <td className={HT_NUM}>{g.GRID === 'MJ' ? '—' : `${fmt(g.VALUES_EXC)}/${fmt(g.VALUES_N)}`}</td>
                          {!werks && <td className={`${HT_NUM} ${F('exc')}`}>{q(g.STORES_EXC)}</td>}
                          <td className={`${HT_NUM} font-semibold ${F('exc')}`}>{q(g.EXC)}</td>
                          {!werks && <td className={`${HT_NUM} ${F('exc_x')}`}>{q(g.STORES_EXC_X)}</td>}
                          <td className={`${HT_NUM} font-semibold ${F('exc_x')}`}>{q(g.EXC_X)}</td>
                          <td className={`${HT_NUM} text-emerald-700`}>{q(g.RET)}</td>
                          {!werks && <td className={HT_NUM}>{q(g.STORES_SHORT)}</td>}
                          <td className={`${HT_NUM} text-amber-700`}>{q(g.SHORT)}</td>
                        </>
                      )}
                      <td className={`${HT_TD} text-gray-300`}>{can ? (pick === g.GRID ? <ChevronDown className="w-3 h-3" /> : <ChevronRight className="w-3 h-3" />) : null}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            {picked ? <XsValuesTable g={picked} mc={mc} werks={werks} xd={xd} F={F} open={open} q={q} />
              : <div className="px-3 py-1.5 text-[10px] text-indigo-700 border-t border-gray-100">Click a grid for its values{werks ? ' at this store' : ' — then a store count for those stores'}.</div>}
          </>
        )}
      </div>
      <div className="pt-1 text-[10px] text-gray-400 shrink-0">
        Each grid holds every value to its own limit — Primary grids at 100% of plan, capped grids at their cap % (Grid Builder, else 130%) — so a store can be over in one value and short in another: a grid&apos;s excess is not the MAJ_CAT&apos;s, and one piece sits in every grid (never add grids up). Checked N: the run did not check the grid for the MAJ_CAT. Values without the attribute (BLANK) are left out. APP / GM only.{werks ? ' At a store the values listed are those with stock above display or need left.' : ''}
      </div>
    </div>
  )
}

function XsValuesTable({ g, mc, werks, xd, F, open, q }) {
  const v1 = (v) => (g.GRID === 'MJ' ? mc : <>{v.GRID_VAL || '—'}{!(v.NAT_PLAN > 0) && <span className="ml-1 text-[10px] text-red-600" title="No store has a plan for this value: all its stock is excess">planned nowhere</span>}</>)
  const sum = (k) => g.rows.reduce((s, v) => s + Number(v[k] || 0), 0)
  return (
    <div className="mt-2">
      <div className="pb-1 font-semibold text-gray-800">{g.GRID === 'MJ' ? 'MAJ_CAT' : g.GRID} · {xsLimitOf(g)}{werks ? ` · values at ${werks}` : ' · values (store counts open those stores)'}</div>
      <table data-hn-skip="" className={HT.table}>
        <thead className="uppercase">
          {werks ? (
            <tr>
              <th className={`${HT_TH} text-left`}>Value</th><th className={`${HT_TH} text-right`}>Display</th>
              <th className={`${HT_TH} text-right`}>Plan 100%</th><th className={`${HT_TH} text-right`}>Limit</th>
              <th className={`${HT_TH} text-right`}>Disp+{xd}d</th><th className={`${HT_TH} text-right`}>Store stock</th>
              <th className={`${HT_TH} text-right`}>In transit</th><th className={`${HT_TH} text-right`}>Stock after run</th>
              <th className={`${HT_TH} text-right ${F('exc')}`}>Excess &gt;limit</th><th className={`${HT_TH} text-right ${F('exc_x')}`}>Excess &gt;disp+{xd}d</th>
              <th className={`${HT_TH} text-right`}>GRT qty</th><th className={`${HT_TH} text-right`}>Need left</th>
            </tr>
          ) : (
            <tr>
              <th className={`${HT_TH} text-left`}>Value</th>
              <th className={`${HT_TH} text-right`} title="The value's plan at all stores (MBQ@100%)">Plan 100%</th>
              <th className={`${HT_TH} text-right ${F('exc')}`}>Stores &gt;limit</th><th className={`${HT_TH} text-right ${F('exc')}`}>Excess &gt;limit</th>
              <th className={`${HT_TH} text-right ${F('exc_x')}`}>Stores &gt;disp+{xd}d</th><th className={`${HT_TH} text-right ${F('exc_x')}`}>Excess &gt;disp+{xd}d</th>
              <th className={`${HT_TH} text-right`}>GRT stores</th><th className={`${HT_TH} text-right`}>GRT qty</th>
              <th className={`${HT_TH} text-right`}>Of which no plan</th>
              <th className={`${HT_TH} text-right`}>Short stores</th><th className={`${HT_TH} text-right`}>Need left</th>
              <th className={`${HT_TH} text-right`}>Can go</th>
            </tr>
          )}
        </thead>
        <tbody>
          {g.rows.map(v => (werks ? (
            <tr key={v.GRID_VAL} className="border-t border-gray-100 text-gray-800">
              <td className={`${HT_TD} font-medium`}>{v1(v)}</td><td className={HT_NUM}>{kfmt(v.DISP_Q)}</td>
              <td className={HT_NUM}>{kfmt(v.MBQ_ORIG)}</td><td className={HT_NUM}>{kfmt(v.LIM)}</td>
              <td className={HT_NUM}>{kfmt(v.LIM_X)}</td><td className={HT_NUM}>{kfmt(v.OP_STK)}</td>
              <td className={HT_NUM}>{kfmt(v.SHIP_QTY)}</td><td className={`${HT_NUM} font-semibold`}>{kfmt(v.CL_STK)}</td>
              <td className={`${HT_NUM} font-semibold text-orange-700 ${F('exc')}`}>{q(v.EXC)}</td>
              <td className={`${HT_NUM} font-semibold text-orange-700 ${F('exc_x')}`}>{q(v.EXC_X)}</td>
              <td className={`${HT_NUM} text-emerald-700`}>{q(v.RET)}</td><td className={`${HT_NUM} text-amber-700`}>{q(v.REQ_REM)}</td>
            </tr>
          ) : (
            <tr key={v.GRID_VAL} className="border-t border-gray-100 text-gray-800">
              <td className={`${HT_TD} font-medium`}>{v1(v)}</td>
              <td className={HT_NUM}>{q(v.NAT_PLAN)}</td>
              <td className={`${HT_NUM} ${F('exc')}`}>{open(g, v, 'exc', v.STORES_EXC)}</td>
              <td className={`${HT_NUM} font-semibold text-orange-700 ${F('exc')}`}>{q(v.EXC)}</td>
              <td className={`${HT_NUM} ${F('exc_x')}`}>{open(g, v, 'exc_x', v.STORES_EXC_X)}</td>
              <td className={`${HT_NUM} font-semibold text-orange-700 ${F('exc_x')}`}>{q(v.EXC_X)}</td>
              <td className={HT_NUM}>{open(g, v, 'ret', v.STORES_RET)}</td>
              <td className={`${HT_NUM} text-emerald-700`}>{q(v.RET)}</td>
              <td className={HT_NUM}>{q(v.NOPLAN_RET)}</td>
              <td className={HT_NUM}>{open(g, v, 'short', v.STORES_SHORT)}</td>
              <td className={`${HT_NUM} text-amber-700`}>{q(v.SHORT)}</td>
              <td className={`${HT_NUM} font-semibold`}>{q(v.CAN_GO)}</td>
            </tr>
          )))}
          {g.rows.length > 1 && (werks ? (
            <tr className="bg-gray-50 font-semibold text-gray-800">
              <td className={HT_TD}>Total · {g.rows.length} values</td><td className={HT_NUM}>{kfmt(sum('DISP_Q'))}</td>
              <td className={HT_NUM}>{kfmt(sum('MBQ_ORIG'))}</td><td className={HT_NUM}>{kfmt(sum('LIM'))}</td>
              <td className={HT_NUM}>{kfmt(sum('LIM_X'))}</td><td className={HT_NUM}>{kfmt(sum('OP_STK'))}</td>
              <td className={HT_NUM}>{kfmt(sum('SHIP_QTY'))}</td><td className={HT_NUM}>{kfmt(sum('CL_STK'))}</td>
              <td className={HT_NUM}>{kfmt(sum('EXC'))}</td><td className={HT_NUM}>{kfmt(sum('EXC_X'))}</td>
              <td className={HT_NUM}>{kfmt(sum('RET'))}</td><td className={HT_NUM}>{kfmt(sum('REQ_REM'))}</td>
            </tr>
          ) : (
            <tr className="bg-gray-50 font-semibold text-gray-800">
              <td className={HT_TD}>Total · {g.rows.length} values</td>
              <td className={HT_NUM}>{kfmt(sum('NAT_PLAN'))}</td>
              <td className={HT_NUM} title="store × value pairs">{kfmt(sum('STORES_EXC'))}</td><td className={HT_NUM}>{kfmt(sum('EXC'))}</td>
              <td className={HT_NUM} title="store × value pairs">{kfmt(sum('STORES_EXC_X'))}</td><td className={HT_NUM}>{kfmt(sum('EXC_X'))}</td>
              <td className={HT_NUM} title="store × value pairs">{kfmt(sum('STORES_RET'))}</td><td className={HT_NUM}>{kfmt(sum('RET'))}</td>
              <td className={HT_NUM}>{kfmt(sum('NOPLAN_RET'))}</td>
              <td className={HT_NUM} title="store × value pairs">{kfmt(sum('STORES_SHORT'))}</td><td className={HT_NUM}>{kfmt(sum('SHORT'))}</td>
              <td className={HT_NUM}>{kfmt(sum('CAN_GO'))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

// an excess figure (pcs) of one MAJ_CAT (at one store): hover = grid by grid
function XsSplitCell({ v, mc, werks, focus, basis }) {
  const h = useHoverRect()
  const n = Number(v || 0)
  if (!(n > 0) || !mc) return kfmt(n)                         // a 0 has no hover
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close()}
          className="underline decoration-dotted underline-offset-2 decoration-orange-400 cursor-help">
      {kfmt(n)}
      {h.rect && createPortal(<XsSplitCard mc={mc} werks={werks} focus={focus} basis={basis} rect={h.rect} onEnter={h.keep} onLeave={h.close} />, document.body)}
    </span>
  )
}

// a group / total row of the MAJ_CAT table: its MAJ_CATs with the most excess
function XsGroupTable({ r, focus, xd }) {
  const k = focus === 'exc' ? 'XS_QTY_100' : 'XS_QTY_X'
  const all = leafRows(r)
  const leaves = all.filter(x => Number(x[k]) > 0).sort((a, b) => b[k] - a[k])
  const top = leaves.slice(0, 15)
  const sum = (c) => all.reduce((s, x) => s + Number(x[c] || 0), 0)
  return (
    <HoverTable
      title={`${r.MAJ_CAT || 'All'} · ${fmt(leaves.length)} MAJ_CATs with stock after the run over ${focus === 'exc' ? '100% of plan' : `display + ${xd} days`}`}
      head={['MAJ_CAT', 'STORES >100%', 'EXCESS >100%', `STORES >DISP+${xd}D`, `EXCESS >DISP+${xd}D`, 'GRT QTY']}
      align={['left', 'right', 'right', 'right', 'right', 'right']}
      rows={top.map(x => [x.MAJ_CAT, fmt(x.XS_STORES_100), kfmt(x.XS_QTY_100), fmt(x.XS_STORES_X), kfmt(x.XS_QTY_X), kfmt(x.XS_RET)])}
      foot={['Total', fmt(sum('XS_STORES_100')), kfmt(sum('XS_QTY_100')), fmt(sum('XS_STORES_X')), kfmt(sum('XS_QTY_X')), kfmt(sum('XS_RET'))]}
      note={`${leaves.length > top.length ? `Top ${top.length} of ${leaves.length}. ` : ''}Stores: store × MAJ_CAT. Hover a MAJ_CAT's figure for its grids.`} />
  )
}

// MAJ_CAT table: stores / qty over 100% and over display + X days (GET /excess). A store count: hover = how far
// over, click = the Excess / GRT view on the MAJ_CAT with those stores; an excess figure: hover = grid by grid
function XsMcCell({ r, k, only, focus }) {
  const ctx = useContext(WhyCtx)
  const h = useHoverRect()
  if (ctx && ctx.excessMc.status !== 'ready' && r[k] === undefined)
    return ctx.excessMc.status === 'error' ? <span className="text-gray-300" title={`Not available: ${ctx.excessMc.error}`}>—</span>
      : <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" />
  const v = Number(r[k] || 0)
  if (!ctx || !(v > 0)) return kfmt(v)                        // a 0 has no hover and no link
  const one = !r._group
  const xd = ctx.xs.xDays
  if (only) {
    const can = one || r._skip
    return (
      <span onMouseEnter={h.enter} onMouseLeave={() => h.close()}
            onClick={can ? (e) => { e.stopPropagation(); h.close(true); ctx.openExcess(r, only) } : undefined}
            className={`underline decoration-dotted underline-offset-2 ${can ? 'cursor-pointer text-orange-700 decoration-orange-400 hover:decoration-solid' : 'cursor-help decoration-gray-400'}`}>
        {kfmt(v)}
        {h.rect && createPortal(<XsBandsCard r={r} only={only} xd={xd} rect={h.rect} onEnter={h.keep} onLeave={h.close}
                                             onOpen={one ? (b) => ctx.openExcess(r, only, b) : null} />, document.body)}
      </span>
    )
  }
  if (one) return <XsSplitCell v={v} mc={r.MAJ_CAT} focus={focus} />
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close()} className="underline decoration-dotted underline-offset-2 decoration-gray-400 cursor-help">
      {kfmt(v)}
      {h.rect && createPortal(<FloatCard at={{ x: h.rect.left, y: h.rect.bottom, top: h.rect.top }} width={560} className="p-2"><XsGroupTable r={r} focus={focus} xd={xd} /></FloatCard>, document.body)}
    </span>
  )
}

// rows + their excess after the run (XS_EXC / XS_EXC_X / XS_RET, 0 when the row has none) once GET /excess/stores is in
function withXs(rows, st, keyOf) {
  if (!rows) return rows
  if (st.status === 'error') return rows.map(r => ({ ...r, _xsErr: st.error }))
  if (st.status !== 'ready') return rows
  return rows.map(r => { const x = st.by[keyOf(r)]; return { ...r, XS_EXC: x?.EXC || 0, XS_EXC_X: x?.EXC_X || 0, XS_RET: x?.RET || 0 } })
}

// Stores tab / store view (MJ): a store's excess in a MAJ_CAT; hover = grid by grid at that store
function StoreXsCell({ r, k, mc, werks, focus }) {
  if (r._xsErr) return <span className="text-gray-300" title={`Not available: ${r._xsErr}`}>—</span>
  if (r[k] === undefined) return r._group ? '' : <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" />
  if (r._group || !k.startsWith('XS_EXC')) return kfmt(r[k])
  return <XsSplitCell v={r[k]} mc={mc} werks={werks} focus={focus} />
}

/* ─────────────────────────────────────────────────────────────────────────
   EXCESS / GRT — excess stock at stores and the return (GRT) list (user
   2026-11-26; backend msa_alloc_excess). Per store × MAJ_CAT (By MAJ_CAT) or
   store × MAJ_CAT × grid value of the Primary and capped grids (By grid):
     stock after the run = OP_STK + SHIP
     over 100 %          = above MBQ@100% × cap (MAJ_CAT 100 %, grids as the listing caps them)
     over display + X    = above DISP_Q + sale/day × X, sale/day = (MBQ@100% − DISP_Q) ÷ ALC_D
     GRT qty             = the excess on the basis, whole pieces, at most the stock at the store now
   with the short stores of the same MAJ_CAT (value) and what the returns could
   cover at the same RDC. APP / GM only. The GRT file is the workbook for the
   store team.
   ───────────────────────────────────────────────────────────────────────── */
const X_DAYS_DEFAULT = 45
const XS_ONLY = [['ret', 'GRT'], ['exc', 'Over limit'], ['exc_x', 'Over display + X'], ['short', 'Short'], ['', 'All']]

function XsCount({ v, onOpen, cls = 'text-indigo-700' }) {
  const n = Number(v || 0)
  if (!(n > 0)) return kfmt(n)                                // a 0 has no link
  return (
    <button onClick={(e) => { e.stopPropagation(); onOpen() }}
            className={`font-semibold underline decoration-dotted underline-offset-2 hover:decoration-solid ${cls}`}>{kfmt(n)}</button>
  )
}

function XsStat({ label, value, sub, tone = 'text-gray-900', tip }) {
  return (
    <div className="flex-1 basis-0 min-w-[130px] rounded-lg px-2.5 py-1.5 border border-gray-200 bg-white" title={tip}>
      <div className="text-[10px] uppercase tracking-wider text-gray-500 truncate">{label}</div>
      <div className={`text-base font-semibold leading-tight ${tone}`}>{value}</div>
      <div className="text-[10px] text-gray-500 truncate">{sub || ' '}</div>
    </div>
  )
}

function ExcessView({ batchId, xDays, setXDays, opts, setOpts, sel, setSel, canExport }) {
  const [sum, setSum] = useState({ status: 'idle' })
  const [rows, setRows] = useState({ status: 'idle', items: [] })
  const [xIn, setXIn] = useState(String(xDays))
  const [busy, setBusy] = useState(false)
  useEffect(() => { setXIn(String(xDays)) }, [xDays])
  const grid = opts.report === 'grid'
  const xd = xDays
  const lim = grid ? 'LIMIT (CAP)' : '100%'
  const base = { batch_id: batchId, report: opts.report, x_days: xd, basis: opts.basis, active_only: opts.active }

  useEffect(() => {
    if (!batchId) return
    let alive = true
    setSum({ status: 'loading' })
    msaAllocReviewAPI.excess(base)
      .then(r => { if (alive) setSum({ status: 'ready', ...r.data?.data }) })
      .catch(e => { if (alive) setSum({ status: 'error', error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, opts.report, opts.basis, opts.active, xd]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!batchId || !sel?.mc) { setRows({ status: 'idle', items: [] }); return }
    let alive = true
    setRows({ status: 'loading', items: [] })
    msaAllocReviewAPI.excessStores({ ...base, maj_cat: sel.mc, grid: sel.grid || undefined,
                                     grid_val: sel.grid ? sel.gv : undefined, only: sel.only || undefined })
      .then(r => { if (alive) setRows({ status: 'ready', items: r.data?.data?.items || [] }) })
      .catch(e => { if (alive) setRows({ status: 'error', items: [], error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, opts.report, opts.basis, opts.active, xd, sel?.mc, sel?.grid, sel?.gv, sel?.only]) // eslint-disable-line react-hooks/exhaustive-deps

  const commitX = () => {
    const v = Math.round(Number(xIn))
    if (Number.isFinite(v) && v >= 0 && v <= 365) setXDays(v)
    else setXIn(String(xDays))
  }
  const exportGrt = async () => {
    setBusy(true)
    try {
      const r = await msaAllocReviewAPI.excessExport(base)
      downloadBlob(r, `grt_excess_${batchId}.xlsx`)
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not make the GRT file')
    } finally { setBusy(false) }
  }
  const pick = (r, only, band) => setSel({ mc: r.MAJ_CAT, grid: grid ? r.GRID : null, gv: grid ? r.GRID_VAL : null, only, band: band || null })
  const keyOf = (r) => `${r.MAJ_CAT}|${r.GRID || ''}|${r.GRID_VAL || ''}`
  const selKey = sel?.mc ? `${sel.mc}|${grid ? sel.grid || '' : 'MJ'}|${grid ? sel.gv || '' : ''}` : null

  const T = (k, l, tip, extra = {}) => ({ k, l, tip, num: true, ...extra })
  const sumCols = useMemo(() => [
    { k: 'MAJ_CAT', l: 'MAJ_CAT', cls: 'font-medium text-indigo-700', tip: 'Click a row for its stores.' },
    { k: 'SEG', l: 'SEG', cls: 'text-gray-500' }, { k: 'DIV', l: 'DIV', cls: 'text-gray-500' },
    ...(grid ? [
      { k: 'GRID', l: 'GRID', tip: 'Primary grids and grids with a cap on (Grid Builder).' },
      { k: 'GRID_VAL', l: 'VALUE' },
      { k: 'KIND', l: 'TYPE', render: r => (r._group ? '' : `${r.KIND === 'PRIMARY' ? 'Primary' : 'Cap'} ${Math.round(r.CAP_PCT || 0)}%`),
        tip: 'Primary: the listing holds the value to its plan (Grid Builder cap %, else the run growth). Cap: the value may reach its cap % of plan (Grid Builder, else 130 %).' },
      { k: 'ACTIVE', l: 'ACTIVE', render: r => (r._group ? '' : r.ACTIVE ? 'Y' : 'N'),
        tip: 'Y: the run checked this grid for the MAJ_CAT (GH flag).' },
    ] : []),
    T('STORES_EXC', `STORES >${lim}`, `Stores whose stock after the run is above ${grid ? 'the value\'s limit: plan 100% × the grid\'s cap' : '100% of plan (MBQ@100%)'}. Click for those stores.`,
      { render: r => (r._group ? kfmt(r.STORES_EXC) : <XsBandsCell r={r} k="STORES_EXC" only="exc" xd={xd} grid={grid} onOpen={(b) => pick(r, 'exc', b)} />) }),
    T('EXC', `EXCESS >${lim}`, `Σ stock after the run above the limit (whole pieces).${grid ? '' : ' Hover: grid by grid.'}`,
      { render: r => (r._group || grid ? kfmt(r.EXC) : <XsSplitCell v={r.EXC} mc={r.MAJ_CAT} focus="exc" basis={opts.basis} />) }),
    T('STORES_EXC_X', `STORES >DISP+${xd}D`, `Stores whose stock after the run is above display + ${xd} days of sale (sale/day = (plan 100% − display) ÷ ALC_D). Click for those stores.`,
      { render: r => (r._group ? kfmt(r.STORES_EXC_X) : <XsBandsCell r={r} k="STORES_EXC_X" only="exc_x" xd={xd} grid={grid} onOpen={(b) => pick(r, 'exc_x', b)} />) }),
    T('EXC_X', `EXCESS >DISP+${xd}D`, `Σ stock after the run above display + ${xd} days.${grid ? '' : ' Hover: grid by grid.'}`,
      { render: r => (r._group || grid ? kfmt(r.EXC_X) : <XsSplitCell v={r.EXC_X} mc={r.MAJ_CAT} focus="exc_x" basis={opts.basis} />) }),
    T('STORES_RET', 'GRT STORES', 'Stores with something to pack and send back. Click for the list.',
      { render: r => (r._group ? kfmt(r.STORES_RET) : <XsCount v={r.STORES_RET} onOpen={() => pick(r, 'ret')} cls="text-emerald-700" />) }),
    T('RET', 'GRT QTY', `To send back to the RDC: the excess over ${opts.basis === 'x' ? `display + ${xd} days` : `the ${grid ? 'limit' : 'plan (100%)'}`}, whole pieces, at most the stock at the store now.`,
      { cls: 'font-semibold text-emerald-700' }),
    T('NOPLAN_RET', 'OF WHICH NO PLAN', `GRT qty at stores with no plan for the ${grid ? 'value' : 'MAJ_CAT'} (plan 0): all their stock is excess.`),
    T('STORES_SHORT', 'SHORT STORES', `Stores of the ${grid ? 'value' : 'MAJ_CAT'} with need left after the run. Click for them.`,
      { render: r => (r._group ? kfmt(r.STORES_SHORT) : <XsCount v={r.STORES_SHORT} onOpen={() => pick(r, 'short')} cls="text-amber-700" />) }),
    T('SHORT', 'NEED LEFT', 'Σ requirement left after the run at the short stores.'),
    T('CAN_GO', 'CAN GO', 'What the GRT qty could cover at short stores of the same RDC: Σ over RDC of MIN(GRT qty, need left).',
      { cls: 'font-semibold' }),
  ], [grid, xd, lim, opts.basis]) // eslint-disable-line react-hooks/exhaustive-deps

  const storeCols = useMemo(() => [
    { k: 'WERKS', l: 'STORE', cls: 'font-medium' }, { k: 'ST_NAME', l: 'STORE NAME' },
    { k: 'ST_STATUS', l: 'STORE STATUS', tip: ST_STATUS_TIP, render: r => (r._group ? '' : r.ST_STATUS ? <Chip text={r.ST_STATUS} map={ST_STATUS_STYLE} /> : '—') },
    { k: 'RDC', l: 'RDC' },
    T('DISP_Q', 'DISPLAY', 'Display quantity of the store (listing DISP_Q).'),
    T('MBQ_ORIG', 'PLAN 100%', 'MBQ@100% = display + ALC_D days of sale.'),
    ...(grid ? [T('LIM', 'LIMIT (CAP)', 'Plan 100% × the grid\'s cap.')] : []),
    T('ALC_D', 'ALC_D', 'Allocation days of the store.', { total: false }),
    T('SAL_D', 'SALE / DAY', '(Plan 100% − display) ÷ ALC_D: the plan\'s own sale a day.', { render: r => (r._group ? '' : Number(r.SAL_D || 0).toFixed(1)) }),
    T('LIM_X', `DISP+${xd}D`, `Display + sale/day × ${xd}.`, { render: r => (r._group ? '' : fmt(r.LIM_X)) }),
    T('OP_STK', 'STORE STOCK', 'Store stock at the run (raw).'),
    T('SHIP_QTY', 'IN TRANSIT', 'What this run sends the store.'),
    T('CL_STK', 'STOCK AFTER RUN', 'Store stock + in transit.'),
    T('EXC', `EXCESS >${lim}`, `Stock after the run above the limit.${grid ? '' : ' Hover: the store grid by grid.'}`,
      { render: r => (r._group || grid ? kfmt(r.EXC) : <XsSplitCell v={r.EXC} mc={r.MAJ_CAT} werks={r.WERKS} focus="exc" basis={opts.basis} />) }),
    T('EXC_X', `EXCESS >DISP+${xd}D`, `Stock after the run above display + ${xd} days.${grid ? '' : ' Hover: the store grid by grid.'}`,
      { render: r => (r._group || grid ? kfmt(r.EXC_X) : <XsSplitCell v={r.EXC_X} mc={r.MAJ_CAT} werks={r.WERKS} focus="exc_x" basis={opts.basis} />) }),
    T('RET', 'GRT QTY', 'Pack and send back: the excess on the basis, at most the store stock now.', { cls: 'font-semibold text-emerald-700' }),
    T('REQ_REM', 'NEED LEFT', 'Requirement left after the run (the store is short).', { cls: 'text-amber-700' }),
    { k: 'BAND', l: 'HOW FAR OVER', tip: 'Stock after the run ÷ the limit, and the days of sale above display (the bands of the store-count hover).',
      sortVal: r => `${r.BAND_EXC || ''}|${r.BAND_X || ''}`,
      render: r => (r._group ? '' : [r.BAND_EXC && xsBandLabel('exc', r.BAND_EXC, xd, grid), r.BAND_X && xsBandLabel('exc_x', r.BAND_X, xd, grid)].filter(Boolean).join(' · ')) },
  ], [grid, xd, lim, opts.basis]) // eslint-disable-line react-hooks/exhaustive-deps

  const t = sum.totals || {}
  const items = sum.items || []
  // a band picked in the store-count hover: only the stores in it (the band the server gave each row)
  const bandKey = sel?.only === 'exc' ? 'BAND_EXC' : 'BAND_X'
  const shownRows = sel?.band ? rows.items.filter(x => x[bandKey] === sel.band) : rows.items
  const selRow = items.find(r => keyOf(r) === selKey)
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <div className="inline-flex rounded-md border border-gray-300 overflow-hidden text-xs">
          {[['mj', 'By MAJ_CAT'], ['grid', 'By grid (Primary + capped)']].map(([v, l]) => (
            <button key={v} onClick={() => { setOpts(o => ({ ...o, report: v })); setSel(null) }}
                    className={`px-2.5 py-1 ${opts.report === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>{l}</button>
          ))}
        </div>
        <label className="inline-flex items-center gap-1 text-xs text-gray-600" title="Display + X days of sale: the store keeps this much; the rest is excess.">
          Display +
          <input type="number" min={0} max={365} value={xIn} onChange={e => setXIn(e.target.value)} onBlur={commitX}
                 onKeyDown={e => { if (e.key === 'Enter') commitX() }}
                 className="w-14 border border-gray-300 rounded px-1 py-0.5 text-xs text-right" />
          days
          {xd !== X_DAYS_DEFAULT && <button onClick={() => setXDays(X_DAYS_DEFAULT)} className="text-indigo-600 hover:underline ml-1">reset {X_DAYS_DEFAULT}</button>}
        </label>
        <div className="inline-flex items-center gap-1 text-xs text-gray-600">
          GRT on
          <div className="inline-flex rounded-md border border-gray-300 overflow-hidden">
            {[['x', `Display + ${xd} days`], ['cap', grid ? 'Limit (cap)' : '100% of plan']].map(([v, l]) => (
              <button key={v} onClick={() => setOpts(o => ({ ...o, basis: v }))}
                      className={`px-2 py-0.5 ${opts.basis === v ? 'bg-emerald-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>{l}</button>
            ))}
          </div>
        </div>
        {grid && (
          <label className="inline-flex items-center gap-1 text-xs text-gray-600" title="Off: every Primary and capped grid that has a plan for the MAJ_CAT, checked by the run or not.">
            <input type="checkbox" checked={opts.active} onChange={e => setOpts(o => ({ ...o, active: e.target.checked }))} />
            Only grids the run checked for the MAJ_CAT
          </label>
        )}
        {canExport && (
          <button onClick={exportGrt} disabled={busy || sum.status !== 'ready'}
                  title="Workbook for the store team: GRT list per store, store totals, where it goes (short stores of the same RDC), short stores, the rule."
                  className="ml-auto inline-flex items-center gap-1 px-2.5 py-1 text-xs rounded-md bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50">
            {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Download className="w-3.5 h-3.5" />} GRT file (Excel)
          </button>
        )}
      </div>

      {sum.status === 'loading' && <Loading text="Reading the stores' stock against their plan (first time for a batch ~10–30 s)…" />}
      {sum.status === 'error' && <div className="text-sm text-red-600">Not available: {sum.error}</div>}
      {sum.status === 'ready' && (
        <>
          <div className="flex gap-1.5 overflow-x-auto pb-0.5">
            <XsStat label={`Stores >${grid ? 'limit' : '100%'}`} value={kfmt(t.STORES_EXC)} sub={`excess ${kfmt(t.EXC)} pcs`}
                    tip={grid ? 'store × MAJ_CAT × value pairs' : 'store × MAJ_CAT pairs'} />
            <XsStat label={`Stores >display + ${xd}d`} value={kfmt(t.STORES_EXC_X)} sub={`excess ${kfmt(t.EXC_X)} pcs`} />
            <XsStat label="GRT qty" tone="text-emerald-700" value={kfmt(t.RET)} sub={`${kfmt(t.STORES_RET)} store lines · ${kfmt(t.NOPLAN_RET)} with no plan`} />
            <XsStat label="Short (same MAJ_CAT)" tone="text-amber-700" value={kfmt(t.SHORT)} sub={`${kfmt(t.STORES_SHORT)} store lines need it`} />
            <XsStat label="Can go to short stores" value={kfmt(t.CAN_GO)} sub="same RDC, MIN(GRT, need)" />
          </div>
          <div className="text-[11px] text-gray-500">
            APP / GM only. Stock after the run = store stock + what this run sends. {grid
              ? `Grids: ${(sum.grids || []).map(g => `${g.grid} ${g.kind === 'PRIMARY' ? 'primary' : 'cap'} ${Math.round(g.cap_pct)}%`).join(' · ')}. A grid with no plan for the MAJ_CAT and the (BLANK) value are left out; one piece sits in every grid, so add GRT up within one grid.`
              : 'Limit = 100% of plan (MBQ@100%).'} Sale/day = (plan 100% − display) ÷ ALC_D.
          </div>
          <ReviewTable key={`xs|${batchId}|${opts.report}`} tableId={`excess-${opts.report}`} rows={items} columns={sumCols}
                       rowKey={keyOf} activeKey={selKey} onRowClick={r => pick(r, sel?.only ?? 'ret')}
                       defaultSort={{ k: 'RET', dir: 'desc' }} csvName={`excess_${batchId}_${opts.report}`} unit="rows"
                       totals={n => `Total · ${n}`} maxHeight="44vh" />
        </>
      )}

      {sel?.mc && (
        <div className="border border-gray-200 rounded-lg p-2 space-y-1.5 bg-white">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-semibold text-gray-800">{sel.mc}{grid && sel.grid ? ` · ${sel.grid} ${sel.gv}` : ''}</span>
            <span className="text-xs text-gray-500">stores</span>
            <div className="inline-flex rounded-md border border-gray-300 overflow-hidden text-xs">
              {XS_ONLY.map(([v, l]) => (
                <button key={v} onClick={() => setSel(s => ({ ...s, only: v, band: null }))}
                        className={`px-2 py-0.5 ${(sel.only || '') === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>
                  {v === 'exc_x' ? `Over display + ${xd}d` : v === 'exc' ? `Over ${grid ? 'limit' : '100%'}` : l}
                </button>
              ))}
            </div>
            {sel.band && (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-orange-50 text-orange-800 text-xs">
                {sel.only === 'exc' ? 'stock after run ÷ ' + (grid ? 'limit' : 'plan') : 'days above display'}: {xsBandLabel(sel.only, sel.band, xd, grid)}
                <button onClick={() => setSel(s => ({ ...s, band: null }))} className="text-orange-500 hover:text-orange-800" title="All bands"><X className="w-3 h-3" /></button>
              </span>
            )}
            {selRow && <span className="text-xs text-gray-500">GRT {kfmt(selRow.RET)} · need left {kfmt(selRow.SHORT)} · can go {kfmt(selRow.CAN_GO)}</span>}
            <button onClick={() => setSel(null)} className="ml-auto p-1 text-gray-400 hover:text-gray-700" title="Close"><X className="w-4 h-4" /></button>
          </div>
          {rows.status === 'loading' ? <Loading text="Loading the stores…" />
            : rows.status === 'error' ? <div className="text-sm text-red-600">Not available: {rows.error}</div>
            : <ReviewTable key={`xs-st|${batchId}|${opts.report}|${selKey}|${sel.only}|${sel.band || ''}`} tableId={`excess-stores-${opts.report}`}
                           rows={shownRows} columns={storeCols} rowKey={r => `${r.WERKS}|${r.GRID}|${r.GRID_VAL}`}
                           defaultSort={{ k: sel.only === 'short' ? 'REQ_REM' : 'RET', dir: 'desc' }}
                           csvName={`excess_${batchId}_${sel.mc}`} unit="stores" totals={n => `Total · ${n} stores`} maxHeight="44vh"
                           emptyText="No stores" />}
        </div>
      )}
    </div>
  )
}

// A hover card opened full screen (user 2026-11-26: "can we expand full screen hover"): the same card,
// pinned over the page until × / Esc / a click outside it. ctx.openFull({ kind, … }) opens one.
function FullPanel({ onClose, children }) {
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return createPortal(
    <div className="fixed inset-0 z-[90] bg-black/30 flex" onMouseDown={onClose}>
      <div className="m-3 flex-1 min-w-0 bg-white rounded-lg shadow-2xl flex flex-col overflow-hidden" onMouseDown={(e) => e.stopPropagation()}>
        {children}
      </div>
    </div>, document.body)
}

// the expand / close button in a card's header
function CardFullBtn({ full, onExpand, onClose }) {
  return full
    ? <button onClick={(e) => { e.stopPropagation(); onClose?.() }} title="Close (Esc)"
              className="ml-auto shrink-0 p-1 rounded text-gray-500 hover:text-gray-900 hover:bg-white"><X className="w-4 h-4" /></button>
    : <button onClick={(e) => { e.stopPropagation(); onExpand?.() }} title="Open full screen (sort, filter, Display, export)"
              className="ml-auto shrink-0 inline-flex items-center gap-1 px-1.5 py-0.5 rounded border border-gray-300 bg-white text-[10px] text-gray-600 hover:text-indigo-700 hover:border-indigo-300"><Maximize2 className="w-3 h-3" />Full screen</button>
}

// the shell of a card: a floating box at the cell, or the full-screen panel's body
const cardShell = (full, box) => (full
  ? { className: 'flex flex-col h-full min-h-0 bg-white p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug', style: {} }
  : { className: 'fixed z-[80] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 normal-case tracking-normal text-left font-normal leading-snug cursor-default flex flex-col', style: box })

/* ─────────────────────────────────────────────────────────────────────────
   MSA REM OPTS — the options with MSA left after the run and how many of them
   pass the run's TBL size check on the sizes left (user 2026-11-26, "4/15";
   backend msa_alloc_optrem): OPTS_OK / OPTS per MAJ_CAT; hover = the stores by
   OPT_STATUS and the options, each with what its stock left could cover; full
   screen = the options as a table (sort, filter, Display, export); a store count
   opens the option in MSA Option Status, which links back here (?orm=).
   ───────────────────────────────────────────────────────────────────────── */
const OR_STATUS = [['NL', 'NL · newly listed'], ['RL', 'RL · running'], ['WRL', 'WRL · listed, nothing sent'],
                   ['UNQ', 'UNQ · new option not allocated'], ['MIX', 'MIX'], ['L', 'L'], ['OTHER', 'other']]
const orCheckText = (c) => (!c || !c.mode ? 'the run\'s TBL size check'
  : c.mode === 'CONT' ? (c.cont > 0 ? `size CONT % of the sizes left ≥ ${Math.round(c.cont * 100)}% of the company size plan` : 'size check off in the run')
  : `sizes left ≥ ${Math.round((c.ratio || 0) * 100)}% of the sizes${c.min ? ` and ≥ ${c.min} sizes` : ''}`)

// GET /opt-rem/options, kept per batch × MAJ_CAT while the page is open
const OR_OPTS = new Map()
function useOptRemOptions(batchId, mc) {
  const key = `${batchId}|${mc}`
  const [, bump] = useState(0)
  useEffect(() => {
    let alive = true
    let e = OR_OPTS.get(key)
    if (!e || e.status === 'error') {
      if (OR_OPTS.size > 200) OR_OPTS.clear()
      const p = msaAllocReviewAPI.optRemOptions({ batch_id: batchId, maj_cat: mc })
        .then(r => { OR_OPTS.set(key, { status: 'ready', data: r.data?.data }) })
        .catch(err => { OR_OPTS.set(key, { status: 'error', error: err.response?.data?.detail || err.message }) })
      e = { status: 'loading', p }
      OR_OPTS.set(key, e)
    }
    if (e.status === 'loading') e.p.then(() => { if (alive) bump(n => n + 1) })
    return () => { alive = false }
  }, [key]) // eslint-disable-line react-hooks/exhaustive-deps
  return OR_OPTS.get(key) || { status: 'loading' }
}

// MSA Option Status with this option (f = the store figure: its stores); back = this page with the window open
function mosHref(batchId, o, f) {
  const u = new URL(window.location.href)
  u.searchParams.set('orm', o.MAJ_CAT)
  return `/reports/msa-option-status?run=${encodeURIComponent(batchId)}&o=${encodeURIComponent(`${o.MAJ_CAT}|${o.GEN_ART_NUMBER}|${o.CLR}`)}`
    + `${f ? `&f=${f}` : ''}&back=${encodeURIComponent(u.pathname + u.search)}`
}
function MosLink({ o, f, children }) {
  const ctx = useContext(WhyCtx)
  const href = mosHref(ctx.xs.batchId, o, f)
  return (
    <a href={href} onClick={(e) => { if (e.ctrlKey || e.metaKey || e.button === 1) return; e.preventDefault(); e.stopPropagation(); ctx.go(href) }}
       title="Open in MSA Option Status (its Back button returns here)"
       className="font-semibold text-indigo-700 underline decoration-dotted underline-offset-2 hover:decoration-solid">{children}</a>
  )
}

// SIZE CONT % LEFT of an option: hover = size by size (company plan, MSA at the run, used, left)
const SZ_STATE = (z) => (z[4] > 0 ? ['left', 'text-emerald-700']
  : z[2] > 0 ? ['gone (used this run)', 'text-red-600']
  : z[1] != null ? ['no stock at the run', 'text-amber-700'] : ['—', 'text-gray-400'])
function SzContCell({ o }) {
  const h = useHoverRect()
  if (o.SHARE == null) return '—'
  const rows = o.SZ_ROWS || []
  const planLeft = rows.filter(z => z[1] != null && z[4] > 0).reduce((t, z) => t + z[1], 0)
  const planAll = rows.filter(z => z[1] != null).reduce((t, z) => t + z[1], 0)
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close(true)} className="underline decoration-dotted underline-offset-2 decoration-gray-400 cursor-help">
      {(o.SHARE * 100).toFixed(1)}%
      {h.rect && rows.length > 0 && createPortal(
        <FloatCard at={{ x: h.rect.left, y: h.rect.bottom, top: h.rect.top }} width={460} className="p-2">
          <HoverTable
            title={`${o.GEN_ART_NUMBER} ${o.CLR} · sizes left ${o.SIZES_LEFT}/${o.SIZES} · size CONT % left ${(o.SHARE * 100).toFixed(1)}%`}
            head={['SIZE', 'PLAN CONT % (CO)', 'MSA AT RUN', 'USED', 'LEFT', '']}
            align={['left', 'right', 'right', 'right', 'right', 'left']}
            rows={rows.map(z => { const [t, c] = SZ_STATE(z); return [z[0], z[1] == null ? 'not planned' : `${Number(z[1]).toFixed(2)}%`, fmt(z[2]), fmt(z[3]), fmt(Math.max(z[4], 0)), <span className={c}>{t}</span>] })}
            foot={[['Sizes left', planAll ? `${planLeft.toFixed(2)}%` : '—', fmt(rows.reduce((t, z) => t + z[2], 0)), fmt(rows.reduce((t, z) => t + z[3], 0)), fmt(rows.reduce((t, z) => t + Math.max(z[4], 0), 0)), ''],
                   ['Plan (real sizes)', planAll ? `${planAll.toFixed(2)}%` : '—', '', '', '', '']]}
            note={`Size CONT % left = Σ plan CONT % of the sizes left ÷ Σ plan CONT % of every planned real size${planAll ? ` = ${planLeft.toFixed(2)} ÷ ${planAll.toFixed(2)}` : ''}. A / NA left = the whole option (100 %). Company plan (Master_CONT_SZ CO); a store with its own plan can judge apart.`} />
        </FloatCard>, document.body)}
    </span>
  )
}

const orCheckCell = (o) => (o.PASS
  ? <span className="text-emerald-700 font-semibold">{o.JUDGED ? 'Pass' : 'Pass · not judged'}</span>
  : <span className="text-red-600 font-semibold">Fail</span>)

// keys = 'GEN_ART|CLR' of the options to show (MSA REM OPTS · FITS STORE: the store's; user 2026-12-09: the two
// hovers match — the same card, its own options); label goes in the title
function OptRemCard({ mc, keys, label, rect, onEnter, onLeave, full, onClose }) {
  const ctx = useContext(WhyCtx)
  const batchId = ctx.xs.batchId
  const s = useOptRemOptions(batchId, mc)
  const [tab, setTab] = useState('ok')
  const w = Math.min(1060, window.innerWidth - 16)
  const shell = cardShell(full, full ? null : cardBox(rect, w, 420))
  const chk = ctx.optRem?.check
  const want = keys ? new Set(keys) : null
  const all = s.status === 'ready'
    ? s.data.items.filter(o => !want || want.has(`${o.GEN_ART_NUMBER}|${String(o.CLR || '').trim().toUpperCase()}`)) : []
  const ok = all.filter(o => o.PASS)
  const bad = all.filter(o => !o.PASS)
  const tot = (rows, k) => rows.reduce((t, o) => t + Number(o[k] || 0), 0)
  const m = want ? { OPTS: all.length, OPTS_OK: ok.length, LEFT_ALL: tot(all, 'LEFT_Q'), LEFT_OK: tot(ok, 'LEFT_Q'), CAN_COVER_OK: tot(ok, 'CAN_COVER') }
    : (ctx.optRem?.byMc?.[mc] || {})
  const shown = tab === 'ok' ? ok : tab === 'fail' ? bad : all
  const TOP = 40
  const q = (n) => (n > 0 ? kfmt(n) : '—')
  const link = (o, f, n) => (n > 0 ? <MosLink o={o} f={f}>{fmt(n)}</MosLink> : '—')
  const sumOs = (rows, k) => rows.reduce((t, o) => t + Number(o[`OS_${k}`] || 0), 0)
  const N = (k, l, extra = {}) => ({ k, l, num: true, ...extra })
  const cols = [
    { k: 'GEN_ART_NUMBER', l: 'GEN ART', cls: 'font-medium', render: o => <><MosLink o={o}>{o.GEN_ART_NUMBER}</MosLink><ArticleImageButton ga={o.GEN_ART_NUMBER} clr={o.CLR} /></> },
    { k: 'CLR', l: 'CLR' },
    N('LEFT_Q', 'MSA LEFT', { cls: 'font-semibold' }), N('MSA', 'MSA AT RUN'), N('USED', 'USED THIS RUN'),
    { k: 'SIZES_LEFT', l: 'SIZES LEFT', num: true, render: o => `${o.SIZES_LEFT}/${o.SIZES}`, total: false },
    { k: 'SHARE', l: 'SIZE CONT % LEFT', num: true, total: false, render: o => <SzContCell o={o} />,
      tip: 'Company plan CONT % of the sizes left ÷ every planned real size. Hover: size by size.' },
    { k: 'PASS', l: 'TBL CHECK', sortVal: o => (o.PASS ? (o.JUDGED ? 2 : 1) : 0), render: orCheckCell },
    { k: 'SZ_GONE', l: 'SIZES GONE', cls: 'text-gray-500' },
    N('STORES', 'STORES', { render: o => link(o, 'STORES', o.STORES) }),
    ...OR_STATUS.slice(0, 6).map(([k]) => N(`OS_${k}`, k, { render: o => link(o, `OS_${k}`, o[`OS_${k}`]) })),
    N('AVG_MBQ', 'AVG MBQ', { total: false, render: o => (o.AVG_MBQ == null ? '—' : Number(o.AVG_MBQ).toFixed(1)) }),
    N('CAN_COVER', 'CAN COVER', { cls: 'font-semibold', tip: 'FLOOR(MSA left ÷ the option\'s average OPT_MBQ at its stores): stores its stock left could fill to one option MBQ.' }),
  ]
  return (
    <div onMouseEnter={full ? undefined : onEnter} onMouseLeave={full ? undefined : () => onLeave()} onClick={(e) => e.stopPropagation()}
         className={shell.className} style={shell.style}>
      <div className="pb-1 shrink-0 flex items-start gap-2">
        <div className="min-w-0">
          <div className="font-semibold text-gray-800">{mc}{label ? ` · ${label}` : ''} · {fmt(m.OPTS_OK)} of {fmt(m.OPTS)} options with MSA left pass the TBL size check</div>
          <div className="mt-0.5">Check: {orCheckText(chk)} (the run&apos;s own) · MSA left {kfmt(m.LEFT_ALL)} · in the passing options <span className="font-mono font-semibold text-emerald-700">{kfmt(m.LEFT_OK)}</span> · they could cover <span className="font-mono font-semibold text-gray-900">{fmt(m.CAN_COVER_OK)}</span> store × option at one option MBQ</div>
        </div>
        <CardFullBtn full={full} onClose={onClose} onExpand={() => { onLeave?.(true); ctx.openFull({ kind: 'optrem', mc, keys, label }) }} />
      </div>
      <div className={`overflow-auto ${full ? 'flex-1 min-h-0 p-2' : ''}`}>
        {s.status === 'loading' ? (
          <div className="px-3 py-2 flex items-center gap-1.5 text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />Reading the options…</div>
        ) : s.status === 'error' ? <div className="px-3 py-2 text-red-600">Not available: {s.error}</div> : (
          <>
            {full ? (
              <div className="px-1 pt-1">
                <div className="px-2 py-1 font-semibold text-gray-800">Stores by OPT_STATUS after the run (store × option, stores with a display)</div>
                <ReviewTable key={`orm-os|${batchId}|${mc}|${label || ''}`} tableId="msa-rem-opts-status"
                             rows={OR_STATUS.filter(([k]) => sumOs(all, k) > 0).map(([k, l]) => ({ OS: k, LABEL: l, OK: sumOs(ok, k), BAD: sumOs(bad, k), ALL: sumOs(all, k) }))}
                             columns={[{ k: 'LABEL', l: 'OPT_STATUS' }, { k: 'OK', l: `PASSING (${fmt(ok.length)})`, num: true },
                                       { k: 'BAD', l: `NOT PASSING (${fmt(bad.length)})`, num: true }, { k: 'ALL', l: `ALL (${fmt(all.length)})`, num: true }]}
                             rowKey={x => x.OS} totals={() => 'Total'} maxHeight="30vh" csvName={`msa_rem_opts_status_${batchId}_${mc}`} />
              </div>
            ) : (
            <div className="px-3 pt-2">
                <HoverTable
                  title="Stores by OPT_STATUS after the run (store × option, stores with a display)"
                  head={['OPT_STATUS', `PASSING (${fmt(ok.length)})`, `NOT PASSING (${fmt(bad.length)})`, `ALL (${fmt(all.length)})`]}
                  align={['left', 'right', 'right', 'right']}
                  rows={OR_STATUS.filter(([k]) => sumOs(all, k) > 0).map(([k, l]) => [l, q(sumOs(ok, k)), q(sumOs(bad, k)), q(sumOs(all, k))])}
                  foot={['Total', q(ok.reduce((t, o) => t + o.STORES, 0)), q(bad.reduce((t, o) => t + o.STORES, 0)), q(all.reduce((t, o) => t + o.STORES, 0))]} />
              </div>
            )}
            <div className="px-3 pt-2 flex items-center gap-2">
              <span className="font-semibold text-gray-800">Options</span>
              <div className="inline-flex rounded-md border border-gray-300 overflow-hidden">
                {[['ok', `Passing ${ok.length}`], ['fail', `Not passing ${bad.length}`], ['all', `All ${all.length}`]].map(([v, l]) => (
                  <button key={v} onClick={() => setTab(v)}
                          className={`px-2 py-0.5 ${tab === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>{l}</button>
                ))}
              </div>
              <span className="text-[10px] text-gray-400">a store count opens the option in MSA Option Status (its Back returns here) · hover SIZE CONT % for its sizes</span>
            </div>
            {full ? (
              <div className="px-1 pt-1">
                <ReviewTable key={`orm|${batchId}|${mc}|${tab}|${label || ''}`} tableId="msa-rem-opts" rows={shown} columns={cols}
                             rowKey={o => `${o.GEN_ART_NUMBER}|${o.CLR}`} defaultSort={{ k: 'LEFT_Q', dir: 'desc' }}
                             csvName={`msa_rem_opts_${batchId}_${mc}`} unit="options" totals={n => `Total · ${n} options`}
                             maxHeight="calc(100vh - 360px)" emptyText="No options" />
              </div>
            ) : (
              <>
                <table data-hn-skip="" className={`${HT.table} mt-1`}>
                  <thead className="sticky top-0 uppercase">
                    <tr>
                      <th className={`${HT_TH} text-left`}>Gen art</th><th className={`${HT_TH} text-left`}>Clr</th>
                      <th className={`${HT_TH} text-right`}>MSA left</th><th className={`${HT_TH} text-right`}>Sizes left</th>
                      <th className={`${HT_TH} text-right`} title="Company plan CONT % of the sizes left — hover a figure for its sizes">Size CONT % left</th>
                      <th className={`${HT_TH} text-left`}>TBL check</th><th className={`${HT_TH} text-left`}>Sizes gone</th>
                      <th className={`${HT_TH} text-right`}>Stores</th>
                      {OR_STATUS.slice(0, 6).map(([k]) => <th key={k} className={`${HT_TH} text-right`}>{k}</th>)}
                      <th className={`${HT_TH} text-right`} title="Average OPT_MBQ of the option at its stores">Avg MBQ</th>
                      <th className={`${HT_TH} text-right`} title="FLOOR(MSA left ÷ avg MBQ): stores the stock left could fill to one option MBQ">Can cover</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.slice(0, TOP).map(o => (
                      <tr key={`${o.GEN_ART_NUMBER}|${o.CLR}`} className="border-t border-gray-100 text-gray-800">
                        <td className={`${HT_TD} font-medium`}><MosLink o={o}>{o.GEN_ART_NUMBER}</MosLink></td>
                        <td className={HT_TD}>{o.CLR}</td>
                        <td className={`${HT_NUM} font-semibold`}>{kfmt(o.LEFT_Q)}</td>
                        <td className={HT_NUM}>{o.SIZES_LEFT}/{o.SIZES}</td>
                        <td className={HT_NUM}><SzContCell o={o} /></td>
                        <td className={HT_TD}>{orCheckCell(o)}</td>
                        <td className={`${HT_TD} text-gray-500 max-w-[160px] truncate`} title={o.SZ_GONE || ''}>{o.SZ_GONE || '—'}</td>
                        <td className={HT_NUM}>{link(o, 'STORES', o.STORES)}</td>
                        {OR_STATUS.slice(0, 6).map(([k]) => <td key={k} className={HT_NUM}>{link(o, `OS_${k}`, o[`OS_${k}`])}</td>)}
                        <td className={HT_NUM}>{o.AVG_MBQ == null ? '—' : Number(o.AVG_MBQ).toFixed(1)}</td>
                        <td className={`${HT_NUM} font-semibold`}>{o.CAN_COVER > 0 ? fmt(o.CAN_COVER) : '—'}</td>
                      </tr>
                    ))}
                    {shown.length > 0 && (
                      <tr className="bg-gray-50 font-semibold text-gray-800">
                        <td className={HT_TD} colSpan={2}>Total · {fmt(shown.length)} options</td>
                        <td className={HT_NUM}>{kfmt(shown.reduce((t, o) => t + o.LEFT_Q, 0))}</td>
                        <td className={HT_TD} colSpan={4}></td>
                        <td className={HT_NUM}>{fmt(shown.reduce((t, o) => t + o.STORES, 0))}</td>
                        {OR_STATUS.slice(0, 6).map(([k]) => <td key={k} className={HT_NUM}>{fmt(sumOs(shown, k))}</td>)}
                        <td className={HT_TD}></td>
                        <td className={HT_NUM}>{fmt(shown.reduce((t, o) => t + (o.CAN_COVER || 0), 0))}</td>
                      </tr>
                    )}
                  </tbody>
                </table>
                {shown.length > TOP && <div className="px-3 py-1 text-[10px] text-gray-500">Top {TOP} of {fmt(shown.length)} by MSA left — Full screen shows every option.</div>}
              </>
            )}
          </>
        )}
      </div>
      <div className="pt-1 text-[10px] text-gray-400 shrink-0">
        An option counts when its MSA left (MSA at the run − pool used, every RDC) is ≥ 1; a size is left when its own left is above 0. The TBL check is the run&apos;s on what is left — {orCheckText(chk)}; the allocator uses each store&apos;s own size plan where it has one, so a store can judge apart. Not judged = passes: an A / NA article left, no company plan, SZ_APPLICABLE N. Stores = the option&apos;s listing rows at stores with a display, by OPT_STATUS after the run (UNQ = new option the run did not allocate). Can cover = FLOOR(MSA left ÷ the option&apos;s average OPT_MBQ).
      </div>
    </div>
  )
}

// a group / total row: its MAJ_CATs with the most options left that pass
function OptRemGroupTable({ r }) {
  const all = leafRows(r)
  const leaves = all.filter(x => Number(x.REM_OPTS) > 0).sort((a, b) => b.REM_OPTS_OK - a.REM_OPTS_OK || b.REM_OPTS - a.REM_OPTS)
  const top = leaves.slice(0, 15)
  const sum = (c) => all.reduce((t, x) => t + Number(x[c] || 0), 0)
  return (
    <HoverTable
      title={`${r.MAJ_CAT || 'All'} · ${fmt(sum('REM_OPTS_OK'))} of ${fmt(sum('REM_OPTS'))} options with MSA left pass the TBL size check`}
      head={['MAJ_CAT', 'PASS / OPTIONS', 'MSA LEFT', 'IN PASSING', 'CAN COVER']}
      align={['left', 'right', 'right', 'right', 'right']}
      rows={top.map(x => [x.MAJ_CAT, `${fmt(x.REM_OPTS_OK)}/${fmt(x.REM_OPTS)}`, kfmt(x.MSA_REM), kfmt(x.REM_LEFT_OK), fmt(x.REM_COVER_OK)])}
      foot={['Total', `${fmt(sum('REM_OPTS_OK'))}/${fmt(sum('REM_OPTS'))}`, kfmt(sum('MSA_REM')), kfmt(sum('REM_LEFT_OK')), fmt(sum('REM_COVER_OK'))]}
      note={`${leaves.length > top.length ? `Top ${top.length} of ${leaves.length}. ` : ''}Hover a MAJ_CAT's figure for its options.`} />
  )
}

// MSA REM OPTS · FITS STORE of a store (Stores tab): the same card as MSA REM OPTS, over the options that fit the store
function FitsOptsCell({ r, mc }) {
  const h = useHoverRect()
  const o = r
  if (o.ST_OPTS_LEFT === undefined) return <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" />
  if (o.ST_OPTS_LEFT == null) return '—'
  if (!(o.ST_OPTS_LEFT > 0) || !mc) return remOptsTxt(o, 'ST_OPTS_OK', 'ST_OPTS_LEFT')   // a 0 has no hover
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close()} className="underline decoration-dotted underline-offset-2 decoration-amber-500 cursor-help whitespace-nowrap">
      {remOptsTxt(o, 'ST_OPTS_OK', 'ST_OPTS_LEFT')}
      {h.rect && createPortal(<OptRemCard mc={mc} keys={o.ST_REM_KEYS || []} label={`fits ${o.WERKS}`} rect={h.rect} onEnter={h.keep} onLeave={h.close} />,
        document.body)}
    </span>
  )
}

function OptRemCell({ r }) {
  const ctx = useContext(WhyCtx)
  const h = useHoverRect()
  if (ctx && ctx.optRem.status !== 'ready' && r.REM_OPTS === undefined)
    return ctx.optRem.status === 'error' ? <span className="text-gray-300" title={`Not available: ${ctx.optRem.error}`}>—</span>
      : <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" />
  const n = Number(r.REM_OPTS || 0)
  const ok = Number(r.REM_OPTS_OK || 0)
  if (!ctx || !(n > 0)) return '0'                             // a 0 has no hover
  const txt = <><span className={ok > 0 ? 'text-emerald-700 font-semibold' : 'text-red-600 font-semibold'}>{fmt(ok)}</span><span className="text-gray-400">/{fmt(n)}</span></>
  return (
    <span onMouseEnter={h.enter} onMouseLeave={() => h.close()} className="underline decoration-dotted underline-offset-2 decoration-amber-500 cursor-help whitespace-nowrap">
      {txt}
      {h.rect && createPortal(!r._group
        ? <OptRemCard mc={r.MAJ_CAT} rect={h.rect} onEnter={h.keep} onLeave={h.close} />
        : <FloatCard at={{ x: h.rect.left, y: h.rect.bottom, top: h.rect.top }} width={520} className="p-2"><OptRemGroupTable r={r} /></FloatCard>,
      document.body)}
    </span>
  )
}

// the full-screen window of a hover card (ctx.openFull)
function FullCardHost({ fc, onClose }) {
  return (
    <FullPanel onClose={onClose}>
      {fc.kind === 'optrem' && <OptRemCard mc={fc.mc} keys={fc.keys} label={fc.label} full onClose={onClose} />}
      {fc.kind === 'xssplit' && <XsSplitCard mc={fc.mc} werks={fc.werks} focus={fc.focus} basis={fc.basis} full onClose={onClose} />}
      {fc.kind === 'storegrid' && <StoreGridCard mc={fc.mc} werks={fc.werks} rem={fc.rem} full onClose={onClose} />}
    </FullPanel>
  )
}

export default function MsaAllocReviewPage() {
  useGlobalDisplay()   // redraw when Display › Numbers changes for all tables (kfmt reads it)
  // Settings → Roles › Reports › MSA vs Alloc Review — backend msa_alloc_review.py checks the same
  const can = useAuthStore(s => s.can)
  const acc = { run: can(MSA_REVIEW_PAGE, 'RUN'), export: can(MSA_REVIEW_PAGE, 'EXPORT') }
  const [sp, setSp] = useSearchParams()
  const navigate = useNavigate()
  // opened from Reports › Grid Hierarchy or UPC Store Tracking: where to go back to (only those pages)
  const [backTo] = useState(() => {
    const b = sp.get('back') || ''
    return BACK_PAGES.some(([p]) => b.startsWith(p)) ? b : ''
  })
  const backName = (BACK_PAGES.find(([p]) => backTo.startsWith(p)) || [])[1] || ''
  const [batches, setBatches] = useState([])
  const [batchId, setBatchId] = useState(sp.get('batch') || '')
  const [grids, setGrids] = useState([{ grid: 'MJ', attr: null }])
  const [level, setLevel] = useState(sp.get('level') || 'national')

  const [nat, setNat] = useState(null)          // {build, items, totals}
  const [loading, setLoading] = useState(false)
  const [includeZero, setIncludeZero] = useState(false)
  const [scope, setScope] = useState({ seg: '', div: '', sub_div: '', q: '' })
  const [focus, setFocus] = useState('')        // KPI card
  const [bucket, setBucket] = useState('')      // PARAMETER bucket
  const [tview, setTview] = useState(sp.get('tv') === 'tree' ? 'tree' : 'drill')   // national table view (drill-through by default)
  const [drillMc, setDrillMc] = useState(false)   // drill-through: skip to the MAJ_CATs of the current scope
  // PARAMETER chart: National or Segment-wise, and its own SEG / DIV (not the table's)
  const [chartSel, setChartSel] = useState({ mode: sp.get('cm') === 'seg' ? 'seg' : 'national', seg: sp.get('cseg') || '', div: sp.get('cdiv') || '' })
  const [sort, setSort] = useState({ k: 'MSA_QTY', dir: 'desc' })

  // MAJ_CAT detail: tab 'STORES' or a grid; gv = picked value of that grid; st = store
  const [mc, setMc] = useState(sp.get('mc') || '')
  const [tab, setTab] = useState(sp.get('tab') || 'STORES')
  const [gv, setGv] = useState(sp.get('gv'))
  const [st, setSt] = useState(sp.get('st') || '')
  // store drill (user 2026-11-27: "if click on store after clicking of particular maj_cat than same pattern just like
  // maj_cat click and open each grid"): stab = 'OPTIONS' or a grid of the MAJ_CAT; sgv = the value picked there
  // (a link from before, ?tab=<grid>&gv=<value>&st=<store>, still opens that value's options)
  const oldLink = !sp.get('stab') && !!sp.get('st') && !!sp.get('tab') && sp.get('tab') !== 'STORES' && !NAT_TABS[sp.get('tab')] && sp.get('gv') != null
  const [sTab, setSTab] = useState(sp.get('stab') || (oldLink ? sp.get('tab') : 'OPTIONS'))
  const [sGv, setSGv] = useState(sp.get('sgv') ?? (oldLink ? sp.get('gv') : null))
  // the store's option opened size by size: 'GEN_ART|CLR' (user 2026-11-27: "store opt to var/size in that opt")
  const [sOpt, setSOpt] = useState(sp.get('sopt') || '')
  // module full screen (user 2026-11-27: "i want to all tables based on module and that module open in full
  // screen"): the MAJ_CAT table, its drill and the store drill together; every GhTable's Full screen inside takes it
  const [modFull, setModFull] = useState(sp.get('fs') === '1')
  const modRef = useRef(null)
  // ?only=1 (UPC Store Tracking's MAJ_CAT link): the Stores list shows only the store asked for
  const [onlyStore, setOnlyStore] = useState(sp.get('only') === '1' && !!sp.get('st'))
  useEffect(() => { if (!st) setOnlyStore(false) }, [st])
  // ?sf= a store count clicked in the MAJ_CAT table: the Stores tab shows only those stores (storeSetOf)
  const [storeSet, setStoreSet] = useState(sp.get('sf') || '')
  const [planSplit, setPlanSplit] = useState({ status: 'idle', byMc: {} })   // GET /plan-stores, once per batch
  // live GRT stock + open pending per MAJ_CAT (GET /grt-pend), read after the table so it shows at once
  const [grtPend, setGrtPend] = useState({ byMc: {}, live: {} })
  const planAsked = useRef('')
  const [overPlan, setOverPlan] = useState({})         // MAJ_CAT|store → shipped over 100 % of plan by grid (GET /size-fit/over-plan)
  const overAsked = useRef({})
  const [overMc, setOverMc] = useState({ status: 'idle', byMc: {} })   // every MAJ_CAT's OVER 100% (GET /over-sizes), once per batch
  // Excess at stores (GET /excess): X days (display + X days of sale), the Excess / GRT view's options and the
  // MAJ_CAT picked there; excessMc = every MAJ_CAT's stores over 100% / over display + X for the MAJ_CAT table
  const [xDays, setXDays] = useState(() => { const v = Number(sp.get('xd')); return Number.isFinite(v) && sp.get('xd') !== null && v >= 0 && v <= 365 ? v : X_DAYS_DEFAULT })
  const [excessOpts, setExcessOpts] = useState(() => ({ report: sp.get('xr') === 'grid' ? 'grid' : 'mj', basis: sp.get('xb') === 'cap' ? 'cap' : 'x', active: sp.get('xa') !== '0' }))
  const [excessSel, setExcessSel] = useState(() => (sp.get('xmc') ? { mc: sp.get('xmc'), grid: sp.get('xg') || null, gv: sp.get('xv') ?? null, only: sp.get('xo') ?? 'ret', band: sp.get('xbd') || null } : null))
  const [excessMc, setExcessMc] = useState({ status: 'idle', byMc: {} })
  // options with MSA left after the run and how many pass the run's TBL size check (GET /opt-rem), once per batch
  const [optRem, setOptRem] = useState({ status: 'idle', byMc: {}, check: null })
  // every MAJ_CAT × RDC: MSA at the run / used / left and the live GRT stock + pending (GET /rdc-split), once per batch
  const [rdcSplit, setRdcSplit] = useState({ status: 'idle', byMc: {} })
  // a hover card opened full screen (ctx.openFull); ?orm=<MAJ_CAT> = MSA REM OPTS of that MAJ_CAT (MSA Option
  // Status's Back returns to it)
  const [fullCard, setFullCard] = useState(() => (sp.get('orm') ? { kind: 'optrem', mc: sp.get('orm') } : null))
  const closeFull = useCallback(() => setFullCard(null), [])
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [stores, setStores] = useState(null)
  const [storesLoading, setStoresLoading] = useState(false)
  const [opts, setOpts] = useState(null)              // the store's MSA options, all RDCs (GET /size-fit/store-msa-options)
  const [optsLoading, setOptsLoading] = useState(false)
  const [natOpt, setNatOpt] = useState({})            // batch|MAJ_CAT → { status, data } (GET /size-fit/national)
  const [needOnly, setNeedOnly] = useState(true)      // store options: only OPT_REQ > 0
  const [leftOnly, setLeftOnly] = useState(true)      // store options: only MSA LEFT > 0
  const [storeGrids, setStoreGrids] = useState({})    // MAJ_CAT|store → its need left by grid (GET /size-fit/store-grids)
  const storeGridsAsked = useRef({})

  // Store view
  const [svGrid, setSvGrid] = useState(sp.get('grid') || 'MJ')
  const [storeList, setStoreList] = useState([])
  const [werks, setWerks] = useState(sp.get('werks') || '')
  // store view (MJ): also the MAJ_CATs with no need and no shipment whose stock is above 100% of plan (the excess)
  const [svOver, setSvOver] = useState(sp.get('sx') !== '0')
  const [storeRows, setStoreRows] = useState(null)
  const [storeRowsLoading, setStoreRowsLoading] = useState(false)
  // Why MSA was left: MJ reasons of the batch, grid reasons per MAJ_CAT, the open analysis
  const [whyMJ, setWhyMJ] = useState({ status: 'idle', byMc: {} })
  const [whyGrid, setWhyGrid] = useState({})
  const whyGridAsked = useRef({})
  const [whyStack, setWhyStack] = useState([])
  const [room, setRoom] = useState({})          // MAJ_CAT → every grid of it (GET /majcat)
  const [fitMc, setFitMc] = useState({})        // MAJ_CAT → size-level fit (GET /size-fit)
  const fitAsked = useRef({})
  const roomAsked = useRef({})
  const roomBatch = useRef('')
  // Opening stock by SLOC: MJ national of the batch, other scopes on demand, the open analysis
  const [slocMJ, setSlocMJ] = useState({ status: 'idle', byMc: {} })
  const [slocScoped, setSlocScoped] = useState({})
  const slocAsked = useRef({})
  const [stockScopeOpen, setStockScopeOpen] = useState(null)
  const pollRef = useRef(null)
  const detailRef = useRef(null)
  const optRef = useRef(null)

  const batch = batches.find(b => b.BATCH_ID === batchId)
  const lastReady = batches.find(isReadySession)
  // An approved run newer than the last ready one whose review isn't done yet
  const newerBuilding = lastReady
    ? batches.slice(0, batches.indexOf(lastReady)).find(b => b.SNAPSHOT === 'HISTORY' && b.BUILD_STATUS !== 'DONE')
    : null
  const build = nat?.build
  const growth = Math.round(build?.GROWTH_PCT || batch?.GROWTH_PCT || 100)
  const tips = useMemo(() => makeTips(growth, grtPend.live), [growth, grtPend.live])
  const isNatTab = !!NAT_TABS[tab]                   // Options / Sizes of the MAJ_CAT
  const isGridTab = tab !== 'STORES' && !isNatTab
  const storesGrid = isGridTab ? tab : 'MJ'
  const storesReady = !!mc && (tab === 'STORES' || (isGridTab && gv != null))
  const natKey = `${batchId}|${mc}`

  // URL sync
  useEffect(() => {
    const p = {}
    if (batchId) p.batch = batchId
    if (level !== 'national') p.level = level
    if (level === 'national' && tview === 'tree') p.tv = 'tree'
    if (level === 'national') {
      if (chartSel.mode === 'seg') p.cm = 'seg'
      if (chartSel.seg) p.cseg = chartSel.seg
      if (chartSel.div) p.cdiv = chartSel.div
    }
    if (level === 'national' && mc) {
      p.mc = mc
      if (tab !== 'STORES') { p.tab = tab; if (gv != null) p.gv = gv }
      if (st) p.st = st
      if (st && onlyStore) p.only = '1'
      if (st && sTab !== 'OPTIONS') { p.stab = sTab; if (sGv != null) p.sgv = sGv }
      if (st && sOpt) p.sopt = sOpt
      if (tab === 'STORES' && storeSet) p.sf = storeSet
    }
    if (level === 'national' && modFull) p.fs = '1'
    if (level === 'store') { if (svGrid !== 'MJ') p.grid = svGrid; if (werks) p.werks = werks; if (!svOver) p.sx = '0' }
    if (xDays !== X_DAYS_DEFAULT) p.xd = String(xDays)
    if (level === 'excess') {
      if (excessOpts.report === 'grid') p.xr = 'grid'
      if (excessOpts.basis === 'cap') p.xb = 'cap'
      if (!excessOpts.active) p.xa = '0'
      if (excessSel?.mc) {
        p.xmc = excessSel.mc
        if (excessSel.grid) { p.xg = excessSel.grid; p.xv = excessSel.gv ?? '' }
        if (excessSel.only !== 'ret') p.xo = excessSel.only || ''
        if (excessSel.band) p.xbd = excessSel.band
      }
    }
    if (backTo) p.back = backTo
    if (fullCard?.kind === 'optrem' && fullCard.mc) p.orm = fullCard.mc
    setSp(p, { replace: true })
  }, [batchId, level, tview, chartSel, mc, tab, gv, st, onlyStore, storeSet, svGrid, werks, setSp, backTo, xDays, excessOpts, excessSel, svOver, fullCard,
      sTab, sGv, modFull, sOpt])

  // Batches
  const loadBatches = useCallback(async () => {
    try {
      const r = await msaAllocReviewAPI.batches({ limit: 5 })   // the last 5 runs only
      const items = r.data?.data?.items || []
      setBatches(items)
      // Default = the last session: the newest approved run whose review is ready.
      // A newer approve still building doesn't replace it until it is ready.
      setBatchId(cur => cur || (items.find(isReadySession) || items.find(b => b.SNAPSHOT !== 'NONE') || items[0])?.BATCH_ID || '')
    } catch (e) {
      toast.error('Could not load batches')
    }
  }, [])
  useEffect(() => { loadBatches() }, [loadBatches])

  // Grids of the batch (store view selector)
  useEffect(() => {
    if (!batchId) return
    msaAllocReviewAPI.grids({ batch_id: batchId })
      .then(r => {
        const g = r.data?.data?.items || []
        if (g.length) {
          setGrids(g)
          if (!g.some(x => x.grid === svGrid)) setSvGrid('MJ')
        }
      })
      .catch(() => {})
  }, [batchId]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setGrtPend({ byMc: {}, live: {} })
    if (!batchId || nat?.build?.STATUS !== 'DONE' || nat?.build?.BATCH_ID !== batchId) return
    let alive = true
    msaAllocReviewAPI.grtPend({ batch_id: batchId })
      .then(r => {
        if (!alive) return
        const d = r.data?.data || {}
        setGrtPend({ byMc: Object.fromEntries((d.items || []).map(x => [x.MAJ_CAT, x])), live: d.live || {} })
      })
      .catch(() => {})                      // the columns stay empty (—)
    return () => { alive = false }
  }, [batchId, nat?.build?.STATUS, nat?.build?.BATCH_ID])

  // National MJ rows — the tree
  const loadNational = useCallback(async () => {
    if (!batchId) return
    setLoading(true)
    try {
      const r = await msaAllocReviewAPI.national({ batch_id: batchId, grid: 'MJ', include_zero: includeZero })
      setNat(r.data?.data || null)
    } catch (e) {
      toast.error('Could not load the report')
      setNat(null)
    } finally {
      setLoading(false)
    }
  }, [batchId, includeZero])
  useEffect(() => { loadNational() }, [loadNational])

  // Generate a batch that has no review (approved runs get theirs on approve)
  const [starting, setStarting] = useState(false)
  const generate = useCallback(async () => {
    const bid = batchId
    setStarting(true)
    try {
      const r = await msaAllocReviewAPI.build(bid)
      toast.success(r.data?.message || 'Generating the review')
      setNat(n => n ? { ...n, build: { ...(n.build || {}), BATCH_ID: bid, STATUS: 'RUNNING', STEP: 'starting', ERROR_MSG: null } } : n)
      loadBatches()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not start generating the review')
      loadNational()
    } finally {
      setStarting(false)
    }
  }, [batchId, loadBatches, loadNational])

  // Pre-build of the review parts (Business Rule RPT_REVIEW_PREBUILD, 2026-12-14): it waits while a listing
  // runs and can be stopped from here. Read every 30 s while one is active, else every 2 min.
  const [prebuilds, setPrebuilds] = useState([])
  const [pbStopping, setPbStopping] = useState(false)
  const loadPrebuild = useCallback(() => msaAllocReviewAPI.prebuild()
    .then(r => setPrebuilds((r.data?.data?.items || []).filter(x => PB_ACTIVE.includes(x.STATUS))))
    .catch(() => {}), [])
  useEffect(() => {
    loadPrebuild()
    const t = setInterval(loadPrebuild, prebuilds.length ? 30000 : 120000)
    return () => clearInterval(t)
  }, [loadPrebuild, prebuilds.length])
  const stopPrebuild = useCallback(async (pb) => {
    if (!await confirmDialog({
      tone: 'warn', title: `Stop the pre-build of ${pb.BATCH_ID}?`,
      body: 'It stops before its next part (a MAJ_CAT part running now finishes first, about a minute). The parts not built are worked out when a reviewer first opens them, as without the pre-build. The backend keeps running.',
      confirmLabel: 'Stop pre-build' })) return
    setPbStopping(true)
    try {
      const r = await msaAllocReviewAPI.prebuildStop(pb.BATCH_ID)
      toast.success(r.data?.message || 'Stopping the pre-build')
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not stop the pre-build')
    } finally {
      setPbStopping(false)
      loadPrebuild()
    }
  }, [loadPrebuild])

  // Why MSA was left — MJ reasons of the whole batch (worked out on first request
  // when the build predates them, ~30–80 s; stored after that).
  useEffect(() => {
    whyGridAsked.current = {}
    setWhyGrid({})
    setWhyStack([])
    roomAsked.current = {}
    roomBatch.current = batchId
    setRoom({})
    fitAsked.current = {}
    setFitMc({})
    storeGridsAsked.current = {}
    setStoreGrids({})
    planAsked.current = ''
    setPlanSplit({ status: 'idle', byMc: {} })
    overAsked.current = {}
    setOverPlan({})
    setOverMc({ status: 'idle', byMc: {} })
    if (!batchId || build?.STATUS !== 'DONE') { setWhyMJ({ status: 'idle', byMc: {} }); return }
    // OVER 100% of every MAJ_CAT, bottom-up (a read of the run's allocation rows, ~5 s once per batch)
    setOverMc({ status: 'loading', byMc: {} })
    msaAllocReviewAPI.overSizes({ batch_id: batchId })
      .then(r => { if (roomBatch.current === batchId) setOverMc({ status: 'ready', byMc: Object.fromEntries((r.data?.data?.items || []).map(x => [x.MAJ_CAT, x])) }) })
      .catch(e => { if (roomBatch.current === batchId) setOverMc({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message }) })
    let alive = true
    setWhyMJ({ status: 'loading', byMc: {} })
    msaAllocReviewAPI.why({ batch_id: batchId })
      .then(r => {
        if (!alive) return
        const byMc = {}
        ;(r.data?.data?.items || []).forEach(x => { (byMc[x.MAJ_CAT] || (byMc[x.MAJ_CAT] = [])).push(x) })
        setWhyMJ({ status: 'ready', byMc })
      })
      .catch(e => { if (alive) setWhyMJ({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS])
  // Opening stock by SLOC — MJ national of the batch (a build step; worked out
  // on first request for older builds, ~20 s).
  useEffect(() => {
    slocAsked.current = {}
    setSlocScoped({})
    setStockScopeOpen(null)
    if (!batchId || build?.STATUS !== 'DONE') { setSlocMJ({ status: 'idle', byMc: {} }); return }
    let alive = true
    setSlocMJ({ status: 'loading', byMc: {} })
    msaAllocReviewAPI.sloc({ batch_id: batchId })
      .then(r => {
        if (!alive) return
        const byMc = {}
        ;(r.data?.data?.items || []).forEach(x => { (byMc[x.MAJ_CAT] || (byMc[x.MAJ_CAT] = [])).push(x) })
        setSlocMJ({ status: 'ready', byMc })
      })
      .catch(e => { if (alive) setSlocMJ({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS])
  const ensureSloc = useCallback((grid, { mc: mcName, werks: w } = {}) => {
    const key = w ? `${grid}|w:${w}` : `${grid}|mc:${mcName}`
    if (slocAsked.current[key]) return
    slocAsked.current[key] = true
    setSlocScoped(m => ({ ...m, [key]: { status: 'loading' } }))
    msaAllocReviewAPI.sloc({ batch_id: batchId, grid, ...(w ? { werks: w } : { maj_cat: mcName }) })
      .then(r => setSlocScoped(m => ({ ...m, [key]: { status: 'ready', rows: r.data?.data?.items || [] } })))
      .catch(e => {
        slocAsked.current[key] = false
        setSlocScoped(m => ({ ...m, [key]: { status: 'error', error: e.response?.data?.detail || e.message } }))
      })
  }, [batchId])
  const storeNames = useMemo(() => Object.fromEntries(storeList.map(x => [x.WERKS, x.ST_NAME || ''])), [storeList])

  const ensureWhyGrid = useCallback((grid, leaves) => {
    ;[...new Set(leaves.map(l => l.MAJ_CAT))].forEach(mcName => {
      const key = `${grid}|${mcName}`
      if (whyGridAsked.current[key]) return
      whyGridAsked.current[key] = true
      setWhyGrid(g => ({ ...g, [key]: { status: 'loading' } }))
      msaAllocReviewAPI.why({ batch_id: batchId, grid, maj_cat: mcName })
        .then(r => setWhyGrid(g => ({ ...g, [key]: { status: 'ready', rows: r.data?.data?.items || [] } })))
        .catch(e => {
          whyGridAsked.current[key] = false
          setWhyGrid(g => ({ ...g, [key]: { status: 'error', error: e.response?.data?.detail || e.message } }))
        })
    })
  }, [batchId])
  // Every grid of a MAJ_CAT, for "which grid holds the stock" — once per
  // MAJ_CAT, re-read while the batch's one-off MJ split is still being worked out.
  const ensureRoom = useCallback((mcName) => {
    if (!mcName || roomAsked.current[mcName]) return
    roomAsked.current[mcName] = true
    const bid = batchId
    setRoom(m => ({ ...m, [mcName]: { status: 'loading' } }))
    const load = (tries) => msaAllocReviewAPI.majcat({ batch_id: bid, maj_cat: mcName })
      .then(r => {
        if (roomBatch.current !== bid) return
        const d = r.data?.data || { grids: [] }
        setRoom(m => ({ ...m, [mcName]: { status: 'ready', data: d } }))
        if (d.mj_split_ready === false && tries < 12) setTimeout(() => load(tries + 1), 15000)
      })
      .catch(e => {
        if (roomBatch.current !== bid) return
        roomAsked.current[mcName] = false
        setRoom(m => ({ ...m, [mcName]: { status: 'error', error: e.response?.data?.detail || e.message } }))
      })
    load(0)
  }, [batchId])
  // Stock left matched to the stores' size needs, per MAJ_CAT (one listing scan).
  // One grid at a time: could still go is capped by each store's need left in
  // that grid's value (MJ: the MAJ_CAT), so every grid has its own figures.
  const ensureFit = useCallback((mcName, grid = 'MJ') => {
    const k = `${mcName}|${grid}`
    if (!mcName || fitAsked.current[k]) return
    fitAsked.current[k] = true
    const bid = batchId
    setFitMc(m => ({ ...m, [k]: { status: 'loading' } }))
    msaAllocReviewAPI.sizeFit({ batch_id: bid, maj_cat: mcName, grid })
      .then(r => { if (roomBatch.current === bid) setFitMc(m => ({ ...m, [k]: { status: 'ready', data: r.data?.data || { grids: {} } } })) })
      .catch(e => {
        if (roomBatch.current !== bid) return
        fitAsked.current[k] = false
        setFitMc(m => ({ ...m, [k]: { status: 'error', error: e.response?.data?.detail || e.message } }))
      })
  }, [batchId])
  // A store's need left by grid, for the MJ_REQ_REM hover of the Stores tab.
  const ensureStoreGrids = useCallback((mcName, w) => {
    const k = `${mcName}|${w}`
    if (!mcName || !w || storeGridsAsked.current[k]) return
    storeGridsAsked.current[k] = true
    const bid = batchId
    setStoreGrids(m => ({ ...m, [k]: { status: 'loading' } }))
    msaAllocReviewAPI.storeGrids({ batch_id: bid, maj_cat: mcName, werks: w })
      .then(r => { if (roomBatch.current === bid) setStoreGrids(m => ({ ...m, [k]: { status: 'ready', data: r.data?.data || { grids: [] } } })) })
      .catch(e => {
        if (roomBatch.current !== bid) return
        storeGridsAsked.current[k] = false
        setStoreGrids(m => ({ ...m, [k]: { status: 'error', error: e.response?.data?.detail || e.message } }))
      })
  }, [batchId])
  // Every MAJ_CAT's stores by plan × status, for the PLAN STORES / STORES SHORT hover.
  const ensurePlanSplit = useCallback(() => {
    if (!batchId || planAsked.current === batchId) return
    planAsked.current = batchId
    const bid = batchId
    setPlanSplit({ status: 'loading', byMc: {} })
    msaAllocReviewAPI.planStores({ batch_id: bid })
      .then(r => {
        if (roomBatch.current !== bid) return
        const byMc = {}
        ;(r.data?.data?.items || []).forEach(x => { (byMc[x.MAJ_CAT] || (byMc[x.MAJ_CAT] = [])).push(x) })
        setPlanSplit({ status: 'ready', byMc })
      })
      .catch(e => {
        if (roomBatch.current !== bid) return
        planAsked.current = ''
        setPlanSplit({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message })
      })
  }, [batchId])
  // Shipped over 100 % of plan by grid, of a MAJ_CAT (or one store of it), for the OVER 100% hovers and grid tabs.
  const ensureOverPlan = useCallback((mcName, w) => {
    const k = `${mcName}|${w || ''}`
    if (!mcName || overAsked.current[k]) return
    overAsked.current[k] = true
    const bid = batchId
    setOverPlan(m => ({ ...m, [k]: { status: 'loading' } }))
    msaAllocReviewAPI.overPlan({ batch_id: bid, maj_cat: mcName, ...(w ? { werks: w } : {}) })
      .then(r => { if (roomBatch.current === bid) setOverPlan(m => ({ ...m, [k]: { status: 'ready', data: r.data?.data || { grids: [] } } })) })
      .catch(e => {
        if (roomBatch.current !== bid) return
        overAsked.current[k] = false
        setOverPlan(m => ({ ...m, [k]: { status: 'error', error: e.response?.data?.detail || e.message } }))
      })
  }, [batchId])
  // A store count clicked (MAJ_CAT table, its hover): the MAJ_CAT with only those
  // stores; a drill-through group row skips to its MAJ_CATs. Read through a ref so
  // the context stays the same while the page's state moves.
  const openCountRef = useRef(null)
  const openStoreAtRef = useRef(null)     // a store's grid value (full-screen grid card) → the store's drill there
  const openExcessRef = useRef(null)
  const openExcessAtRef = useRef(null)
  const whyCtx = useMemo(() => ({
    mj: whyMJ, grids: whyGrid, ensureGrid: ensureWhyGrid, open: (sc) => setWhyStack([sc]),
    gridMeta: grids, sloc: { mj: slocMJ, scoped: slocScoped }, ensureSloc,
    openStock: (sc) => setStockScopeOpen(sc), storeNames, room, ensureRoom, fit: fitMc, ensureFit,
    storeGrids, ensureStoreGrids, planSplit, ensurePlanSplit, overPlan, ensureOverPlan, overMc,
    openCount: (r, sf) => openCountRef.current?.(r, sf),
    openExcess: (r, only, band) => openExcessRef.current?.(r, only, band), excessMc,
    openExcessAt: (o) => openExcessAtRef.current?.(o), xs: { batchId, xDays }, optRem,
    openFull: (o) => setFullCard(o), go: (url) => navigate(url), rdcSplit,
    openStoreAt: (w, m, g, v) => openStoreAtRef.current?.(w, m, g, v),
  }), [batchId, xDays, optRem, navigate, rdcSplit, whyMJ, whyGrid, ensureWhyGrid, grids, slocMJ, slocScoped, ensureSloc, storeNames, room, ensureRoom, fitMc, ensureFit,
       storeGrids, ensureStoreGrids, planSplit, ensurePlanSplit, overPlan, ensureOverPlan, overMc, excessMc])

  // Excess at stores per MAJ_CAT for the MAJ_CAT table (GET /excess, By MAJ_CAT, on display + X days; the first
  // call of a batch reads the stores' stock against their plan, ~10 s, then it is kept)
  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE') { setExcessMc({ status: 'idle', byMc: {} }); return }
    let alive = true
    setExcessMc(m => ({ status: 'loading', byMc: m.byMc }))
    msaAllocReviewAPI.excess({ batch_id: batchId, report: 'mj', x_days: xDays, basis: 'x', active_only: true })
      .then(r => { if (alive) setExcessMc({ status: 'ready', byMc: Object.fromEntries((r.data?.data?.items || []).map(x => [x.MAJ_CAT, x])) }) })
      .catch(e => { if (alive) setExcessMc({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS, xDays])

  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE') { setRdcSplit({ status: 'idle', byMc: {} }); return }
    let alive = true
    setRdcSplit(m => ({ ...m, status: 'loading' }))
    msaAllocReviewAPI.rdcSplit({ batch_id: batchId })
      .then(r => {
        if (!alive) return
        const byMc = {}
        ;(r.data?.data?.items || []).forEach(x => { (byMc[x.MAJ_CAT] || (byMc[x.MAJ_CAT] = [])).push(x) })
        setRdcSplit({ status: 'ready', byMc, live: !!r.data?.data?.live, runInPending: r.data?.data?.run_in_pending, grtDate: r.data?.data?.grt_date })
      })
      .catch(e => { if (alive) setRdcSplit({ status: 'error', byMc: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS])

  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE') { setOptRem({ status: 'idle', byMc: {}, check: null }); return }
    let alive = true
    setOptRem(m => ({ ...m, status: 'loading' }))
    msaAllocReviewAPI.optRem({ batch_id: batchId })
      .then(r => { if (alive) setOptRem({ status: 'ready', byMc: Object.fromEntries((r.data?.data?.items || []).map(x => [x.MAJ_CAT, x])), check: r.data?.data?.check }) })
      .catch(e => { if (alive) setOptRem({ status: 'error', byMc: {}, check: null, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS])

  // the excess of every store of the open MAJ_CAT (Stores tab) and of every MAJ_CAT of the store view (GET
  // /excess/stores, By MAJ_CAT) — their hover is the row grid by grid at that store
  const [xsMcStores, setXsMcStores] = useState({ status: 'idle', by: {} })
  // Stores tab (MJ): per store the MSA left that fits its short values in the checked grids (GET /size-fit/store-fits)
  const [stFits, setStFits] = useState({ status: 'idle', by: {} })
  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE' || !mc) { setStFits({ status: 'idle', by: {} }); return }
    let alive = true
    setStFits({ status: 'loading', by: {} })
    msaAllocReviewAPI.storeFits({ batch_id: batchId, maj_cat: mc })
      .then(r => { if (alive) setStFits({ status: 'ready', by: Object.fromEntries((r.data?.data?.items || []).map(x => [x.WERKS, x])), checked: r.data?.data?.checked }) })
      .catch(e => { if (alive) setStFits({ status: 'error', by: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS, mc])
  const [xsWerks, setXsWerks] = useState({ status: 'idle', by: {} })
  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE' || !mc) { setXsMcStores({ status: 'idle', by: {} }); return }
    let alive = true
    setXsMcStores({ status: 'loading', by: {} })
    msaAllocReviewAPI.excessStores({ batch_id: batchId, report: 'mj', x_days: xDays, basis: 'x', maj_cat: mc })
      .then(r => { if (alive) setXsMcStores({ status: 'ready', by: Object.fromEntries((r.data?.data?.items || []).map(x => [x.WERKS, x])) }) })
      .catch(e => { if (alive) setXsMcStores({ status: 'error', by: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [batchId, build?.STATUS, mc, xDays])

  // Poll while a build runs
  useEffect(() => {
    clearInterval(pollRef.current)
    if (build?.STATUS !== 'RUNNING') return
    pollRef.current = setInterval(async () => {
      try {
        const r = await msaAllocReviewAPI.buildStatus({ batch_id: batchId })
        const s = r.data?.data
        if (s?.STATUS !== 'RUNNING') { clearInterval(pollRef.current); loadNational(); loadBatches() }
        else setNat(n => n ? { ...n, build: s } : n)
      } catch { /* keep polling */ }
    }, 5000)
    return () => clearInterval(pollRef.current)
  }, [build?.STATUS, batchId, loadNational, loadBatches])

  // MAJ_CAT detail: every grid's rows of the MAJ_CAT
  useEffect(() => {
    if (!mc || !batchId || build?.STATUS !== 'DONE') { setDetail(null); return }
    let alive = true
    setDetailLoading(true)
    msaAllocReviewAPI.majcat({ batch_id: batchId, maj_cat: mc })
      .then(r => { if (alive) setDetail(r.data?.data || null) })
      .catch(() => { if (alive) { setDetail(null); toast.error('Could not load the MAJ_CAT') } })
      .finally(() => alive && setDetailLoading(false))
    return () => { alive = false }
  }, [mc, batchId, build?.STATUS])
  useEffect(() => { if (mc && level === 'national') detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }, [mc]) // eslint-disable-line react-hooks/exhaustive-deps
  // Opened with a MAJ_CAT in the link (Grid Hierarchy, a shared URL): once the
  // batch's rows are in, drill the table down to it, put it in the MAJ_CAT box
  // and scroll to its detail (on the grid tab the link asked for). Once only.
  const arrive = useRef(sp.get('mc') ? { mc: sp.get('mc'), zero: false } : null)
  const arriveScroll = useRef(false)
  const scrollToDetail = () => setTimeout(() => detailRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 150)
  useEffect(() => {
    const a = arrive.current
    if (!a || level !== 'national' || nat?.build?.STATUS !== 'DONE' || !nat.items) return
    const r = nat.items.find(x => x.MAJ_CAT === a.mc)
    if (!r && !includeZero && !a.zero) { a.zero = true; setIncludeZero(true); return }   // listed only with zero-requirement rows
    arrive.current = null
    if (!r) { toast(`${a.mc} is not in batch ${batchId} — pick another batch`); return }
    setFocus(''); setBucket('')
    setScope({ seg: r.SEG || '(BLANK)', div: r.DIV || '(BLANK)', sub_div: r.SUB_DIV || '(BLANK)', q: a.mc })
    if (detail) scrollToDetail(); else arriveScroll.current = true   // the detail grows when it loads
  }, [nat]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (detail && arriveScroll.current) { arriveScroll.current = false; scrollToDetail() }
  }, [detail]) // eslint-disable-line react-hooks/exhaustive-deps

  // Stores of the MAJ_CAT (Stores tab) or of a grid value
  useEffect(() => {
    if (level !== 'national' || !storesReady || !batchId || build?.STATUS !== 'DONE') { setStores(null); return }
    let alive = true
    setStoresLoading(true)
    msaAllocReviewAPI.stores({ batch_id: batchId, grid: storesGrid, maj_cat: mc, ...(storesGrid !== 'MJ' ? { grid_val: gv } : {}) })
      .then(r => {
        if (!alive) return
        const items = r.data?.data?.items || []
        setStores(items)                       // MJ: each store's OVER 100% comes with it (bottom-up)
      })
      .catch(e => { if (alive) { setStores([]); toast.error(e.response?.data?.detail || 'Could not load stores') } })
      .finally(() => alive && setStoresLoading(false))
    return () => { alive = false }
  }, [level, storesReady, mc, storesGrid, gv, batchId, build?.STATUS])

  // Options of a store — the store drill's Options tab (the whole MAJ_CAT), or of the value picked on one of its
  // grid tabs (the same read as before, of that grid value)
  const sIsGrid = sTab !== 'OPTIONS' && sTab !== 'SIZES'     // the store drill is on a grid tab
  const optGrid = sIsGrid ? sTab : 'MJ'
  const optVal = sIsGrid ? sGv : null
  useEffect(() => {
    if (sTab === 'SIZES') return undefined                   // the store's sizes: no options read
    if (level !== 'national' || !st || !storesReady || !batchId || (optGrid !== 'MJ' && optVal == null)) { setOpts(null); return }
    let alive = true
    setOptsLoading(true)
    msaAllocReviewAPI.storeMsaOptions({ batch_id: batchId, grid: optGrid, werks: st, maj_cat: mc, ...(optGrid !== 'MJ' ? { grid_val: optVal } : {}) })
      .then(r => { if (alive) setOpts(r.data?.data || { items: [] }) })
      .catch(e => { if (alive) setOpts({ items: [], error: e.response?.data?.detail || e.message }) })
      .finally(() => alive && setOptsLoading(false))
    return () => { alive = false }
  }, [level, st, storesReady, mc, optGrid, optVal, batchId, sTab])
  // the store's option size by size (GET /size-fit/store-option-sizes); closed when the options it came from change
  const sCtx = `${batchId}|${mc}|${st}|${optGrid}|${optVal ?? ''}`
  const sCtxRef = useRef(sCtx)
  useEffect(() => { if (sCtxRef.current !== sCtx) { sCtxRef.current = sCtx; setSOpt('') } }, [sCtx])
  const [optSizes, setOptSizes] = useState({})       // batch|MAJ_CAT|store|GEN_ART|CLR → { status, data }
  const optSizesRef = useRef(null)
  useEffect(() => { if (sOpt && !modFull) setTimeout(() => optSizesRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 150) }, [sOpt]) // eslint-disable-line react-hooks/exhaustive-deps
  const osKey = sOpt && st && mc ? `${batchId}|${mc}|${st}|${sOpt}` : ''
  useEffect(() => {
    if (!osKey || level !== 'national' || build?.STATUS !== 'DONE' || optSizes[osKey]) return
    const [ga, ...rest] = sOpt.split('|')
    setOptSizes(m => ({ ...m, [osKey]: { status: 'loading' } }))
    msaAllocReviewAPI.storeOptionSizes({ batch_id: batchId, maj_cat: mc, werks: st, gen_art: ga, clr: rest.join('|') })
      .then(r => setOptSizes(m => ({ ...m, [osKey]: { status: 'ready', data: r.data?.data } })))
      .catch(e => setOptSizes(m => ({ ...m, [osKey]: { status: 'error', error: e.response?.data?.detail || e.message } })))
  }, [osKey, level, build?.STATUS]) // eslint-disable-line react-hooks/exhaustive-deps
  // the store drill: the store's own MAJ_CAT row (from the Stores tab's list, else read for it alone — a grid
  // value's store list has the value's figures, not the MAJ_CAT's) and its rows of every grid it opens
  // (GET /stores of that grid for the MAJ_CAT, this store only; kept while the page is open)
  const [stMjOwn, setStMjOwn] = useState({})          // batch|MAJ_CAT|store → MJ row
  const [stGridRows, setStGridRows] = useState({})    // batch|MAJ_CAT|grid|store → { status, rows }
  const stKey = `${batchId}|${mc}|${st}`
  useEffect(() => {
    if (level !== 'national' || !st || !mc || !batchId || build?.STATUS !== 'DONE' || storesGrid === 'MJ' || stMjOwn[stKey]) return
    let alive = true
    msaAllocReviewAPI.stores({ batch_id: batchId, grid: 'MJ', maj_cat: mc, werks: st })
      .then(r => { if (alive) setStMjOwn(m => ({ ...m, [stKey]: (r.data?.data?.items || [])[0] || { WERKS: st, MAJ_CAT: mc } })) })
      .catch(() => {})
    return () => { alive = false }
  }, [level, st, mc, batchId, build?.STATUS, storesGrid, stKey]) // eslint-disable-line react-hooks/exhaustive-deps
  const sGridKey = `${batchId}|${mc}|${sTab}|${st}`
  useEffect(() => {
    if (level !== 'national' || !st || !mc || !batchId || build?.STATUS !== 'DONE' || !sIsGrid || stGridRows[sGridKey]) return
    setStGridRows(m => ({ ...m, [sGridKey]: { status: 'loading' } }))
    msaAllocReviewAPI.stores({ batch_id: batchId, grid: sTab, maj_cat: mc, werks: st })
      .then(r => setStGridRows(m => ({ ...m, [sGridKey]: { status: 'ready', rows: r.data?.data?.items || [] } })))
      .catch(e => setStGridRows(m => ({ ...m, [sGridKey]: { status: 'error', error: e.response?.data?.detail || e.message } })))
  }, [level, st, mc, batchId, build?.STATUS, sTab, sGridKey]) // eslint-disable-line react-hooks/exhaustive-deps
  // the store's grids at a glance (values short / all per grid, MSA left of the short values) for the tab counts and
  // the value rows — the same read as the store's MJ_REQ_REM hover
  useEffect(() => { if (level === 'national' && st && mc && build?.STATUS === 'DONE') ensureStoreGrids(mc, st) }, [level, st, mc, build?.STATUS, ensureStoreGrids])
  // module full screen: Esc leaves it (a window opened over it closes first), scroll the table asked into view
  useEffect(() => {
    if (!modFull) return undefined
    const k = (e) => {
      if (e.key !== 'Escape' || whyStack.length || stockScopeOpen || fullCard || document.querySelector('[role="dialog"][aria-modal="true"]')) return
      if (sOpt && st) { setSOpt(''); return }                               // the option's sizes window
      if (st && storesReady) { setSt(''); return }                          // the store's window
      if (mc) { setMc(''); setTab('STORES'); setGv(null); setSt(''); setStoreSet(''); return }   // the MAJ_CAT's window
      setModFull(false)
    }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [modFull, whyStack.length, stockScopeOpen, fullCard, st, storesReady, mc, sOpt])
  useEffect(() => { if (level !== 'national') setModFull(false) }, [level])
  const modHost = useMemo(() => ({
    full: modFull,
    toggle: (el) => {
      setModFull(f => !f)
      if (el) setTimeout(() => el.scrollIntoView({ block: 'nearest' }), 60)   // the table whose button it was stays in view
    },
  }), [modFull])
  // Options / Sizes tab: the MAJ_CAT's MSA options over every RDC, once per MAJ_CAT
  // (the store drill's Sizes tab reads the same, filtered to its store)
  useEffect(() => {
    if (!(isNatTab || (st && sTab === 'SIZES')) || !mc || !batchId || build?.STATUS !== 'DONE' || natOpt[natKey]) return
    setNatOpt(m => ({ ...m, [natKey]: { status: 'loading' } }))
    msaAllocReviewAPI.sizeFitNational({ batch_id: batchId, maj_cat: mc })
      .then(r => setNatOpt(m => ({ ...m, [natKey]: { status: 'ready', data: r.data?.data } })))
      .catch(e => setNatOpt(m => ({ ...m, [natKey]: { status: 'error', error: e.response?.data?.detail || e.message } })))
  }, [isNatTab, mc, batchId, build?.STATUS, natKey, st, sTab]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (st) optRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }) }, [st])

  // Store view
  useEffect(() => {
    if (!batchId || build?.STATUS !== 'DONE') return
    msaAllocReviewAPI.storeList({ batch_id: batchId })
      .then(r => {
        const items = r.data?.data?.items || []
        setStoreList(items)       // the Store level opens on the list of stores (no store picked for the user)
      })
      .catch(() => {})
  }, [level, batchId, build?.STATUS])
  // Fetch only for a complete store code — a non-MJ store view reads the run's
  // snapshot, so a request per keystroke would queue half-minute scans.
  const storeInfo = storeList.find(s => s.WERKS === werks)
  const knownStore = !!storeInfo
  useEffect(() => {
    if (level !== 'store' || !werks || !knownStore || !batchId || build?.STATUS !== 'DONE') { setStoreRows(null); return }
    let alive = true
    setStoreRowsLoading(true)
    msaAllocReviewAPI.storeView({ batch_id: batchId, grid: svGrid, werks, over_plan: svGrid === 'MJ' && svOver })
      .then(r => { if (alive) setStoreRows(r.data?.data?.items || []) })
      .catch(e => { if (alive) { setStoreRows([]); toast.error(e.response?.data?.detail || 'Could not load the store') } })
      .finally(() => alive && setStoreRowsLoading(false))
    return () => { alive = false }
  }, [level, werks, knownStore, batchId, svGrid, build?.STATUS, svOver])
  // the store view's MAJ_CATs: their excess after the run (GET /excess/stores of the store)
  useEffect(() => {
    if (level !== 'store' || !werks || !knownStore || !batchId || build?.STATUS !== 'DONE') { setXsWerks({ status: 'idle', by: {} }); return }
    let alive = true
    setXsWerks({ status: 'loading', by: {} })
    msaAllocReviewAPI.excessStores({ batch_id: batchId, report: 'mj', x_days: xDays, basis: 'x', werks })
      .then(r => { if (alive) setXsWerks({ status: 'ready', by: Object.fromEntries((r.data?.data?.items || []).map(x => [x.MAJ_CAT, x])) }) })
      .catch(e => { if (alive) setXsWerks({ status: 'error', by: {}, error: e.response?.data?.detail || e.message }) })
    return () => { alive = false }
  }, [level, werks, knownStore, batchId, build?.STATUS, xDays])

  // National: scope (toolbar) → KPI focus / PARAMETER bucket. Each control's
  // own numbers leave its own filter out, so a card never collapses when picked.
  // MAJ_CAT rows + their OVER 100% (bottom-up, read on its own; left out until it is in)
  const items = useMemo(() => {
    const xs = excessMc.byMc
    const base = (nat?.items || []).map(r => {
      const g = grtPend.byMc[r.MAJ_CAT] ? { ...r, ...grtPend.byMc[r.MAJ_CAT] } : r
      if (excessMc.status !== 'ready') return g
      const x = xs[r.MAJ_CAT] || {}                       // stores over 100% / over display + X days (APP / GM)
      return { ...g, XS_STORES_100: x.STORES_EXC || 0, XS_QTY_100: x.EXC || 0, XS_STORES_X: x.STORES_EXC_X || 0,
               XS_QTY_X: x.EXC_X || 0, XS_RET: x.RET || 0, ...Object.fromEntries(XS_BAND_KEYS.map(k => [k, x[k] || 0])) }
    }).map(r => {
      if (optRem.status !== 'ready') return r
      const o = optRem.byMc[r.MAJ_CAT] || {}             // options with MSA left: passing the TBL size check / all
      return { ...r, REM_OPTS: o.OPTS || 0, REM_OPTS_OK: o.OPTS_OK || 0, REM_LEFT_OK: o.LEFT_OK || 0, REM_COVER_OK: o.CAN_COVER_OK || 0 }
    })
    if (overMc.status !== 'ready') return base
    const Z = { OVER_100: 0, OVER_STORES: 0, SIZES_OVER: 0, OVER_ROUNDS: 0, OVER_PACK: 0, OVER_OTHER: 0 }
    return base.map(r => { const o = overMc.byMc[r.MAJ_CAT]; return { ...r, ...Z, ...(o ? Object.fromEntries(Object.keys(Z).map(k => [k, o[k] || 0])) : {}) } })
  }, [nat, grtPend, overMc, excessMc, optRem])
  const scopeRows = useMemo(() => items.filter(r =>
    (!scope.seg || (r.SEG || '(BLANK)') === scope.seg) &&
    (!scope.div || (r.DIV || '(BLANK)') === scope.div) &&
    (!scope.sub_div || (r.SUB_DIV || '(BLANK)') === scope.sub_div) &&
    (!scope.q || String(r.MAJ_CAT).toLowerCase().includes(scope.q.toLowerCase()))
  ), [items, scope])
  const focusDef = FOCUS.find(x => x.id === focus)
  const kpiBase = useMemo(() => scopeRows.filter(r => !bucket || r.PARAMETER === bucket), [scopeRows, bucket])
  const viewRows = useMemo(() => kpiBase.filter(r => !focusDef || focusDef.test(r)), [kpiBase, focusDef])
  const kpi = useMemo(() => aggregate(kpiBase), [kpiBase])
  // PARAMETER chart: everything the KPI focus keeps, narrowed by the chart's own
  // SEG / DIV — never by the table's drill or search.
  const chartSegs = useMemo(() => uniq(items, 'SEG'), [items])
  const chartDivs = useMemo(() => uniq(items.filter(r => !chartSel.seg || r.SEG === chartSel.seg), 'DIV'), [items, chartSel.seg])
  const chartBase = useMemo(() => items.filter(r =>
    (!focusDef || focusDef.test(r)) &&
    (!chartSel.seg || (r.SEG || '(BLANK)') === chartSel.seg) &&
    (!chartSel.div || (r.DIV || '(BLANK)') === chartSel.div)
  ), [items, focusDef, chartSel.seg, chartSel.div])
  const bucketKeys = useMemo(() => PARAM_ORDER.filter(k => k !== 'NO REQ' || chartBase.some(r => r.PARAMETER === k)), [chartBase])
  const bucketData = useMemo(() => bucketsOf(chartBase, bucketKeys), [chartBase, bucketKeys])
  // Segment-wise: one chart per SEG; with a SEG picked, one per DIV of it.
  const splitBy = chartSel.mode !== 'seg' ? null : !chartSel.seg ? 'SEG' : !chartSel.div ? 'DIV' : null
  const chartPanels = useMemo(() => {
    if (!splitBy) return chartBase.length ? [{ title: '', sub: '', data: bucketData }] : []
    const by = new Map()
    chartBase.forEach(r => {
      const v = r[splitBy] || '(BLANK)'
      if (!by.has(v)) by.set(v, [])
      by.get(v).push(r)
    })
    return [...by.entries()].map(([v, rs]) => {
      const a = aggregate(rs)
      return { title: v, req: a.REQ_OP, data: bucketsOf(rs, bucketKeys),
               sub: `${rs.length} MAJ_CATs · Req ${kfmt(a.REQ_OP)} · MSA ${kfmt(a.MSA_QTY)} · Left ${kfmt(a.REQ_REM)}` }
    }).sort((x, y) => y.req - x.req)
  }, [splitBy, chartBase, bucketData, bucketKeys])
  const scoped = !!(scope.seg || scope.div || scope.sub_div || scope.q)

  const pickFocus = (d) => {
    if (focus === d.id) { setFocus(''); return }
    setFocus(d.id)
    setSort({ k: d.sortK || d.k, dir: d.dir || 'desc' })
  }
  const pickBucket = (k) => setBucket(b => (b === k ? '' : k))
  // Picking a level clears the levels under it.
  const setScopeLevel = (k, v) => setScope(s => ({
    ...s, [k]: v, ...(k === 'seg' ? { div: '', sub_div: '' } : k === 'div' ? { sub_div: '' } : {}),
  }))

  // Drill-through view of the table: the level is the first of SEG / DIV /
  // SUB_DIV not picked yet; drilling sets the table's scope (the KPI cards
  // follow it, the PARAMETER chart does not) and the breadcrumb steps back up.
  // MAJ_CAT beside the breadcrumb (or a row's MAJ_CATs count) skips the levels
  // in between and lists the MAJ_CATs of the scope with their SEG / DIV / SUB_DIV.
  const nextLevel = !scope.seg ? 'SEG' : !scope.div ? 'DIV' : !scope.sub_div ? 'SUB_DIV' : 'MAJ_CAT'
  const drillLevel = drillMc ? 'MAJ_CAT' : nextLevel
  const drillRows = useMemo(() => {
    if (drillLevel === 'MAJ_CAT') return viewRows
    const by = new Map()
    viewRows.forEach(r => {
      const v = r[drillLevel] || '(BLANK)'
      if (!by.has(v)) by.set(v, [])
      by.get(v).push(r)
    })
    return [...by.entries()].map(([v, rs]) => aggregate(rs, { MAJ_CAT: v, _skip: true }))   // _skip: its counts skip to its MAJ_CATs
  }, [drillLevel, viewRows])
  const drillTo = (v) => setScope(s => ({ ...s, [drillLevel.toLowerCase()]: v }))
  const drillToMc = (v) => { drillTo(v); setDrillMc(true) }
  const crumbUp = (clear) => () => { setDrillMc(false); setScope(s => ({ ...s, ...clear })) }
  const crumbs = [{ l: 'All', go: crumbUp({ seg: '', div: '', sub_div: '' }) }]
  if (scope.seg) crumbs.push({ l: scope.seg, go: crumbUp({ div: '', sub_div: '' }) })
  if (scope.div) crumbs.push({ l: scope.div, go: crumbUp({ sub_div: '' }) })
  if (scope.sub_div) crumbs.push({ l: scope.sub_div })
  const clearAll = () => { setFocus(''); setBucket(''); setDrillMc(false); setScope({ seg: '', div: '', sub_div: '', q: '' }) }

  const doExport = async (lvl) => {
    try {
      const params = { batch_id: batchId, level: lvl, include_zero: includeZero }
      if (lvl === 'national') Object.assign(params, { grid: 'MJ', div: scope.div || undefined, sub_div: scope.sub_div || undefined, parameter: bucket || undefined })
      if (lvl === 'stores') Object.assign(params, { grid: storesGrid, maj_cat: mc, ...(storesGrid !== 'MJ' ? { grid_val: gv } : {}) })
      if (lvl === 'store-view') Object.assign(params, { grid: svGrid, werks })
      const r = await msaAllocReviewAPI.export(params)
      downloadBlob(r, `msa_vs_alloc_${batchId}.xlsx`)
    } catch {
      toast.error('Export failed')
    }
  }

  const openMajcat = (r) => {
    setStoreSet('')
    if (mc === r.MAJ_CAT) { setMc(''); setSt(''); return }
    setMc(r.MAJ_CAT); setTab('STORES'); setGv(null); setSt('')
  }
  // a MAJ_CAT table excess count: the Excess / GRT view, By MAJ_CAT, on that MAJ_CAT (a drill row: its MAJ_CATs)
  openExcessRef.current = (r, only, band) => {
    if (r._group) { if (r._skip && r.MAJ_CAT) drillToMc(r.MAJ_CAT); return }
    setExcessOpts(o => ({ ...o, report: 'mj' }))
    setExcessSel({ mc: r.MAJ_CAT, grid: null, gv: null, only: only || 'ret', band: band || null })
    setLevel('excess')
  }
  // a store count of a grid value (the excess hover, grid by grid): the Excess / GRT view on that value's stores —
  // By grid, with every grid when the run did not check this one for the MAJ_CAT
  openExcessAtRef.current = ({ mc: m, grid: g, gv: v, only, inactive }) => {
    const byGrid = g && g !== 'MJ'
    setExcessOpts(o => ({ ...o, report: byGrid ? 'grid' : 'mj', active: inactive ? false : o.active }))
    setExcessSel({ mc: m, grid: byGrid ? g : null, gv: byGrid ? v : null, only: only || 'ret', band: null })
    setLevel('excess')
  }
  openCountRef.current = (r, sf) => {
    if (r._group) {
      if (!(r._skip && r.MAJ_CAT)) return
      if (sf === 'fill') { setFocus('fill'); setSort({ k: 'FILL_LOW', dir: 'desc' }) }   // the group's MAJ_CATs with stores below FILL_MIN
      drillToMc(r.MAJ_CAT)
      return
    }
    setMc(r.MAJ_CAT); setTab('STORES'); setGv(null); setSt(''); setOnlyStore(false); setStoreSet(sf || '')
    if (mc === r.MAJ_CAT) scrollToDetail()             // a new MAJ_CAT scrolls by itself
  }
  const closeDetail = () => { setMc(''); setTab('STORES'); setGv(null); setSt(''); setStoreSet('') }
  const pickTab = (t) => { setTab(t); setGv(null); setSt(''); setStoreSet('') }
  const pickValue = (r) => { setGv(v => (v === r.GRID_VAL ? null : r.GRID_VAL)); setSt('') }
  // a store opens its drill: from a grid value's stores on that grid's tab with the value picked (its options, as
  // before), else on Options; the same store again closes it
  const openStoreDrill = (w, grid = 'OPTIONS', v = null) => { setSt(w); setSTab(grid); setSGv(v) }
  const pickStore = (r) => {
    setOnlyStore(false)
    if (st === r.WERKS) { setSt(''); return }
    if (isGridTab && gv != null) openStoreDrill(r.WERKS, tab, gv); else openStoreDrill(r.WERKS)
  }
  const pickSTab = (t) => { setSTab(t); setSGv(null) }
  // from the store's grid card (full screen): close the card, open the store's drill on that grid / value (MJ: Options)
  openStoreAtRef.current = (w, m, g, v) => {
    setFullCard(null)
    if (m && m !== mc) { setMc(m); setTab('STORES'); setGv(null); setStoreSet('') } else if (!storesReady) { setTab('STORES'); setGv(null) }
    setOnlyStore(false)
    if (!g || g === 'MJ') openStoreDrill(w); else openStoreDrill(w, g, v ?? null)
  }
  const pickSValue = (r) => setSGv(v => (v === r.GRID_VAL ? null : r.GRID_VAL))
  const openStoreView = (w) => { setLevel('store'); setWerks(w) }
  const jumpToNational = (r) => {
    setLevel('national')
    setMc(r.MAJ_CAT)
    setTab(svGrid === 'MJ' ? 'STORES' : svGrid)
    setGv(svGrid === 'MJ' ? null : r.GRID_VAL)
    if (svGrid === 'MJ') openStoreDrill(werks); else openStoreDrill(werks, svGrid, r.GRID_VAL)
    setStoreSet('')
  }

  // Columns
  const C = (k, l, extra = {}) => ({ k, l, tip: tips[k], ...extra })
  const N = (k, l, extra = {}) => C(k, l, { num: true, ...extra })
  const paramCol = useMemo(() => C('PARAMETER', 'PARAMETER', {
    agg: true, sortNum: true, sortVal: r => PARAM_ORDER.indexOf(r.PARAMETER),
    render: r => (
      <span className="inline-flex items-center gap-1">
        <Chip text={r.PARAMETER} map={PARAM_STYLE} />
        {r._group
          ? (r.STOCK_LEFT_SHORT > 0 && <span className="inline-flex items-center gap-0.5 text-[10px] text-amber-600"><AlertTriangle className="w-3 h-3" />{r.STOCK_LEFT_SHORT}</span>)
          : (r.STOCK_LEFT_SHORT ? <AlertTriangle className="w-3.5 h-3.5 text-amber-500" /> : null)}
      </span>
    ),
  }), [tips]) // eslint-disable-line react-hooks/exhaustive-deps
  const planCols = useMemo(() => [
    N('DISP_Q', 'DISP_Q'), N('MBQ_ORIG', 'MBQ@100%'), N('MBQ', `MBQ@${growth}%`),
    N('OP_STK', 'OP_STK'), N('REQ_ORIG', 'REQ@100%'), N('REQ_OP', 'REQ_OP'),
  ], [tips, growth]) // eslint-disable-line react-hooks/exhaustive-deps
  const shipCols = useMemo(() => [
    N('SHIP_RL', 'SHIP RL'), N('SHIP_TBC', 'SHIP TBC'), N('SHIP_TBL', 'SHIP TBL'),
    N('SHIP_QTY', 'SHIP'), N('HOLD_QTY', 'HOLD'),
  ], [tips]) // eslint-disable-line react-hooks/exhaustive-deps

  // Store level with no store open (user 2026-12-09: "in store report add one liner report just like national. default
  // report shown store wise and when we click on particular store than open maj_cat wise"): one line per store, its
  // MAJ_CATs added up (MJ basis, GET /store-list); a click opens the store's MAJ_CATs
  const storeListCols = useMemo(() => [
    C('WERKS', 'STORE', { cls: 'font-medium', render: r => (r._group ? '' : <span className="inline-flex items-center gap-1 text-indigo-700">{r.WERKS}<ChevronRight className="w-3 h-3 text-indigo-300" /></span>) }),
    C('ST_NAME', 'STORE NAME'),
    C('ST_STATUS', 'STORE STATUS', { tip: ST_STATUS_TIP, render: r => (r.ST_STATUS ? <Chip text={r.ST_STATUS} map={ST_STATUS_STYLE} /> : '') }),
    C('RDC', 'RDC'),
    N('MAJCATS', 'MAJ_CATS', { tip: 'MAJ_CATs of the store with a need or a shipment in this run — the rows its MAJ_CAT view shows. Click the store for them.' }),
    N('MAJCATS_SHORT', 'MAJ_CATS SHORT', { tip: 'MAJ_CATs still short at the store after the run (need left > 0).' }),
    N('DISP_Q', 'DISP_Q'), N('MBQ_ORIG', 'MBQ@100%'), N('MBQ', `MBQ@${growth}%`), N('OP_STK', 'OP_STK'),
    N('REQ_ORIG', 'REQ@100%'), N('REQ_OP', 'REQ_OP'),
    ...shipCols, N('CL_STK', 'CL_STK'),
    N('FILL_PCT', 'FILL %', { pct: true, render: r => <FillPctCell r={r} /> }),
    N('FILL_LOW', `MAJ_CATS FILL <${FILL_MIN}%`, { tip: `MAJ_CATs of the store filled below ${FILL_MIN}% after the run (MIN(stock + shipped, MBQ) ÷ MBQ).` }),
    N('MJ_REQ_REM', 'MJ_REQ_REM', { cls: 'font-semibold' }),
    N('OPTS_LISTED', 'OPTS LISTED'), N('OPTS_SHIPPED', 'OPTS SHIPPED'),
  ], [tips, shipCols, growth]) // eslint-disable-line react-hooks/exhaustive-deps

  // a column right after SHIP (OVER 100%)
  const afterShip = (cols, col) => cols.flatMap(c => (c.k === 'SHIP_QTY' ? [c, col] : [c]))

  // OP_STK of each table opens the stock-by-SLOC view of its own scope.
  const stockCol = (kind, grid, w) => (c) => (c.k === 'OP_STK'
    ? { ...c, why: true, render: r => <OpStkCell r={r} kind={kind} grid={grid} werks={w} /> } : c)

  const treeCols = useMemo(() => [
    { k: 'MAJ_CAT', l: 'SEG › DIV › SUB_DIV › MAJ_CAT', tip: tips.TREE, tree: true },
    C('STATUS', 'STATUS', { group: false, cls: 'text-gray-500' }),
    N('STORES', 'STORES', { total: false }),
    N('PLAN_STORES', 'PLAN STORES', { why: true, render: r => <StoreCountCell r={r} k="PLAN_STORES" /> }),
    ...planCols.map(stockCol('nat', 'MJ')),
    ...afterShip(shipCols, N('OVER_100', 'OVER 100%', { why: true, render: r => <OverCell r={r} /> })),
    N('MSA_QTY', 'MSA_QTY', { why: true, render: r => <RdcCell r={r} k="MSA_QTY" /> }),
    N('MSA_REM', 'MSA_REM', { why: true, render: r => <MsaRemCell r={r} grid="MJ" /> }),
    // options with MSA left: passing the run's TBL size check on the sizes left / all (GET /opt-rem)
    N('REM_OPTS_OK', 'MSA REM OPTS', { why: true, tip: tips.REM_OPTS_OK, render: r => <OptRemCell r={r} /> }),
    // live warehouse figures (GET /grt-pend): GRT stock and the open pending list
    // hover: RDC by RDC (GET /rdc-split)
    N('PROC_GRT', 'PROC_GRT', { why: true, render: r => <RdcCell r={r} k="PROC_GRT" /> }),
    N('UNPROC_GRT', 'UNPROC_GRT', { why: true, render: r => <RdcCell r={r} k="UNPROC_GRT" /> }),
    // stock in SLOC V01, the same live table (user 2026-11-27: "add one more column v01 from same table where is proc_grt and unproc_grt")
    N('V01', 'V01', { why: true, render: r => <RdcCell r={r} k="V01" /> }),
    N('GRT_PEND', 'GRT PEND', { why: true, render: r => <RdcCell r={r} k="GRT_PEND" /> }),
    N('PEND_ALL', 'PEND ALL', { why: true, render: r => <RdcCell r={r} k="PEND_ALL" /> }),
    N('SHIP_PCT', 'SHIP %', { pct: true }),
    N('REQ_REM', 'MJ_REQ_REM', { cls: 'font-semibold' }),
    N('FILL_PCT', 'FILL %', { pct: true, render: r => <FillPctCell r={r} /> }),
    N('FILL_LOW', `STORES FILL <${FILL_MIN}%`, { why: true, render: r => <FillLowCell r={r} /> }),
    // excess at stores after the run (GET /excess, APP / GM): a count opens the Excess / GRT view on the MAJ_CAT
    N('XS_STORES_100', 'STORES >100%', { tip: tips.XS_STORES_100, why: true, render: r => <XsMcCell r={r} k="XS_STORES_100" only="exc" /> }),
    N('XS_QTY_100', 'EXCESS >100%', { tip: tips.XS_QTY_100, why: true, render: r => <XsMcCell r={r} k="XS_QTY_100" focus="exc" /> }),
    N('XS_STORES_X', `STORES >DISP+${xDays}D`, { tip: tips.XS_STORES_X, why: true, render: r => <XsMcCell r={r} k="XS_STORES_X" only="exc_x" /> }),
    N('XS_QTY_X', `EXCESS >DISP+${xDays}D`, { tip: tips.XS_QTY_X, why: true, render: r => <XsMcCell r={r} k="XS_QTY_X" focus="exc_x" /> }),
    N('STORES_SHORT', 'STORES SHORT', { why: true, render: r => <StoreCountCell r={r} k="STORES_SHORT" /> }),
    paramCol,
  ], [tips, planCols, shipCols, paramCol, xDays]) // eslint-disable-line react-hooks/exhaustive-deps

  const drillCols = useMemo(() => [
    { k: 'MAJ_CAT', l: drillLevel, tip: tips.DRILL,
      render: r => (r._group
        ? <span className="inline-flex items-center gap-1 font-medium text-gray-800">{r.MAJ_CAT}
            <button onClick={(e) => { e.stopPropagation(); drillToMc(r.MAJ_CAT) }} title={`Open the ${r._n} MAJ_CATs of ${r.MAJ_CAT}`}
                    className="text-[10px] font-normal text-indigo-600 hover:underline">{r._n} MAJ_CATs</button>
            <ChevronRight className="w-3 h-3 text-gray-400" /></span>
        : <span className="inline-flex items-center gap-1 font-medium text-indigo-700">{r.MAJ_CAT}<ChevronRight className="w-3 h-3 text-indigo-300" /></span>) },
    // skipped to MAJ_CAT: the levels not picked in the breadcrumb, so each MAJ_CAT shows where it sits (and can be filtered)
    ...(drillMc ? SCOPE_LEVELS.filter(([k]) => !scope[k]).map(([, l]) => C(l, l, { cls: 'text-gray-500' })) : []),
    ...treeCols.slice(1).map(c => (c.group === false || c.total === false
      ? { ...c, render: r => (r._group ? '' : cellOf(c, r)) } : c)),
  ], [drillLevel, drillMc, scope.seg, scope.div, scope.sub_div, treeCols, tips]) // eslint-disable-line react-hooks/exhaustive-deps

  const valueCols = useMemo(() => (g) => [
    C('GRID_VAL', g, { cls: 'font-medium text-indigo-700' }),
    N('STORES', 'STORES', { total: false }),
    ...planCols.map(stockCol('val', g)),
    N('REQ_MIX', 'REQ MIX %', { pct: true, total: false }),
    N('SHIP_QTY', 'SHIP'), N('OVER_100', 'OVER 100%', { cls: 'text-violet-700' }), N('HOLD_QTY', 'HOLD'),
    N('MSA_QTY', 'MSA_QTY'), N('MSA_MIX', 'MSA MIX %', { pct: true, total: false }),
    N('MSA_REM', 'MSA_REM', { why: true, render: r => <MsaRemCell r={r} grid={g} /> }), N('SHIP_PCT', 'SHIP %', { pct: true }),
    N('MJ_REQ_REM', 'MJ_REQ_REM', { cls: 'font-semibold' }), N('MJ_STORES_SHORT', 'STORES SHORT'),
    paramCol,
  ], [tips, planCols, paramCol]) // eslint-disable-line react-hooks/exhaustive-deps

  const storeCols = useMemo(() => (first, g) => [
    first === 'WERKS'
      ? C('WERKS', 'STORE', { cls: 'font-medium',
          render: r => <span className="inline-flex items-center gap-1 text-indigo-700">{r.WERKS}
            <button title="Store view" onClick={(e) => { e.stopPropagation(); openStoreView(r.WERKS) }} className="text-gray-400 hover:text-indigo-700"><Store className="w-3 h-3" /></button></span> })
      : C('MAJ_CAT', 'MAJ_CAT', { cls: 'font-medium',
          render: r => <span className="inline-flex items-center gap-1 text-indigo-700">{r.MAJ_CAT}<Globe className="w-3 h-3 text-gray-400" /></span> }),
    ...(first === 'WERKS' ? [C('ST_NAME', 'STORE NAME'),
      C('ST_STATUS', 'STORE STATUS', { tip: ST_STATUS_TIP, render: r => (r._group ? '' : r.ST_STATUS ? <Chip text={r.ST_STATUS} map={ST_STATUS_STYLE} /> : '—') }),
      C('RDC', 'RDC')] : []),
    ...(g && g !== 'MJ' && first !== 'WERKS' ? [C('GRID_VAL', g)] : []),
    ...planCols.map(first === 'WERKS' ? stockCol('store', g) : stockCol('sview', g, werks)),
    // Stores tab: the store's OVER 100% (MAJ_CAT), hover = its grids
    ...(first === 'WERKS' && g === 'MJ'
      ? afterShip(shipCols, N('OVER_100', 'OVER 100%', { why: true, render: r => <StoreOverCell r={r} mc={mc} /> }))
      : shipCols),
    N('CL_STK', 'CL_STK'),
    // fill after the run of the row (≤ its MBQ); LOW below FILL_MIN — the total counts them
    N('FILL_PCT', 'FILL %', { pct: true, render: r => <FillPctCell r={r} /> }),
    N('FILL_LOW', `FILL <${FILL_MIN}%`, { render: r => <FillLowCell r={r} store /> }),
    // the row's excess after the run (GET /excess/stores, APP / GM): hover = grid by grid at that store
    ...(g === 'MJ' ? [
      N('XS_EXC', 'EXCESS >100%', { tip: 'Stock after the run (store stock + what this run sends) above 100% of plan (MBQ@100%), whole pieces — APP / GM.\nHover: grid by grid at this store; click a grid for its values.',
        render: r => <StoreXsCell r={r} k="XS_EXC" mc={first === 'WERKS' ? mc : r.MAJ_CAT} werks={first === 'WERKS' ? r.WERKS : werks} focus="exc" /> }),
      N('XS_EXC_X', `EXCESS >DISP+${xDays}D`, { tip: `Stock after the run above display + ${xDays} days of sale (sale/day = (MBQ@100% − DISP_Q) ÷ ALC_D).\nHover: grid by grid at this store.`,
        render: r => <StoreXsCell r={r} k="XS_EXC_X" mc={first === 'WERKS' ? mc : r.MAJ_CAT} werks={first === 'WERKS' ? r.WERKS : werks} focus="exc_x" /> }),
      N('XS_RET', 'GRT QTY', { tip: `To pack and send back to the RDC: the excess over display + ${xDays} days, at most the store stock now (Excess / GRT view).`,
        render: r => <StoreXsCell r={r} k="XS_RET" /> }),
    ] : []),
    // Stores tab: hover the store's MJ_REQ_REM for its need left grid by grid
    N('MJ_REQ_REM', 'MJ_REQ_REM', { cls: 'font-semibold',
      ...(first === 'WERKS' && g === 'MJ' ? { render: r => <MjRemCell r={r} mc={mc} /> } : {}) }),
    // Stores tab (MJ): the MSA left that could still go to the store — options whose value in every checked grid is one it is
    // short in — and those options left / passing the TBL size check (user 2026-11-26)
    ...(first === 'WERKS' && g === 'MJ' ? [
      N('MC_MSA_REM', 'MSA REM', { total: false,
        tip: "The MAJ_CAT's MSA left after the run, every RDC together (MSA_REM) — the same on every store." }),
      N('REM_OPTS_OK', 'MSA REM OPTS', { total: false, tip: tips.REM_OPTS_OK, render: r => (r._group ? '' : <OptRemCell r={{ ...r, MAJ_CAT: mc }} />) }),
      N('ST_MSA_REM', 'MSA REM · FITS STORE', { total: false, cls: 'text-emerald-700',
        tip: "MSA left after the run that could still go to this store: its options whose value in every grid the run checks (Primary, or with a cap) is a value the store is short in — every RDC on a pooled run, else the store's RDC. 0 when the store's MAJ_CAT need is met.",
        render: r => (r._group ? '' : r.ST_MSA_REM === undefined ? <Loader2 className="w-3 h-3 animate-spin inline text-gray-300" /> : kfmt(r.ST_MSA_REM)) }),
      N('ST_OPTS_OK', 'MSA REM OPTS · FITS STORE', { total: false,
        tip: "Of those options with MSA left (≥ 1): how many pass the run's TBL size check on the sizes left / all. Hover: the options.",
        render: r => (r._group ? '' : <FitsOptsCell r={r} mc={mc} />) }),
    ] : []),
    // store view (MJ): the MAJ_CAT's MSA left (every RDC) and its options left passing the TBL size check
    ...(first !== 'WERKS' && g === 'MJ' ? [
      N('MC_MSA_REM', 'MSA LEFT', { tip: "The MAJ_CAT's MSA left after the run (MSA_REM, every RDC) — stock that could still go to this store's need." }),
      N('REM_OPTS_OK', 'MSA REM OPTS', { tip: tips.REM_OPTS_OK, render: r => <OptRemCell r={r} /> }),
    ] : []),
    N('OPTS_LISTED', 'OPTS LISTED'), N('OPTS_SHIPPED', 'OPTS SHIPPED'),
    C('STORE_STATUS', 'STATUS', { render: r => <Chip text={r.STORE_STATUS} map={STATUS_STYLE} /> }),
  ], [tips, planCols, shipCols, werks, mc, xDays]) // eslint-disable-line react-hooks/exhaustive-deps

  // store drill, a grid tab: every value of the grid at the store (its row of the value's store list), plus the
  // value's MSA at the run / left and options left passing the TBL size check (the store's grids read)
  const storeValCols = useMemo(() => (g) => [
    C('GRID_VAL', g, { cls: 'font-medium text-indigo-700', render: r => (r._group ? '' : <span className="inline-flex items-center gap-1">{r.GRID_VAL || '—'}<ChevronRight className="w-3 h-3 text-indigo-300" /></span>) }),
    ...planCols.map(stockCol('store', g)),
    ...shipCols,
    N('CL_STK', 'CL_STK'),
    N('FILL_PCT', 'FILL %', { pct: true, render: r => <FillPctCell r={r} /> }),
    N('FILL_LOW', `FILL <${FILL_MIN}%`, { render: r => <FillLowCell r={r} store /> }),
    N('MJ_REQ_REM', 'MJ_REQ_REM', { cls: 'font-semibold' }),
    N('SG_MSA', 'MSA AT RUN', { tip: "MSA of the value's options at the run (every RDC on a pooled run, else the store's RDC)." }),
    N('SG_MSA_LEFT', 'MSA LEFT', { cls: 'text-emerald-700', tip: "MSA of the value's options left after the run (every RDC on a pooled run, else the store's RDC)." }),
    N('OPTS_OK', 'MSA REM OPTS', { total: false, tip: "Options of the value with MSA left that pass the run's TBL size check / all options of it with MSA left. Hover: the options.",
      render: r => (r._group || r.OPTS_LEFT == null ? '' : <RemOptsCell o={r} mc={mc} keys={r.REM_KEYS} label={`${g} ${r.GRID_VAL || ''} · ${st}`} />) }),
    N('OPTS_LISTED', 'OPTS LISTED'), N('OPTS_SHIPPED', 'OPTS SHIPPED'),
    C('STORE_STATUS', 'STATUS', { render: r => <Chip text={r.STORE_STATUS} map={STATUS_STYLE} /> }),
  ], [tips, planCols, shipCols, mc, st]) // eslint-disable-line react-hooks/exhaustive-deps

  // Every MSA option of the MAJ_CAT (of the value), all RDCs, against the store.
  const optCols = useMemo(() => (rdcs, mine, ageDate) => [
    // GEN_ART / CLR open the option size by size at this store (the row's key cells, Table Standard 7.4)
    C('GEN_ART_NUMBER', 'GEN_ART', { render: r => (r._group ? '' : <>
      <button onClick={(e) => { e.stopPropagation(); openOptRef.current?.(r) }} title="Open the option size by size at this store"
              className="text-indigo-700 hover:underline font-medium">{r.GEN_ART_NUMBER}</button>
      <ArticleImageButton ga={r.GEN_ART_NUMBER} clr={r.CLR} /></>) }),
    C('CLR', 'CLR', { render: r => (r._group ? '' : <button onClick={(e) => { e.stopPropagation(); openOptRef.current?.(r) }} title="Open the option size by size at this store"
                                                          className="text-indigo-700 hover:underline">{r.CLR}</button>) }),
    C('DESC', 'DESC', { cls: 'max-w-[240px] truncate' }),
    ...ageCols(ageDate),
    N('MSA', 'MSA', { tip: 'Run-time MSA of the option at every RDC (FNL_Q, MSA snapshot) — not only this store\'s RDC.' }),
    ...rdcCols(rdcs, mine),
    N('USED', 'USED · ALL STORES', { tip: 'Taken from the pool this run by every store (POOL_CONSUMED: shipped + held).' }),
    N('LEFT', 'MSA LEFT', { cls: 'font-semibold', tip: 'MSA − used, every RDC. The total is the MSA LEFT of the MAJ_CAT (of the grid value on a grid tab).' }),
    C('STATUS', 'AT THIS STORE', {
      sortVal: r => AT_ORDER.indexOf(r.STATUS), render: r => <Chip text={r.STATUS} map={AT_STYLE} />,
      tip: 'ALLOCATED / PARTIAL / SKIPPED: what the allocator did with the option at this store.\nLISTED: listed and eligible, but not in the allocation.\nNOT ELIGIBLE / NOT LISTED: a listing gate kept it out (RULE).\nNOT ON LISTING: the store\'s listing does not have the option.' }),
    C('REASON', 'RULE', { render: r => (r.REASON
      ? <HoverTip label={reasonInfo(r.REASON).label} tip={reasonInfo(r.REASON).why}>{reasonInfo(r.REASON).label}</HoverTip>
      : <span className="text-gray-300">—</span>),
      tip: 'Allocator: the skip reason of most of its sizes. Listing: the gate that kept it out.' }),
    C('OPT_TYPE', 'TYPE'),
    N('OPT_MBQ', 'OPT_MBQ', { total: false }), N('OPT_STK', 'OPT STK', { total: false, tip: 'Store stock of the option (listing STK_TTL).' }),
    N('OPT_REQ', 'OPT_REQ', { total: false, tip: 'The store\'s need of the option, one round: OPT_MBQ − stock (the allocator\'s; else the listing\'s).' }),
    N('I_ROD', 'I_ROD', { total: false, tip: 'Ideal rounds of dispatch of the option at the store (the allocator\'s; else the listing\'s). The listing\'s all-rounds need OPT_REQ_ROD = OPT_MBQ × I_ROD − stock.' }),
    N('SZ_REQ', 'SZ_REQ', { tip: 'Σ size need of the option at the store (allocator).' }),
    N('SHIP_QTY', 'SHIP'), N('HOLD_QTY', 'HOLD'),
    N('GO', 'COULD STILL GO', { cls: 'font-semibold', tip: 'What this store could still take of the option: its asks, up to its need left in the MAJ_CAT (the grid value) and the stock left — whole pieces.' }),
    N('VARS_LEFT', 'VARIANTS', {
      total: false, sortVal: r => r.VARS_LEFT,
      render: r => <span className={r.VARS_LEFT < r.VARS_MSA ? 'text-amber-700' : ''}>{`${r.VARS_LEFT ?? 0}/${r.VARS_MSA ?? 0}`}</span>,
      tip: 'At closing: sizes (variant articles) of the option with MSA LEFT > 0 after the run / sizes with MSA at run time, every RDC.' }),
    N('SIZES', 'SIZES SHIPPED', {
      total: false,
      tip: 'At this store: the option\'s size rows in the allocation that shipped / all of them (allocator).',
      render: r => (r.SIZES == null ? <span className="text-gray-300">—</span> : (
        <span className="inline-flex items-center gap-1">
          {r.SZ_CNT != null && r.SZ_CNT < r.SIZES && <AlertTriangle className="w-3 h-3 text-amber-500" />}
          {`${r.SIZES_SHIPPED}/${r.SIZES}`}
          {r.SZ_CNT != null && r.SZ_CNT < r.SIZES && <span className="text-[10px] text-amber-600">({r.SZ_CNT} sz)</span>}
        </span>
      )),
    }),
  ], [tips]) // eslint-disable-line react-hooks/exhaustive-deps
  const openOptRef = useRef(null)
  openOptRef.current = (r) => { const k = `${r.GEN_ART_NUMBER}|${r.CLR}`; setSOpt(x => (x === k ? '' : k)) }
  const sOptRow = sOpt ? withAge((opts?.items || []).find(o => `${o.GEN_ART_NUMBER}|${o.CLR}` === sOpt)
    || { GEN_ART_NUMBER: sOpt.split('|')[0], CLR: sOpt.split('|').slice(1).join('|') }) : null
  const optRows = useMemo(() => (opts?.items || [])
    .filter(o => (!needOnly || Number(o.OPT_REQ || 0) > 0) && (!leftOnly || Number(o.LEFT || 0) > 0))
    .map(r => withAge(withRdc(r))), [opts, needOnly, leftOnly])

  // Detail data
  const mjRow = detail?.mj || items.find(r => r.MAJ_CAT === mc) || null
  const detailGrids = useMemo(() => detail?.grids || [], [detail])
  // the grid tabs of both drills: only the grids with Sec-Cap on in Grid Builder (user 2026-11-27: "only those grid
  // which are Sec-Cap on in grid builder, size and option exceptional" — Options and Sizes always show); a grid
  // opened from a link (?tab= / ?stab=) keeps its tab while it is open
  const secCap = useMemo(() => new Map(grids.filter(g => g.sec_cap).map(g => [g.grid, g.sec_cap_pct])), [grids])
  const tabGrids = useMemo(() => detailGrids.filter(g => secCap.has(g.grid) || g.grid === tab), [detailGrids, secCap, tab])
  const sTabGrids = useMemo(() => detailGrids.filter(g => secCap.has(g.grid) || g.grid === sTab), [detailGrids, secCap, sTab])
  // grid tab: the value's OVER 100% from the MAJ_CAT's over-plan read ('—' until it is in)
  const overGrid = isGridTab ? overPlan[`${mc}|`]?.data?.grids?.find(g => g.GRID === tab) : null
  useEffect(() => { if (isGridTab && mc && build?.STATUS === 'DONE') ensureOverPlan(mc) }, [isGridTab, mc, build?.STATUS, ensureOverPlan])
  const gridRows = useMemo(() => {
    const rows = detailGrids.find(g => g.grid === tab)?.rows || []
    const tr = rows.reduce((s, r) => s + Number(r.REQ_OP || 0), 0)
    const tm = rows.reduce((s, r) => s + Number(r.MSA_QTY || 0), 0)
    const ov = overGrid ? Object.fromEntries(overGrid.ROWS.map(v => [v.VAL, v.OVER])) : null
    return rows.map(r => ({ ...r, REQ_MIX: tr ? r.REQ_OP / tr * 100 : null, MSA_MIX: tm ? r.MSA_QTY / tm * 100 : null,
                            OVER_100: ov ? (ov[r.GRID_VAL] ?? 0) : null }))
  }, [detailGrids, tab, overGrid])
  const stRow = stores?.find(s => s.WERKS === st)
  const planOfMc = items.find(r => r.MAJ_CAT === mc)?.PLAN_STORES
  const fillOfMc = items.find(r => r.MAJ_CAT === mc)
  const shownSet = storesGrid === 'MJ' ? storeSetOf(storeSet) : null    // a store count clicked: only those stores
  const natMc = useMemo(() => Object.fromEntries((nat?.items || []).map(r => [r.MAJ_CAT, r])), [nat])
  // the MAJ_CAT's MSA left (every RDC) and its options left on every store row (user 2026-11-26: "total msa including all
  // rdc. same values repeat"), and the part of it that fits the store (checked grids)
  const mjExtra = useCallback((r) => {
    const o = optRem.status === 'ready' ? (optRem.byMc[mc] || {}) : null
    const f = stFits.status === 'ready' ? (stFits.by[r.WERKS] || {}) : null
    return { ...r, MC_MSA_REM: natMc[mc]?.MSA_REM ?? 0,
             ...(o ? { REM_OPTS: o.OPTS || 0, REM_OPTS_OK: o.OPTS_OK || 0, REM_LEFT_OK: o.LEFT_OK || 0, REM_COVER_OK: o.CAN_COVER_OK || 0 } : {}),
             ...(f ? { ST_MSA_REM: f.MSA_REM || 0, ST_OPTS_LEFT: f.OPTS_LEFT ?? null, ST_OPTS_OK: f.OPTS_OK ?? null, ST_REM_KEYS: f.REM_KEYS || [] } : {}) }
  }, [stFits, optRem, natMc, mc])
  const storesX = useMemo(() => {
    if (storesGrid !== 'MJ') return stores
    const x = withXs(stores, xsMcStores, r => r.WERKS)
    return x && x.map(mjExtra)
  }, [stores, storesGrid, xsMcStores, mjExtra])
  // store drill: the store's MAJ_CAT row (the Stores tab's, else read for it alone) with the same additions
  const stMjRow = useMemo(() => {
    if (!st) return null
    if (storesGrid === 'MJ') return storesX?.find(s => s.WERKS === st) || null
    const own = stMjOwn[stKey]
    return own ? mjExtra(withXs([own], xsMcStores, r => r.WERKS)[0]) : null
  }, [st, storesGrid, storesX, stMjOwn, stKey, xsMcStores, mjExtra])
  // the store's grids (GET /size-fit/store-grids): per grid values short / all, per value its MSA at the run / left
  // and options left passing the TBL size check — joined onto the grid tab's value rows
  const stGrids = st && mc ? whyCtx.storeGrids[`${mc}|${st}`] : null
  const stGridOf = (g) => (stGrids?.status === 'ready' ? stGrids.data.grids.find(x => x.GRID === g) : null)
  const sGrid = sIsGrid ? stGridRows[sGridKey] : null
  // store drill, Sizes tab: the store's size rows of the MAJ_CAT's size plan (GET /size-fit/national, sz_stores) with
  // each size's MSA at the run / left over every RDC (the same on every store, as MSA REM)
  const natD = natOpt[natKey]?.status === 'ready' ? natOpt[natKey].data : null
  const sSizeRows = useMemo(() => {
    if (!natD || !st || sTab !== 'SIZES') return []
    const f = natD.sz_fields || []
    const bySz = Object.fromEntries((natD.sizes || []).map(z => [szKey(z.SZ), z]))
    return (natD.sz_stores || []).filter(x => x[0] === st).map(x => {
      const r = Object.fromEntries(f.map((k, i) => [k, x[i]]))
      const z = bySz[szKey(r.SZ)] || {}
      return { ...r, SHARE_PCT: (r.SHARE || 0) * 100, SRC_L: SZ_SRC[r.SRC] || r.SRC, SZ_MSA: z.MSA ?? null, SZ_LEFT: z.LEFT ?? null, SZ_OPTS: z.OPTIONS ?? null }
    })
  }, [natD, st, sTab])
  const sGridRows = useMemo(() => {
    if (!sGrid?.rows) return []
    const sg = stGrids?.status === 'ready' ? stGrids.data.grids.find(x => x.GRID === sTab) : null
    const byVal = sg ? Object.fromEntries((sg.ROWS || []).map(v => [String(v.VAL ?? '').toUpperCase(), v])) : null
    return sGrid.rows.map(r => {
      const v = byVal ? byVal[String(r.GRID_VAL ?? '').toUpperCase()] : null
      return { ...r, ...(byVal ? { SG_MSA: v ? v.MSA : null, SG_MSA_LEFT: v ? Math.max(v.MSA_LEFT || 0, 0) : null,
        OPTS_OK: v?.OPTS_OK ?? null, OPTS_LEFT: v?.OPTS_LEFT ?? null, REM_KEYS: v?.REM_KEYS || [] } : {}) }
    })
  }, [sGrid, stGrids, sTab])
  // store view (MJ): + the MAJ_CAT's MSA left after the run and its options left passing the TBL size check (user 2026-11-26)
  const storeRowsX = useMemo(() => {
    if (svGrid !== 'MJ') return storeRows
    const x = withXs(storeRows, xsWerks, r => r.MAJ_CAT)
    return x && x.map(r => {
      const o = optRem.status === 'ready' ? (optRem.byMc[r.MAJ_CAT] || {}) : null
      return { ...r, MC_MSA_REM: natMc[r.MAJ_CAT]?.MSA_REM ?? 0,
               ...(o ? { REM_OPTS: o.OPTS || 0, REM_OPTS_OK: o.OPTS_OK || 0, REM_LEFT_OK: o.LEFT_OK || 0, REM_COVER_OK: o.CAN_COVER_OK || 0 } : {}) }
    })
  }, [storeRows, svGrid, xsWerks, natMc, optRem])

  const notBuilt = build && build.STATUS !== 'DONE'

  return (
    <WhyCtx.Provider value={whyCtx}>
    {fullCard && <FullCardHost fc={fullCard} onClose={closeFull} />}
    <div className="space-y-3">
      {whyStack.length > 0 && <WhyModal stack={whyStack} setStack={setWhyStack} batchId={batchId} />}
      {stockScopeOpen && <StockModal scope={stockScopeOpen} onClose={() => setStockScopeOpen(null)} batchId={batchId} />}
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          <Scale className="w-6 h-6 text-indigo-600" />
          <div>
            <h1 className="text-xl font-semibold text-gray-900">MSA vs Alloc Review <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">What the run had (MBQ, stock, requirement, MSA) against what it shipped and what is still short. Hover a column name for its formula.</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {backTo && (
            <button onClick={() => navigate(backTo)} title={`Back to Reports › ${backName}, where you came from`}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 text-sm rounded-md border border-indigo-300 text-indigo-700 bg-white hover:bg-indigo-50">
              <ArrowLeft className="w-4 h-4" /> Back to {backName}
            </button>
          )}
          <button onClick={() => navigate(mc ? `/reports/grid-hierarchy?tab=bygrid&mc=${encodeURIComponent(mc)}` : '/reports/grid-hierarchy')}
                  title={mc ? `Grid Hierarchy › By grid for ${mc}: need and MSA stock per grid value, and the grid flags` : 'Reports › Grid Hierarchy'}
                  className="inline-flex items-center gap-1 px-2.5 py-1.5 text-sm rounded-md border border-gray-300 bg-white hover:bg-gray-50">
            <Columns3 className="w-4 h-4" /> Grid Hierarchy{mc ? ` · ${mc}` : ''}
          </button>
          <select value={batchId} onChange={e => { setBatchId(e.target.value); closeDetail() }}
                  className="border border-gray-300 rounded-md text-sm px-2 py-1.5 bg-white max-w-[420px]">
            {batches.map(b => (
              <option key={b.BATCH_ID} value={b.BATCH_ID}>
                {b.BATCH_ID} · {SNAP_STYLE[b.SNAPSHOT] || b.SNAPSHOT} · growth {Math.round(b.GROWTH_PCT || 100)}% · {b.MAJCATS} MAJ_CATs{b.BUILD_STATUS === 'DONE' ? '' : b.BUILD_STATUS === 'RUNNING' ? ' · generating' : ' · no review'}
              </option>
            ))}
          </select>
          <button onClick={() => loadNational()} className="p-1.5 border border-gray-300 rounded-md bg-white hover:bg-gray-50" title="Refresh">
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
          </button>
          {acc.export && level !== 'excess' && (
            <button onClick={() => doExport(level === 'store' ? 'store-view' : 'national')} disabled={notBuilt || (level === 'store' && !werks)}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 text-sm rounded-md bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50">
              <Download className="w-4 h-4" /> Excel
            </button>
          )}
        </div>
      </div>

      {/* Which session this page shows */}
      {batch && isReadySession(batch) && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-600">
          <span>
            Session <span className="font-mono text-gray-800">{batch.BATCH_ID}</span>
            {' · run '}{fmtDateTime(batch.CREATED_AT, { seconds: false })}
            {batch.BUILT_AT ? <> · review ready {fmtDateTime(batch.BUILT_AT, { seconds: false })}</> : null}
            {batch === lastReady ? ' · last approved session' : ''}
          </span>
          {newerBuilding && batch === lastReady && (
            <span className="text-indigo-700">
              A newer approved session ({newerBuilding.BATCH_ID}) is still being prepared. Pick it from the list once its review is ready.
            </span>
          )}
        </div>
      )}

      {/* Build banner */}
      {build && build.STATUS === 'RUNNING' && (
        <div className="flex items-center gap-2 text-sm bg-indigo-50 text-indigo-800 border border-indigo-100 rounded-md px-3 py-2">
          <Loader2 className="w-4 h-4 animate-spin" /> This run's review is being generated ({build.STEP || 'starting'}). It takes a few minutes; this page refreshes when it's done.
        </div>
      )}
      {build && (build.STATUS === 'NOT_BUILT' || build.STATUS === 'FAILED') && (
        <div className="flex flex-wrap items-center gap-2 text-sm bg-amber-50 text-amber-900 border border-amber-100 rounded-md px-3 py-2">
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span className="flex-1 min-w-[240px]">
            {build.STATUS === 'FAILED' ? <>Generating this run's review failed: {build.ERROR_MSG}</>
              : batch?.SNAPSHOT === 'NONE' ? <>No review for this batch, and its snapshot has been purged, so it can't be generated.</>
              : batch?.SNAPSHOT === 'PARKED' ? <>No review yet. This run is parked: its review is generated automatically when it is approved, or generate it now.</>
              : batch?.SNAPSHOT === 'REJECTED' ? <>No review for this batch. The run was rejected; generate it if you want to review it.</>
              : <>No review for this batch. Reviews are generated automatically when a run is approved; this one was approved before that, or on a server without this report.</>}
          </span>
          {batch?.SNAPSHOT !== 'NONE' && acc.run && (
            <button onClick={generate} disabled={starting}
                    title="Builds this batch's review in the background (a few minutes). Product master and Grid Builder are read as they are now."
                    className="inline-flex items-center gap-1 px-2.5 py-1 text-sm rounded-md bg-amber-600 text-white hover:bg-amber-700 disabled:opacity-50">
              {starting ? <Loader2 className="w-4 h-4 animate-spin" /> : <Play className="w-4 h-4" />}
              {build.STATUS === 'FAILED' ? 'Generate again' : 'Generate review'}
            </button>
          )}
        </div>
      )}

      {/* Pre-build of the review parts: waits while a listing runs; Stop */}
      {prebuilds.map(pb => (
        <div key={pb.BATCH_ID}
             className={`flex flex-wrap items-center gap-2 text-sm border rounded-md px-3 py-2 ${pb.STATUS === 'WAITING' ? 'bg-amber-50 text-amber-900 border-amber-100' : 'bg-slate-50 text-slate-700 border-slate-200'}`}>
          {pb.STATUS === 'WAITING' ? <AlertTriangle className="w-4 h-4 shrink-0" /> : <Loader2 className="w-4 h-4 animate-spin shrink-0" />}
          <span className="flex-1 min-w-[240px]">
            {pb.STATUS === 'WAITING'
              ? <>Pre-build of <span className="font-mono">{pb.BATCH_ID}</span> is waiting: listing <span className="font-mono">{pb.WAITING_FOR}</span> is running (since {String(pb.WAITING_SINCE || '').slice(11, 16)} IST). It goes on when the listing ends.</>
              : pb.STATUS === 'STOPPING'
                ? <>Pre-build of <span className="font-mono">{pb.BATCH_ID}</span> is stopping after its current part ({pb.STOP_BY}).</>
                : <>Pre-building the review parts of <span className="font-mono">{pb.BATCH_ID}</span>: {pb.DONE || 0}{pb.TOTAL ? ` of ${pb.TOTAL}` : ''} done{pb.PART ? <> · now {pb.PART}</> : null}.</>}
          </span>
          {acc.run && pb.STATUS !== 'STOPPING' && (
            <button onClick={() => stopPrebuild(pb)} disabled={pbStopping}
                    title="Stop the pre-build before its next part. Parts not built are worked out on first open."
                    className="inline-flex items-center gap-1 px-2.5 py-1 text-sm rounded-md border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 disabled:opacity-50">
              {pbStopping ? <Loader2 className="w-4 h-4 animate-spin" /> : <Square className="w-3.5 h-3.5" />}
              Stop pre-build
            </button>
          )}
        </div>
      ))}

      {/* Level */}
      <div className="flex flex-wrap items-center gap-3">
        <div className="inline-flex rounded-md border border-gray-300 overflow-hidden text-sm">
          {[['national', 'National', Globe], ['store', 'Store', Store], ['excess', 'Excess / GRT', PackageMinus]].map(([v, l, Icon]) => (
            <button key={v} onClick={() => setLevel(v)}
                    className={`inline-flex items-center gap-1 px-3 py-1.5 ${level === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>
              <Icon className="w-3.5 h-3.5" />{l}
            </button>
          ))}
        </div>
        {build?.STATUS === 'DONE' && (
          <span className="text-[11px] text-gray-400 ml-auto">
            Snapshot: {build.REM_SRC?.toLowerCase()} · MSA: {build.MSA_SRC?.toLowerCase()} · growth {growth}% · built {build.FINISHED_AT?.replace('T', ' ').slice(0, 16)} in {Math.round(build.DURATION_SEC || 0)} s
          </span>
        )}
      </div>

      {level === 'national' && !notBuilt && (
        <>
          {/* KPI cards — click to filter */}
          {/* One line: the cards share the width; a narrow window scrolls the row sideways */}
          <div className="flex gap-1.5 overflow-x-auto pb-0.5">
            {FOCUS.map(d => {
              const v = kpi[d.k]
              const sub = d.id === 'req' ? `MBQ@${growth}% − stock`
                : d.id === 'ship' ? (kpi.MSA_QTY ? `${pct(kpi.SHIP_QTY / kpi.MSA_QTY * 100)} of MSA` : '')
                : d.id === 'msarem' ? (kpi.MSA_QTY ? `${pct(kpi.MSA_REM / kpi.MSA_QTY * 100)} of MSA` : '')
                : d.id === 'reqrem' ? (kpi.REQ_OP ? `${pct(kpi.REQ_REM / kpi.REQ_OP * 100)} of opening` : '')
                : d.id === 'short' ? 'store × MAJ_CAT'
                : d.id === 'left' ? 'MSA left > 50% of req left'
                : d.id === 'fill' ? `store × MAJ_CAT · fill ${pct(kpi.FILL_PCT)}` : ''
              return (
                <KpiCard key={d.id} def={d} value={kfmt(v)} sub={sub}
                         n={kpiBase.filter(d.test).length} active={focus === d.id}
                         onClick={() => pickFocus(d)} tip={tips[d.k] || tips.PARAMETER} />
              )
            })}
          </div>

          {/* PARAMETER chart + bucket cards — its own National / Segment-wise and SEG / DIV */}
          <ParameterPanel tips={tips} panels={chartPanels} cards={bucketData} splitBy={splitBy}
                          selected={bucket} onPick={pickBucket}
                          caption={`PARAMETER mix · MSA left ÷ req left (MJ) · ${batchId} · ${splitBy ? `by ${splitBy}` : 'national'}${chartSel.seg ? ` · SEG ${chartSel.seg}` : ''}${chartSel.div ? ` · DIV ${chartSel.div}` : ''}`}
                          fileName={`msa_vs_alloc_${batchId}_parameter${splitBy ? `_by_${splitBy.toLowerCase()}` : ''}${chartSel.seg ? `_${chartSel.seg}` : ''}${chartSel.div ? `_${chartSel.div}` : ''}`}
                          controls={(
                            <>
                              <span className="inline-flex rounded border border-gray-200 overflow-hidden text-[11px]">
                                {[['national', 'National'], ['seg', 'Segment-wise']].map(([v, l]) => (
                                  <button key={v} onClick={() => setChartSel(c => ({ ...c, mode: v }))}
                                          className={`px-2 py-0.5 ${chartSel.mode === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
                                ))}
                              </span>
                              <select value={chartSel.seg} title="SEG of the chart (the table below is not affected)"
                                      onChange={e => setChartSel(c => ({ ...c, seg: e.target.value, div: '' }))}
                                      className={`border rounded-md px-2 py-0.5 text-xs ${chartSel.seg ? 'border-indigo-400 bg-indigo-50 text-indigo-800' : 'border-gray-300 bg-white'}`}>
                                <option value="">All SEG</option>{chartSegs.map(d => <option key={d}>{d}</option>)}
                              </select>
                              <select value={chartSel.div} title="DIV of the chart (the table below is not affected)"
                                      onChange={e => setChartSel(c => ({ ...c, div: e.target.value }))}
                                      className={`border rounded-md px-2 py-0.5 text-xs ${chartSel.div ? 'border-indigo-400 bg-indigo-50 text-indigo-800' : 'border-gray-300 bg-white'}`}>
                                <option value="">All DIV</option>{chartDivs.map(d => <option key={d}>{d}</option>)}
                              </select>
                              {splitBy && <span className="text-[11px] text-gray-400">one chart per {splitBy}</span>}
                            </>
                          )} />

          {/* The module: the MAJ_CAT table, its drill and the store drill — one full screen for all of them (every
              table's Full screen inside takes the module; Esc or Exit full screen leaves it) */}
          <GhFullHost.Provider value={modHost}>
          {/* full screen: no margin (the page's space-y would push a fixed box down and show the header above it) */}
          <div ref={modRef} className={modFull ? 'fixed inset-0 z-[55] bg-white overflow-auto px-3 pb-3 space-y-3' : 'space-y-3'}
               style={modFull ? { margin: 0 } : undefined}>
          {modFull && (
            <div className="sticky top-0 z-20 -mx-3 px-3 py-1.5 bg-indigo-600 text-white flex flex-wrap items-center gap-x-2 gap-y-1 text-xs shadow">
              <Maximize2 className="w-3.5 h-3.5" />
              <span className="font-semibold">MSA vs Alloc Review · full screen</span>
              <span className="text-indigo-100">{batchId}{mc ? ` · ${mc}` : ''}{mc && st ? ` · store ${st}` : ''} — a MAJ_CAT and then a store open in their own windows on top; Esc goes back one window</span>
              <button onClick={() => setModFull(false)} title="Back to the page (Esc)"
                      className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
                <Minimize2 className="w-3.5 h-3.5" /> Exit full screen
              </button>
            </div>
          )}
          {/* Filters of the table */}
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="inline-flex rounded-md border border-gray-300 overflow-hidden text-xs">
              {[['tree', 'Tree view', ListTree], ['drill', 'Drill-through', MousePointerClick]].map(([v, l, Icon]) => (
                <button key={v} onClick={() => setTview(v)}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 ${tview === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
                  <Icon className="w-3.5 h-3.5" />{l}
                </button>
              ))}
            </span>
            <div className="relative">
              <Search className="w-3.5 h-3.5 text-gray-400 absolute left-2 top-1.5" />
              <input value={scope.q} onChange={e => setScope(s => ({ ...s, q: e.target.value }))} placeholder="MAJ_CAT"
                     className="border border-gray-300 rounded-md pl-7 pr-6 py-1 text-xs w-44" />
              {scope.q && <button onClick={() => setScope(s => ({ ...s, q: '' }))} className="absolute right-1.5 top-1.5 text-gray-400"><X className="w-3.5 h-3.5" /></button>}
            </div>
            <label className="inline-flex items-center gap-1 text-xs text-gray-600" title="Also show MAJ_CATs with no requirement and nothing shipped">
              <input type="checkbox" checked={includeZero} onChange={e => setIncludeZero(e.target.checked)} /> Include MAJ_CATs without requirement
            </label>
            {(focusDef || bucket || scoped) && (
              <span className="inline-flex flex-wrap items-center gap-1.5 text-xs">
                {focusDef && <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">{focusDef.label}: {focusDef.what}<button onClick={() => setFocus('')}><X className="w-3 h-3" /></button></span>}
                {bucket && <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">PARAMETER {bucket}<button onClick={() => setBucket('')}><X className="w-3 h-3" /></button></span>}
                {SCOPE_LEVELS.filter(([k]) => scope[k]).map(([k, l]) => (
                  <span key={k} className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">{l} {scope[k]}
                    <button onClick={() => setScopeLevel(k, '')}><X className="w-3 h-3" /></button></span>
                ))}
                <button onClick={clearAll} className="text-indigo-600 hover:underline">Clear all</button>
              </span>
            )}
            <span className="text-xs text-gray-400 ml-auto">{fmt(viewRows.length)} of {fmt(items.length)} MAJ_CATs · click a MAJ_CAT for its grids, stores and options</span>
            {!modFull && (
              <button onClick={() => setModFull(true)} title="Full screen: the MAJ_CAT table with its drill and the store drill (Esc to leave)"
                      className="inline-flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded-md bg-white hover:bg-gray-50">
                <Maximize2 className="w-3.5 h-3.5" /> Full screen
              </button>
            )}
          </div>

          {loading && !nat ? <Loading text="Loading…" /> : (
            tview === 'tree' ? (
              <TreeTable key={`tree|${batchId}|${includeZero}`} tableId="national" rows={viewRows} columns={treeCols} sort={sort}
                         onSort={(k) => setSort(s => s.k === k ? { k, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { k, dir: 'desc' })}
                         onLeaf={openMajcat} activeLeaf={mc} narrowed={!!(focusDef || bucket || scoped)}
                         csvName={`msa_vs_alloc_${batchId}_national_tree`}
                         maxHeight={mc && !modFull ? '38vh' : modFull ? 'calc(100vh - 150px)' : 'calc(100vh - 300px)'} />
            ) : (
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-1 text-xs">
                  {crumbs.map((c, i) => (
                    <span key={i} className="inline-flex items-center gap-1">
                      {i > 0 && <ChevronRight className="w-3 h-3 text-gray-300" />}
                      {c.go && i < crumbs.length - 1
                        ? <button onClick={c.go} className="text-indigo-700 hover:underline">{c.l}</button>
                        : <span className="font-semibold text-gray-800">{c.l}</span>}
                    </span>
                  ))}
                  {nextLevel !== 'MAJ_CAT' && (
                    <span className="inline-flex rounded-md border border-gray-300 overflow-hidden ml-2">
                      {[[false, `By ${nextLevel}`, `One level at a time: ${nextLevel} rows`], [true, `MAJ_CAT · ${fmt(viewRows.length)}`, 'Skip to every MAJ_CAT of this level']].map(([v, l, t]) => (
                        <button key={l} onClick={() => setDrillMc(v)} title={t}
                                className={`px-2 py-0.5 ${drillMc === v ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
                      ))}
                    </span>
                  )}
                  <span className="text-gray-400 ml-2">
                    {drillLevel === 'MAJ_CAT' ? 'click a MAJ_CAT to open its grids, stores and options' : `by ${drillLevel} · click a row to open its ${drillLevel === 'SEG' ? 'DIV' : drillLevel === 'DIV' ? 'SUB_DIV' : 'MAJ_CAT'}s, or its MAJ_CATs count to skip to them`}
                  </span>
                </div>
                <ReviewTable key={`drill|${batchId}|${includeZero}|${drillLevel}|${nextLevel}|${sort.k}|${sort.dir}`} tableId="national" rows={drillRows} columns={drillCols}
                             onRowClick={r => (r._group ? drillTo(r.MAJ_CAT) : openMajcat(r))}
                             rowKey={r => r.MAJ_CAT} activeKey={drillLevel === 'MAJ_CAT' ? mc : null}
                             unit={drillLevel === 'MAJ_CAT' ? 'MAJ_CATs' : `${drillLevel}s`}
                             totals={n => `All · ${n} ${drillLevel === 'MAJ_CAT' ? 'MAJ_CATs' : `${drillLevel}s`}`}
                             defaultSort={sort} csvName={`msa_vs_alloc_${batchId}_national_${drillLevel.toLowerCase()}`}
                             maxHeight={mc && !modFull ? '38vh' : modFull ? 'calc(100vh - 190px)' : 'calc(100vh - 320px)'} emptyText="No MAJ_CATs for these filters" />
              </div>
            )
          )}

          {/* MAJ_CAT detail — below the table; in full screen its own window on top, the store's on top of that
              (user 2026-11-27: "in case of full screen and click on maj_cat than open new model next one and when click
              on that than same open in new model … in normal without full screen same no change") */}
          {mc && (() => {
            const mcBody = (
            <>
              <div className="flex flex-wrap items-center gap-1.5 text-sm">
                {mjRow && pathOf(mjRow).map((p, i) => (
                  <span key={i} className="inline-flex items-center gap-1.5 text-gray-500">{p}<ChevronRight className="w-3.5 h-3.5 text-gray-300" /></span>
                ))}
                <span className="font-semibold text-gray-900">{mc}</span>
                {mjRow?.STATUS && <span className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-600">{mjRow.STATUS}</span>}
                {mjRow && <Chip text={mjRow.PARAMETER} map={PARAM_STYLE} />}
                {mjRow?.STOCK_LEFT_SHORT ? <span className="inline-flex items-center gap-1 text-[11px] text-amber-700"><AlertTriangle className="w-3.5 h-3.5" />stock left while stores are short</span> : null}
                <button onClick={closeDetail} className="ml-auto p-1 text-gray-400 hover:text-gray-700" title="Close"><X className="w-4 h-4" /></button>
              </div>

              {mjRow && (
                <div className="grid grid-cols-3 sm:grid-cols-6 xl:grid-cols-12 gap-1.5">
                  <Stat label="Stores" tip={tips.STORES} value={kfmt(mjRow.STORES)}
                        sub={`${planOfMc != null ? `${kfmt(planOfMc)} planned · ` : ''}${kfmt(mjRow.STORES_SHORT)} short`} />
                  <Stat label="DISP_Q" tip={tips.DISP_Q} value={kfmt(mjRow.DISP_Q)} />
                  <Stat label={`MBQ@100% → ${growth}%`} tip={tips.MBQ} value={kfmt(mjRow.MBQ)} sub={`from ${kfmt(mjRow.MBQ_ORIG)}`} />
                  <Stat label="OP_STK" tip={tips.OP_STK} value={<OpStkCell r={mjRow} kind="nat" grid="MJ" />} />
                  <Stat label={`REQ@100% → REQ_OP`} tip={tips.REQ_OP} value={kfmt(mjRow.REQ_OP)} sub={`from ${kfmt(mjRow.REQ_ORIG)}`} />
                  <Stat label="MSA" tip={tips.MSA_QTY} value={kfmt(mjRow.MSA_QTY)} />
                  <Stat label="Ship" tip={tips.SHIP_QTY} value={kfmt(mjRow.SHIP_QTY)} sub={`RL ${kfmt(mjRow.SHIP_RL)} · TBC ${kfmt(mjRow.SHIP_TBC)} · TBL ${kfmt(mjRow.SHIP_TBL)}`} />
                  <Stat label="Hold" tip={tips.HOLD_QTY} value={kfmt(mjRow.HOLD_QTY)} />
                  <Stat label="Ship %" tip={tips.SHIP_PCT} value={pct(mjRow.SHIP_PCT ?? (mjRow.MSA_QTY ? mjRow.SHIP_QTY / mjRow.MSA_QTY * 100 : null))} />
                  <Stat label="MSA left" tip={tips.MSA_REM} value={<MsaRemCell r={mjRow} grid="MJ" />} />
                  <Stat label="MJ_REQ_REM" tip={tips.REQ_REM} value={kfmt(mjRow.REQ_REM)}
                        sub={[mjRow.REQ_OP ? `${pct(mjRow.REQ_REM / mjRow.REQ_OP * 100)} of REQ_OP` : '',
                              fillOfMc?.FILL_PCT != null ? `fill ${pct(fillOfMc.FILL_PCT)} · ${kfmt(fillOfMc.FILL_LOW)} stores <${FILL_MIN}%` : ''].filter(Boolean).join(' · ')} />
                  <Stat label="Options" tip={tips.OPTS_LISTED} value={`${kfmt(mjRow.OPTS_SHIPPED)} / ${kfmt(mjRow.OPTS_LISTED)}`} sub="shipped / listed" />
                </div>
              )}

              {/* Tabs: stores + one per grid */}
              <div className="flex flex-wrap gap-1 border-b border-gray-200">
                {[{ grid: 'STORES', label: 'Stores', n: mjRow?.STORES },
                  { grid: '_OPTIONS', label: NAT_TABS._OPTIONS, n: natOpt[natKey]?.data?.options?.length },
                  { grid: '_SIZES', label: NAT_TABS._SIZES, n: natOpt[natKey]?.data?.sizes?.length },
                  ...tabGrids.map(g => ({ grid: g.grid, label: g.grid, n: g.rows.length,
                    tip: secCap.has(g.grid) ? `Sec-Cap on in Grid Builder (${secCap.get(g.grid) ?? '—'}%)` : 'Sec-Cap off in Grid Builder — open from a link' }))].map(t => (
                  <button key={t.grid} onClick={() => pickTab(t.grid)} title={t.tip || undefined}
                          className={`px-3 py-1.5 text-xs -mb-px border-b-2 ${tab === t.grid ? 'border-indigo-600 text-indigo-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
                    {t.label} <span className="text-[10px] text-gray-400">{t.n != null ? fmt(t.n) : ''}</span>
                  </button>
                ))}
                {detailLoading && <Loader2 className="w-3.5 h-3.5 animate-spin text-gray-400 self-center ml-2" />}
              </div>

              {/* Options / Sizes of the MAJ_CAT, every RDC */}
              {isNatTab && <NationalOptions state={natOpt[natKey]} by={tab === '_OPTIONS' ? 'option' : 'size'} mc={mc} batchId={batchId} />}

              {/* Grid tab: values of the grid */}
              {isGridTab && (
                <ReviewTable key={`gv|${batchId}|${mc}|${tab}`} tableId="values" rows={gridRows} columns={valueCols(tab)}
                             onRowClick={pickValue} rowKey={r => r.GRID_VAL} activeKey={gv} unit="values"
                             totals={n => `Total · ${n} values`} defaultSort={{ k: 'REQ_OP', dir: 'desc' }}
                             csvName={`msa_vs_alloc_${batchId}_${mc}_${tab}`} maxHeight={gv != null ? '30vh' : '45vh'}
                             emptyText={detailLoading ? 'Loading…' : `No ${tab} rows for ${mc}`} />
              )}

              {/* Stores (of the MAJ_CAT, or of the picked value) */}
              {storesReady && (
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span className="font-medium">{mc}</span>
                    {isGridTab && <><ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="font-medium">{tab} {gv}</span></>}
                    <ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="text-gray-600">stores</span>
                    {stores && !(onlyStore && st) && !shownSet && (
                      <span className="text-xs text-gray-400">{fmt(stores.length)} stores ·{' '}
                        {storesGrid === 'MJ' ? (
                          <>
                            {[['plan', 'planned', stores.filter(s => Number(s.DISP_Q) > 0).length], ['short', 'short', stores.filter(s => SHORT_STATUS.includes(s.STORE_STATUS)).length],
                              ['over', 'shipped over 100%', stores.filter(s => Number(s.OVER_100) > 0).length]].map(([sf, l, n], i) => (
                              <Fragment key={sf}>{i > 0 && ' · '}
                                {n > 0 ? <button onClick={() => setStoreSet(sf)} title={`Show only the ${l} stores`}
                                                 className="text-indigo-600 underline decoration-dotted underline-offset-2 hover:decoration-solid">{fmt(n)} {l}</button>
                                  : `0 ${l}`}
                              </Fragment>
                            ))}
                          </>
                        ) : `${fmt(stores.filter(s => s.MJ_REQ_REM > 0).length)} short`}
                        {' '}· click a store for its grids and options</span>
                    )}
                    {stores && shownSet && !(onlyStore && st) && (
                      <span className="inline-flex flex-wrap items-center gap-2 text-xs">
                        <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200">Only {shownSet.label} · {fmt(stores.filter(shownSet.test).length)} of {fmt(stores.length)}</span>
                        <button onClick={() => setStoreSet('')} className="text-indigo-600 hover:underline">Show all {fmt(stores.length)} stores</button>
                      </span>
                    )}
                    {stores && onlyStore && st && (
                      <span className="inline-flex flex-wrap items-center gap-2 text-xs">
                        <span className="px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200">Only store {st}{backName ? ` · from ${backName}` : ''}</span>
                        <button onClick={() => setOnlyStore(false)} className="text-indigo-600 hover:underline">Show all {fmt(stores.length)} stores</button>
                      </span>
                    )}
                    {backTo && (
                      <button onClick={() => navigate(backTo)} title={`Back to Reports › ${backName}, where you came from`}
                              className="inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded-md border border-indigo-300 text-indigo-700 bg-white hover:bg-indigo-50">
                        <ArrowLeft className="w-3.5 h-3.5" /> Back to {backName}
                      </button>
                    )}
                    {acc.export && (
                      <button onClick={() => doExport('stores')} disabled={!stores?.length}
                              className="ml-auto inline-flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded-md bg-white hover:bg-gray-50 disabled:opacity-50">
                        <Download className="w-3.5 h-3.5" /> Stores Excel
                      </button>
                    )}
                  </div>
                  {storesLoading ? (
                    <Loading text={`Loading stores${storesGrid === 'MJ' ? '' : ` (first open of a ${storesGrid} drill reads the run's snapshot — up to half a minute)`}…`} />
                  ) : (
                    <ReviewTable key={`st|${batchId}|${storesGrid}|${mc}|${gv}`} tableId="stores"
                                 rows={onlyStore && st ? (storesX || []).filter(s => s.WERKS === st)
                                   : shownSet ? (storesX || []).filter(shownSet.test) : (storesX || [])} columns={storeCols('WERKS', storesGrid)}
                                 onRowClick={pickStore} rowKey={r => r.WERKS} activeKey={st} unit="stores"
                                 totals={n => `Total · ${n} stores`} defaultSort={{ k: 'MJ_REQ_REM', dir: 'desc' }} cap={600}
                                 csvName={`msa_vs_alloc_${batchId}_${storesGrid}_${mc}${storesGrid === 'MJ' ? '' : '_' + gv}_stores`}
                                 maxHeight={modFull ? '62vh' : st ? '30vh' : '50vh'} />
                  )}
                </div>
              )}
              {isGridTab && gv == null && (
                <div className="text-xs text-gray-400">Click a {tab} value for its stores.</div>
              )}

            </>
            )
            // the store's option size by size: under its options table, or (full screen) a window over the store's
            const optSizesBlock = storesReady && st && sOpt ? (
              <StoreOptionSizes state={optSizes[osKey]} opt={sOptRow} st={st} mine={opts?.rdc} onClose={() => setSOpt('')}
                                maxHeight={modFull ? 'calc(100vh - 160px)' : '45vh'} />
            ) : null
            // Store drill — the MAJ_CAT drill's pattern for one store: its cards, then Options, Sizes and one tab per grid
            const storeDrill = !(storesReady && st) ? null : (() => {
                const r = stMjRow
                const name = r?.ST_NAME || stRow?.ST_NAME || storeNames[st] || ''
                const optionsBlock = (
                  <div className="space-y-2">
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                      <span className="font-medium">{st}</span>
                      {optGrid !== 'MJ' && <><ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="font-medium">{optGrid} {optVal}</span></>}
                      <ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="text-gray-600">options</span>
                      {opts?.items && <span className="text-xs text-gray-400">{fmt(opts.items.length)} MSA options · all RDCs · {fmt(opts.items.filter(o => o.AT === 'ALLOC').length)} in allocation here</span>}
                      <label className="inline-flex items-center gap-1 text-xs text-gray-700 ml-2 cursor-pointer"
                             title="Ticked: only the options this store needs (OPT_REQ > 0).">
                        <input type="checkbox" checked={needOnly} onChange={() => setNeedOnly(v => !v)} />
                        Only options this store needs (OPT_REQ &gt; 0)
                      </label>
                      <label className="inline-flex items-center gap-1 text-xs text-gray-700 cursor-pointer"
                             title="Ticked: only options with MSA LEFT > 0 after the run (all RDCs). Untick both boxes for every MSA option.">
                        <input type="checkbox" checked={leftOnly} onChange={() => setLeftOnly(v => !v)} />
                        MSA LEFT &gt; 0
                      </label>
                    </div>
                    {optsLoading ? <Loading text="Loading options…" /> : (
                      <ReviewTable key={`op|${batchId}|${optGrid}|${mc}|${optVal}|${st}`} tableId="store-msa-options" rows={optRows}
                                   columns={optCols(opts?.rdcs, opts?.rdc, opts?.age_date)} rowKey={o => `${o.GEN_ART_NUMBER}|${o.CLR}`} activeKey={sOpt} unit="options"
                                   totals={n => `Total · ${n} options`}
                                   csvName={`msa_vs_alloc_${batchId}_${st}_${mc}${optGrid !== 'MJ' ? `_${optGrid}_${optVal}` : ''}_options`} defaultSort={{ k: 'LEFT', dir: 'desc' }}
                                   cap={3000} maxHeight={modFull ? '70vh' : '55vh'}
                                   emptyText={opts?.error ? `Not available: ${opts.error}` : needOnly || leftOnly ? 'No option passes the ticked filters — untick them to see every MSA option' : 'No MSA options here'} />
                    )}
                    {!modFull && optSizesBlock && <div ref={optSizesRef} className="scroll-mt-2">{optSizesBlock}</div>}
                  </div>
                )
                const sg = sIsGrid ? stGridOf(sTab) : null
                const sizeCols = [
                  { k: 'SZ', l: 'SIZE', cls: 'font-medium text-indigo-700', render: z => (z._group ? '' : z.SZ || '—') },
                  { k: 'SHARE_PCT', l: 'SIZE CONT %', num: true, pct: true, total: false, tip: SZ_CONT_TIP },
                  { k: 'SRC_L', l: 'CONT FROM', tip: 'Where the size CONT comes from: the store\'s Master_CONT_SZ row, else the company (CO) row.' },
                  { k: 'DISP_Q', l: 'DISP_Q', num: true, tip: 'ROUND(the store\'s MAJ_CAT DISP_Q × size CONT).' },
                  { k: 'MBQ_ORIG', l: 'MBQ@100%', num: true, tip: SZ_CONT_TIP },
                  { k: 'MBQ', l: `MBQ@${growth}%`, num: true, tip: `ROUND(size MBQ@100% × ${growth}%).` },
                  { k: 'STK', l: 'STOCK', num: true, tip: 'Store stock of the size (size grid ARS_GRID_MJ_SZ).' },
                  { k: 'REQ_ORIG', l: 'REQ@100%', num: true }, { k: 'REQ_OP', l: 'REQ_OP', num: true },
                  { k: 'SHIP_QTY', l: 'SHIP', num: true }, { k: 'HOLD_QTY', l: 'HOLD', num: true },
                  { k: 'REQ_REM', l: 'NEED LEFT', num: true, tip: 'MAX(REQ_OP − shipped, 0) of the size at the store.' },
                  { k: 'MJ_REQ_REM', l: 'MJ_REQ_REM', num: true, cls: 'font-semibold', render: z => q1(z.MJ_REQ_REM),
                    tip: 'The store\'s MAJ_CAT requirement left, its share in this size.' },
                  { k: 'SZ_MSA', l: 'MSA AT RUN', num: true, total: false, tip: 'MSA of the size at the run, every RDC (the MAJ_CAT\'s — the same on every store).' },
                  { k: 'SZ_LEFT', l: 'MSA LEFT', num: true, total: false, cls: 'text-emerald-700', tip: 'MSA of the size left after the run, every RDC (the MAJ_CAT\'s — the same on every store).' },
                  { k: 'SZ_OPTS', l: 'OPTIONS', num: true, total: false, tip: 'Options with MSA in this size (the MAJ_CAT\'s).' },
                ]
                return (
                  <div ref={optRef} className="border border-violet-200 rounded-lg bg-white p-3 space-y-3 scroll-mt-2">
                    <div className="flex flex-wrap items-center gap-1.5 text-sm">
                      <Store className="w-4 h-4 text-violet-600" />
                      <span className="text-gray-500">{mc}</span><ChevronRight className="w-3.5 h-3.5 text-gray-300" />
                      <span className="font-semibold text-gray-900">{st}</span>
                      {name && <span className="text-gray-700">{name}</span>}
                      {r?.ST_STATUS && <span title={ST_STATUS_TIP}><Chip text={r.ST_STATUS} map={ST_STATUS_STYLE} /></span>}
                      {(r?.RDC || stRow?.RDC) && <span className="text-xs text-gray-400">RDC {r?.RDC || stRow?.RDC}</span>}
                      {r?.STORE_STATUS && <Chip text={r.STORE_STATUS} map={STATUS_STYLE} />}
                      <button onClick={() => openStoreView(st)} title={`Store view: every MAJ_CAT of ${st}`}
                              className="ml-2 inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded-md border border-gray-300 text-gray-600 bg-white hover:bg-gray-50">
                        <Store className="w-3.5 h-3.5" /> Store view
                      </button>
                      <button onClick={() => setSt('')} className="ml-auto p-1 text-gray-400 hover:text-gray-700" title="Close the store"><X className="w-4 h-4" /></button>
                    </div>

                    {r ? (
                      <div className="grid grid-cols-3 sm:grid-cols-6 xl:grid-cols-12 gap-1.5">
                        <Stat label="DISP_Q" tip={tips.DISP_Q} value={kfmt(r.DISP_Q)} />
                        <Stat label={`MBQ@100% → ${growth}%`} tip={tips.MBQ} value={kfmt(r.MBQ)} sub={`from ${kfmt(r.MBQ_ORIG)}`} />
                        <Stat label="OP_STK" tip={tips.OP_STK} value={<OpStkCell r={r} kind="store" grid="MJ" />} />
                        <Stat label="REQ@100% → REQ_OP" tip={tips.REQ_OP} value={kfmt(r.REQ_OP)} sub={`from ${kfmt(r.REQ_ORIG)}`} />
                        <Stat label="Ship" tip={tips.SHIP_QTY} value={kfmt(r.SHIP_QTY)} sub={`RL ${kfmt(r.SHIP_RL)} · TBC ${kfmt(r.SHIP_TBC)} · TBL ${kfmt(r.SHIP_TBL)}`} />
                        <Stat label="Over 100%" tip="Shipped over 100% of plan at this store, bottom-up from its sizes. Hover: grid by grid." value={<StoreOverCell r={r} mc={mc} />} />
                        <Stat label="Hold" tip={tips.HOLD_QTY} value={kfmt(r.HOLD_QTY)} />
                        <Stat label="CL_STK" tip={tips.CL_STK} value={kfmt(r.CL_STK)}
                              sub={r.FILL_PCT != null ? `fill ${pct(r.FILL_PCT)}${Number(r.FILL_LOW) > 0 ? ` · below ${FILL_MIN}%` : ''}` : ''} />
                        <Stat label="MJ_REQ_REM" tip={tips.MJ_REQ_REM} value={<MjRemCell r={r} mc={mc} />}
                              sub={r.REQ_OP ? `${pct((r.MJ_REQ_REM ?? r.REQ_REM) / r.REQ_OP * 100)} of REQ_OP` : ''} />
                        <Stat label="MSA left · fits store" tip="MSA left after the run that could still go to this store: its options whose value in every grid the run checks is a value the store is short in."
                              value={r.ST_MSA_REM === undefined ? '…' : kfmt(r.ST_MSA_REM)} sub={`of ${kfmt(r.MC_MSA_REM)} MSA left (MAJ_CAT)`} />
                        <Stat label="Excess >100%" tip="Stock after the run above 100% of plan at this store (APP / GM). Hover: grid by grid."
                              value={r._xsErr ? '—' : <StoreXsCell r={r} k="XS_EXC" mc={mc} werks={st} focus="exc" />} sub={r.XS_RET ? `GRT ${kfmt(r.XS_RET)}` : ''} />
                        <Stat label="Options" tip={tips.OPTS_LISTED} value={`${kfmt(r.OPTS_SHIPPED)} / ${kfmt(r.OPTS_LISTED)}`} sub="shipped / listed" />
                      </div>
                    ) : <div className="flex items-center gap-2 text-xs text-gray-400"><Loader2 className="w-3.5 h-3.5 animate-spin" />Reading the store's MAJ_CAT figures…</div>}

                    {/* Tabs: options, sizes + one per Sec-Cap grid of the MAJ_CAT, at this store */}
                    <div className="flex flex-wrap gap-1 border-b border-gray-200">
                      {[{ grid: 'OPTIONS', label: 'Options', n: sTab === 'OPTIONS' && opts?.items ? fmt(opts.items.length) : '' },
                        { grid: 'SIZES', label: 'Sizes', n: sTab === 'SIZES' && natD ? fmt(sSizeRows.length) : '' },
                        ...sTabGrids.map(g => {
                          const x = stGridOf(g.grid)
                          const rows = stGridRows[`${batchId}|${mc}|${g.grid}|${st}`]?.rows
                          return { grid: g.grid, label: g.grid, n: x ? `${x.SHORT}/${x.VALUES}` : rows ? fmt(rows.length) : '',
                                   tip: `${x ? `${x.SHORT} of ${x.VALUES} ${g.grid} values short at ${st} · ` : ''}${secCap.has(g.grid) ? `Sec-Cap on in Grid Builder (${secCap.get(g.grid) ?? '—'}%)` : 'Sec-Cap off in Grid Builder — open from a link'}` }
                        })].map(t => (
                        <button key={t.grid} onClick={() => pickSTab(t.grid)} title={t.tip || undefined}
                                className={`px-3 py-1.5 text-xs -mb-px border-b-2 ${sTab === t.grid ? 'border-violet-600 text-violet-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
                          {t.label} <span className="text-[10px] text-gray-400">{t.n}</span>
                        </button>
                      ))}
                      {stGrids?.status === 'loading' && <span className="self-center ml-2 inline-flex items-center gap-1 text-[10px] text-gray-400"><Loader2 className="w-3 h-3 animate-spin" />values short per grid…</span>}
                    </div>

                    {sTab === 'OPTIONS' ? optionsBlock : sTab === 'SIZES' ? (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2 text-sm">
                          <span className="font-medium">{st}</span><ChevronRight className="w-3.5 h-3.5 text-gray-400" /><span className="font-medium">sizes</span>
                          {natD && <span className="text-xs text-gray-400">{fmt(sSizeRows.length)} sizes with a plan, stock or a shipment · {fmt(sSizeRows.filter(z => Number(z.REQ_REM) > 0).length)} with need left · the size grid by the Grid Builder chain (store size CONT, else the company's)</span>}
                        </div>
                        {!natOpt[natKey] || natOpt[natKey].status === 'loading' ? (
                          <Loading text="Reading the MAJ_CAT's sizes (first time up to a minute, then at once for every reviewer)…" />
                        ) : natOpt[natKey].status === 'error' ? (
                          <div className="text-xs text-red-600 py-3">Not available: {natOpt[natKey].error}</div>
                        ) : (
                          <ReviewTable key={`ssz|${batchId}|${mc}|${st}`} tableId="store-sizes" rows={sSizeRows} columns={sizeCols}
                                       rowKey={z => String(z.SZ || '')} unit="sizes" totals={n => `Total · ${n} sizes`}
                                       defaultSort={{ k: 'MJ_REQ_REM', dir: 'desc' }} maxHeight={modFull ? '60vh' : '45vh'}
                                       csvName={`msa_vs_alloc_${batchId}_${mc}_${st}_sizes`} emptyText={`No size rows for ${st} in ${mc}`} />
                        )}
                      </div>
                    ) : (
                      <div className="space-y-2">
                        <div className="flex flex-wrap items-center gap-2 text-sm">
                          <span className="font-medium">{st}</span><ChevronRight className="w-3.5 h-3.5 text-gray-400" />
                          <span className="font-medium">{sTab}</span>
                          {sGrid?.rows && (
                            <span className="text-xs text-gray-400">
                              {fmt(sGrid.rows.length)} values{sg ? ` · ${sg.SHORT} short in the grid` : ''} · {fmt(sGrid.rows.filter(v => Number(v.MJ_REQ_REM) > 0).length)} with MJ_REQ_REM · click a value for the store&apos;s options in it
                            </span>
                          )}
                        </div>
                        {!sGrid || sGrid.status === 'loading' ? (
                          <Loading text={`Loading ${st}'s ${sTab} values (the first open of a ${sTab} drill for a MAJ_CAT reads the run's snapshot — up to half a minute)…`} />
                        ) : sGrid.status === 'error' ? (
                          <div className="text-xs text-red-600 py-3">Not available: {sGrid.error}</div>
                        ) : (
                          <ReviewTable key={`sval|${batchId}|${mc}|${st}|${sTab}`} tableId="store-grid-tab" rows={sGridRows} columns={storeValCols(sTab)}
                                       onRowClick={pickSValue} rowKey={v => v.GRID_VAL} activeKey={sGv} unit="values"
                                       totals={n => `Total · ${n} values`} defaultSort={{ k: 'MJ_REQ_REM', dir: 'desc' }}
                                       csvName={`msa_vs_alloc_${batchId}_${mc}_${st}_${sTab}`} maxHeight={sGv != null ? '30vh' : modFull ? '60vh' : '45vh'}
                                       emptyText={`No ${sTab} rows for ${st} in ${mc}`} />
                        )}
                        {sGv != null ? optionsBlock : sGrid?.rows?.length ? <div className="text-xs text-gray-400">Click a {sTab} value for the store&apos;s options in it.</div> : null}
                      </div>
                    )}
                  </div>
                )
              })()
            if (!modFull) {
              return (
                <div ref={detailRef} className="border border-indigo-200 rounded-lg bg-white p-3 space-y-3 scroll-mt-2">
                  {mcBody}
                  {storeDrill}
                </div>
              )
            }
            const stName = stMjRow?.ST_NAME || stRow?.ST_NAME || storeNames[st] || ''
            return (
              <>
                <DrillWindow z={30} back="MAJ_CAT table" onBack={closeDetail} onExit={() => setModFull(false)}
                             title={`MAJ_CAT ${mc} · ${batchId}`}>
                  <div className="border border-indigo-200 rounded-lg bg-white p-3 space-y-3">{mcBody}</div>
                </DrillWindow>
                {storeDrill && optSizesBlock && (
                  <DrillWindow z={50} back={`${st} options`} onBack={() => setSOpt('')} onExit={() => setModFull(false)}
                               title={`Option ${sOptRow?.GEN_ART_NUMBER || ''} ${sOptRow?.CLR || ''} · store ${st} · ${mc}`}>
                    <div className="border border-violet-200 rounded-lg bg-white p-3">{optSizesBlock}</div>
                  </DrillWindow>
                )}
                {storeDrill && (
                  <DrillWindow z={40} back={mc} onBack={() => setSt('')} onExit={() => setModFull(false)}
                               title={`Store ${st}${stName ? ` ${stName}` : ''} · ${mc}${optGrid !== 'MJ' && optVal != null ? ` · ${optGrid} ${optVal}` : ''}`}>
                    {storeDrill}
                  </DrillWindow>
                )}
              </>
            )
          })()}
          </div>
          </GhFullHost.Provider>
        </>
      )}

      {level === 'excess' && !notBuilt && batchId && (
        <ExcessView batchId={batchId} xDays={xDays} setXDays={setXDays} opts={excessOpts} setOpts={setExcessOpts}
                    sel={excessSel} setSel={setExcessSel} canExport={acc.export} />
      )}

      {level === 'store' && !notBuilt && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            {knownStore && (
              <button onClick={() => setWerks('')} title="Back to the list of stores"
                      className="inline-flex items-center gap-1 px-2 py-0.5 text-xs rounded-md border border-indigo-300 text-indigo-700 bg-white hover:bg-indigo-50">
                <ArrowLeft className="w-3.5 h-3.5" /> All stores
              </button>
            )}
            <Store className="w-4 h-4 text-gray-500" />
            <input list="msa-alloc-stores" value={werks} onChange={e => setWerks(e.target.value.toUpperCase())}
                   className="border border-gray-300 rounded-md px-2 py-1 text-sm w-40" placeholder="Store code or name" />
            <datalist id="msa-alloc-stores">
              {storeList.map(s => <option key={s.WERKS} value={s.WERKS}>{`${s.ST_NAME || ''} · ${s.RDC || ''} · ${kfmt(s.REQ_REM)} short`}</option>)}
            </datalist>
            {storeInfo && (
              <span className="text-gray-700">
                <span className="font-medium">{storeInfo.ST_NAME || werks}</span>
                {storeInfo.ST_STATUS && <span className="ml-2" title={ST_STATUS_TIP}><Chip text={storeInfo.ST_STATUS} map={ST_STATUS_STYLE} /></span>}
                {storeInfo.RDC && <span className="text-xs text-gray-400 ml-2">RDC {storeInfo.RDC}</span>}
              </span>
            )}
            {knownStore && <div className="flex flex-wrap gap-1 ml-2">
              {grids.map(g => (
                <button key={g.grid} onClick={() => setSvGrid(g.grid)}
                        className={`px-2.5 py-1 rounded-md text-xs border ${svGrid === g.grid ? 'bg-indigo-50 border-indigo-300 text-indigo-800 font-medium' : 'bg-white border-gray-200 text-gray-600 hover:bg-gray-50'}`}>
                  {g.grid}
                </button>
              ))}
            </div>}
            {knownStore && svGrid === 'MJ' && (
              <label className="inline-flex items-center gap-1 text-xs text-gray-600"
                     title="Also list the MAJ_CATs (APP / GM) with no need and no shipment whose stock after the run is above 100% of plan — the store's excess (status OVER PLAN).">
                <input type="checkbox" checked={svOver} onChange={e => setSvOver(e.target.checked)} />
                + MAJ_CATs over 100% of plan{storeRows && svOver ? ` (${fmt(storeRows.filter(r => r.OVER_PLAN_ONLY).length)})` : ''}
              </label>
            )}
            {storeRows && <span className="text-xs text-gray-400 ml-auto">{fmt(storeRows.length)} {svGrid === 'MJ' ? 'MAJ_CATs' : `MAJ_CAT × ${svGrid} rows`} · {fmt(storeRows.filter(r => r.MJ_REQ_REM > 0).length)} short · <span className={storeRows.some(r => r.FILL_LOW > 0) ? 'text-red-600 font-medium' : ''}>{fmt(storeRows.filter(r => r.FILL_LOW > 0).length)} {svGrid === 'MJ' ? 'MAJ_CATs' : 'rows'} filled below {FILL_MIN}%</span> · click a row to open the MAJ_CAT with this store</span>}
            {!knownStore && storeList.length > 0 && (
              <span className="text-xs text-gray-400 ml-auto">{fmt(storeList.length)} stores · {fmt(storeList.filter(x => x.MAJCATS_SHORT > 0).length)} with MAJ_CATs short · {fmt(storeList.filter(x => x.FILL_LOW > 0).length)} with MAJ_CATs filled below {FILL_MIN}% · click a store for its MAJ_CATs (or type a store above)</span>
            )}
          </div>
          {!knownStore ? (
            // no store open (or a store code still being typed): the stores, narrowed by what is typed
            <ReviewTable key={`stl|${batchId}`} tableId="store-list" columns={storeListCols}
                         rows={werks ? storeList.filter(x => `${x.WERKS} ${x.ST_NAME || ''}`.toUpperCase().includes(werks)) : storeList}
                         onRowClick={r => setWerks(r.WERKS)} rowKey={r => r.WERKS} unit="stores"
                         totals={n => `Total · ${n} stores`} defaultSort={{ k: 'MJ_REQ_REM', dir: 'desc' }} cap={1000}
                         csvName={`msa_vs_alloc_${batchId}_stores`} maxHeight="calc(100vh - 260px)"
                         emptyText={build?.STATUS === 'DONE' ? 'Loading stores…' : 'No stores'} />
          ) : storeRowsLoading ? (
            <Loading text={`Loading store${svGrid === 'MJ' ? '' : ` (${svGrid} store view reads the run's snapshot — up to half a minute)`}…`} />
          ) : (
            <ReviewTable key={`sv|${batchId}|${svGrid}|${werks}`} tableId="storeview" rows={storeRowsX || []} columns={storeCols('MAJ_CAT', svGrid)} onRowClick={jumpToNational}
                         csvName={`msa_vs_alloc_${batchId}_${svGrid}_${werks}`} unit="rows" totals={n => `Total · ${n} rows`}
                         rowKey={r => `${r.MAJ_CAT}|${r.GRID_VAL}`} defaultSort={{ k: 'MJ_REQ_REM', dir: 'desc' }}
                         cap={1000} maxHeight="calc(100vh - 260px)"
                         emptyText={!werks ? 'Pick a store' : knownStore ? 'No requirement or shipment for this store'
                           : storeList.length ? `${werks} isn't a store in this batch` : 'Loading stores…'} />
          )}
        </div>
      )}
    </div>
    </WhyCtx.Provider>
  )
}
