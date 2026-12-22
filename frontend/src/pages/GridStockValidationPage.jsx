/**
 * Reports › Grid Stock Validation — RDC stock per grid value against the CONT%
 * plan and the stores' need (backend services/grid_stock_validation.py),
 * national (every RDC against every store) or one RDC against its stores.
 *
 *   Tiles        RDC stock, can go, not needed, and one tile per status — click
 *                one to show only its rows.
 *   By value     one row per MAJ_CAT × value: RDC stock (per RDC), plan source
 *                (own row / CO / none), need, can go, not needed, status, action.
 *   Matrix       MAJ_CAT rows × values: RDC stock coloured by status.
 *   Plan checks  store × MAJ_CAT whose plan, as Grid Builder used it, adds up to
 *                more than 100% (CO % added on top of the store's own plan).
 *   Detail       click a row / cell: Stores (plan source, CONT%, MBQ, stock, need,
 *                last-7-days sale and its share, MAJ_CAT need, status) and
 *                Articles (the RDC stock by GEN_ART × colour).
 * GRID ON = the MAJ_CAT's flag for the grid in Grid Hierarchy (no row = on). With
 * the grid off the plan does not limit allocation; the Grid on box picks a side.
 * Size grid (ROLE Size): the curve as allocation reads it; ON = SZ_APPLICABLE ≠ N.
 * Rows box: stock + plan (all), only values with RDC stock, or only planned values
 * (Planned, no RDC stock = planned, not in MSA yet).
 * URL: ?grid=&rdc=&on=&basis=&tab=&st=&mc= (mc = only that MAJ_CAT) &dmc=&dv= (the open detail).
 * While Grid Builder rebuilds the grid (or the MJ grid) the answer has `building` and no rows:
 * the page says so and asks again every 30 s; the grid's tab carries a hammer.
 */
import { useState, useEffect, useMemo, useCallback } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  PackageSearch, RefreshCw, Loader2, Download, X, Table2, LayoutGrid, ShieldAlert, Maximize2, Minimize2, Store, Boxes, Hammer,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { gridStockValidationAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, fmt, fk, Num, Fig, saveBlob } from '@/components/reports/GhTable'
import { passColumn, filterActive, matchGlobal } from '@/components/facons/ColumnFilter'
import { Hover, WhyCard, WhyPanel, WhyModal, whyInfo } from './GridStockWhy'

const PAGE = 'PAGE_GRID_STOCK_VALIDATION'   // its VIEW code; Export in backend access_pages/reports.py
const PREFS = 'gridStockValidation.table.v2.'   // v2: the column order below (2026-10-29)
const BUILD_RETRY_MS = 30000   // while Grid Builder rebuilds the grid
// columns in reading order: what it is → status → stock vs need → plan → stores → sale → action → hierarchy.
// '*' = every column not listed, in its own order (the matrix's values)
const ORDER = {
  values: ['MAJ_CAT', 'VALUE', 'STATUS', 'GRID_ON', 'RDC_STOCK', 'NEED', 'CAN_GO', 'NOT_NEEDED',
    'PLAN', 'CO_CONT', 'AVG_CONT', 'PLANNED', 'MBQ', 'STORE_STK', 'MBQ_STORES', 'STORES_SHORT',
    'SALE_7D', 'UNPLANNED_SALE_STORES', 'MJ_NEED', 'ACTION', 'SEG', 'DIV', 'SUB_DIV'],
  matrix: ['MAJ_CAT', 'GRID_ON', 'RDC_STOCK', 'NEED', 'NOT_NEEDED', '*', 'SEG', 'DIV', 'SUB_DIV'],
  stores: ['ST_CD', 'ST_NM', 'RDC', 'STATUS', 'CONT', 'PLAN', 'OWN_CONT', 'CO_CONT', 'OWN_PLAN_TOTAL', 'PLAN_TOTAL',
    'MBQ', 'STK', 'NEED', 'SENT', 'WHY', 'SALE_7D', 'SALE_SHARE', 'MC_SALE_7D', 'MJ_MBQ', 'MJ_STK', 'MJ_NEED', 'MJ_DISP_Q', 'NOTE'],
  articles: ['RDC', 'GEN_ART_NUMBER', 'CLR', 'GEN_ART_DESC', 'FNL_Q', 'STK_QTY', 'PEND_QTY', 'ARTICLES', 'MRP', 'SSN', 'M_VND_NM'],
}
const inOrder = (cols, keys) => {
  const at = k => (keys.includes(k) ? keys.indexOf(k) : keys.indexOf('*') >= 0 ? keys.indexOf('*') : keys.length)
  return cols.map((c, i) => [c, i]).sort((a, b) => at(a[0].key) - at(b[0].key) || a[1] - b[1]).map(([c]) => c)
}
const TABS = [
  { k: 'values', label: 'By value', icon: Table2 },
  { k: 'matrix', label: 'Matrix', icon: LayoutGrid },
  { k: 'checks', label: 'Plan checks', icon: ShieldAlert },
]
const STATUS = {
  NO_PLAN: { label: 'No CONT% plan', cls: 'bg-orange-50 text-orange-700 border-orange-200', cell: 'bg-orange-100 text-orange-800',
    tip: 'RDC stock, but no store has CONT% > 0 for the value (no own row, and the CO row is 0 or missing) — nothing can be allocated' },
  MBQ_ZERO: { label: 'Plan, MBQ 0', cls: 'bg-amber-50 text-amber-800 border-amber-300', cell: 'bg-amber-100 text-amber-800',
    tip: 'CONT% is planned but MBQ is 0 in every store — display (DISP_Q) is not kept for the MAJ_CAT' },
  AT_MBQ: { label: 'Stores at MBQ', cls: 'bg-yellow-50 text-yellow-800 border-yellow-200', cell: 'bg-yellow-100 text-yellow-800',
    tip: 'Planned with MBQ, but every store already holds it — no need at 100%' },
  MORE_THAN_NEED: { label: 'More than need', cls: 'bg-rose-50 text-rose-700 border-rose-200', cell: 'bg-rose-50 text-rose-700',
    tip: 'RDC stock above what the stores need in the value — NOT NEEDED = RDC stock − need' },
  OK: { label: 'OK', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', cell: 'bg-emerald-50 text-emerald-700',
    tip: 'RDC stock within the need' },
  NO_STOCK: { label: 'Need, no RDC stock', cls: 'bg-sky-50 text-sky-700 border-sky-200', cell: 'bg-sky-50 text-sky-600',
    tip: 'Stores need the value but the RDC has no stock of it' },
  PLAN_NO_STOCK: { label: 'Planned, no RDC stock', cls: 'bg-violet-50 text-violet-700 border-violet-200', cell: 'bg-violet-50 text-violet-600',
    tip: 'CONT% is planned for the value but the RDC has no stock of it — not in MSA yet (also a planned value with no grid row at all)' },
}
// the server's summary() over the rows left by the filters — the tiles follow them
const STOCK_STATUSES = ['NO_PLAN', 'MBQ_ZERO', 'AT_MBQ', 'MORE_THAN_NEED', 'OK']
function summarize(rows) {
  const by = Object.fromEntries(Object.keys(STATUS).map(k => [k, { CELLS: 0, RDC_STOCK: 0, NOT_NEEDED: 0, NEED: 0, CAN_GO: 0, PLANNED: 0, mcs: new Set() }]))
  const t = { RDC_STOCK: 0, CAN_GO: 0, NOT_NEEDED: 0, CELLS: 0, mcs: new Set(), MSA_BY: {} }
  rows.forEach(r => {
    const b = by[r.STATUS]
    if (!b) return
    b.CELLS += 1; b.mcs.add(r.MAJ_CAT); b.PLANNED += r.PLANNED || 0
    ;['RDC_STOCK', 'NOT_NEEDED', 'NEED', 'CAN_GO'].forEach(k => { b[k] += r[k] || 0 })
    if (r.RDC_STOCK > 0) {
      t.RDC_STOCK += r.RDC_STOCK; t.CAN_GO += r.CAN_GO; t.NOT_NEEDED += r.NOT_NEEDED; t.CELLS += 1; t.mcs.add(r.MAJ_CAT)
      Object.entries(r.MSA_BY || {}).forEach(([x, q]) => { t.MSA_BY[x] = (t.MSA_BY[x] || 0) + q })
    }
  })
  Object.values(by).forEach(b => { b.MAJ_CATS = b.mcs.size; delete b.mcs })
  return { by_status: by, RDC_STOCK: t.RDC_STOCK, CAN_GO: t.CAN_GO, NOT_NEEDED: t.NOT_NEEDED, CELLS: t.CELLS, MAJ_CATS: t.mcs.size, MSA_BY: t.MSA_BY }
}
const STATUS_RULE = {
  NO_PLAN: 'RDC stock > 0\nno store has CONT% > 0 for the value\n(own row, else CO, else none)\nnot needed = all its RDC stock',
  MBQ_ZERO: 'RDC stock > 0, CONT% > 0 in some store\nMBQ = 0 in every store (no display)\nnot needed = all its RDC stock',
  AT_MBQ: 'RDC stock > 0, MBQ > 0\nneed = Σ MAX(MBQ − store stock, 0) = 0\nnot needed = all its RDC stock',
  MORE_THAN_NEED: 'RDC stock > need > 0\ncan go = need\nnot needed = RDC stock − need',
  OK: '0 < RDC stock ≤ need\ncan go = RDC stock\nstill short = need − RDC stock',
  NO_STOCK: 'RDC stock = 0, need > 0\nneed = Σ over stores MAX(MBQ − store stock, 0)',
  PLAN_NO_STOCK: 'RDC stock = 0 (not in MSA yet), need = 0\nCONT% > 0 in some store or CO\n(also a planned value with no grid row)',
}
function tileInfo(k, s, size) {
  const b = s.by_status[k] || {}
  const n = fmt
  const mbq = size ? 'size MBQ = MJ MBQ × size CONT (sizes with RDC stock)' : 'MBQ (100%) on the grid row'
  if (k === 'RDC') {
    return {
      title: 'RDC stock', what: 'Stock at the RDC in the values shown, by status.',
      formula: 'Σ FNL_Q of ARS_MSA_TOTAL (FNL_Q > 0)\nthe article’s value from vw_master_product',
      lines: STOCK_STATUSES.map(x => [STATUS[x].label, n(s.by_status[x]?.RDC_STOCK)]),
      total: ['RDC stock', n(s.RDC_STOCK)],
      note: Object.entries(s.MSA_BY || {}).map(([x, q]) => `${x} ${n(q)}`).join(' · ') + ` · ${n(s.CELLS)} values · ${n(s.MAJ_CATS)} MAJ_CAT`,
    }
  }
  if (k === 'CAN_GO') {
    return {
      title: 'Can go', what: 'RDC stock the stores need now — what allocation can send at 100% MBQ.',
      formula: `per value: MIN(RDC stock, need)\nneed = Σ over stores MAX(MBQ − store stock, 0)\n${mbq}`,
      lines: [[`${STATUS.MORE_THAN_NEED.label} (= its need)`, n(s.by_status.MORE_THAN_NEED?.CAN_GO)], [`${STATUS.OK.label} (= its RDC stock)`, n(s.by_status.OK?.CAN_GO)]],
      total: ['Can go', n(s.CAN_GO)],
      note: 'Allocation adds the run’s growth %, so it can send a little more.',
    }
  }
  if (k === 'NOT_NEEDED') {
    return {
      title: 'Not needed', what: 'RDC stock no store needs in its value — plan it, or hold / move it.',
      formula: 'per value: MAX(RDC stock − need, 0)',
      lines: ['NO_PLAN', 'MBQ_ZERO', 'AT_MBQ', 'MORE_THAN_NEED'].map(x => [STATUS[x].label, n(s.by_status[x]?.NOT_NEEDED)]),
      total: ['Not needed', n(s.NOT_NEEDED)],
      note: s.RDC_STOCK ? `${Math.round(s.NOT_NEEDED / s.RDC_STOCK * 100)}% of the RDC stock ${n(s.RDC_STOCK)}` : '',
    }
  }
  const lines = [['Values (MAJ_CAT × value)', n(b.CELLS)], ['MAJ_CATs', n(b.MAJ_CATS)]]
  let total
  if (k === 'NO_STOCK') {
    total = ['Need, no RDC stock', n(b.NEED)]
  } else if (k === 'PLAN_NO_STOCK') {
    lines.push(['Stores with CONT% > 0 (Σ)', n(b.PLANNED)])
    total = ['Values planned, not in MSA', n(b.CELLS)]
  } else if (k === 'MORE_THAN_NEED') {
    lines.push(['RDC stock', n(b.RDC_STOCK)], ['− need', n(b.NEED)])
    total = ['= not needed', n(b.NOT_NEEDED)]
  } else if (k === 'OK') {
    lines.push(['Need', n(b.NEED)], ['− RDC stock (can go)', n(b.CAN_GO)], ['= still short', n(Math.max((b.NEED || 0) - (b.RDC_STOCK || 0), 0))])
    total = ['RDC stock', n(b.RDC_STOCK)]
  } else {
    total = ['RDC stock (all not needed)', n(b.RDC_STOCK)]
  }
  return { title: STATUS[k].label, what: STATUS[k].tip, formula: STATUS_RULE[k], lines, total,
    note: `${size ? `${mbq}. ` : ''}Click the tile to show only these.` }
}
function TileCard({ info, side }) {
  return (
    <div className={`absolute top-full mt-1 z-40 w-[330px] bg-white border border-gray-200 rounded-lg shadow-xl p-3 text-xs text-gray-700 pointer-events-none ${side === 'right' ? 'right-0' : 'left-0'}`}>
      <div className="font-semibold text-gray-900 text-[13px] mb-0.5">{info.title}</div>
      {info.what && <div className="text-gray-500 mb-2">{info.what}</div>}
      <div className="text-[10px] font-semibold text-gray-500 uppercase tracking-wide">How it is calculated</div>
      <div className="font-mono text-[11px] bg-slate-50 border border-slate-200 rounded px-2 py-1 mb-2 whitespace-pre-wrap">{info.formula}</div>
      {(info.lines?.length > 0 || info.total) && (
        <table className="w-full">
          <tbody>
            {(info.lines || []).map(([l, v]) => (
              <tr key={l}><td className="py-0.5 text-gray-600">{l}</td><td className="py-0.5 text-right tabular-nums">{v}</td></tr>
            ))}
            {info.total && (
              <tr className="border-t border-gray-300">
                <td className="pt-1 font-semibold text-gray-900">{info.total[0]}</td>
                <td className="pt-1 text-right tabular-nums font-bold text-gray-900">{info.total[1]}</td>
              </tr>
            )}
          </tbody>
        </table>
      )}
      {info.note && <div className="text-[11px] text-gray-400 mt-2">{info.note}</div>}
    </div>
  )
}
// rows by what they rest on: RDC stock, the CONT% plan, or both
const BASIS = [
  { k: '', label: 'Stock + plan', tip: 'Every value with RDC stock, a need or a CONT% plan' },
  { k: 'stock', label: 'RDC stock', tip: 'Only values with RDC stock (MSA)', test: r => r.RDC_STOCK > 0 },
  { k: 'plan', label: 'CONT% plan', tip: 'Only values with a CONT% plan (a store or CO above 0), with or without stock',
    test: r => r.PLANNED > 0 || (r.CO_CONT || 0) > 0 },
]
const STORE_STATUS = {
  NO_PLAN_SELLING: { label: 'No plan, selling', cls: 'bg-orange-50 text-orange-700 border-orange-200',
    tip: 'No CONT% for the value at this store, yet it sold the value in the last 7 days — a store to plan' },
  NEEDS: { label: 'Needs', cls: 'bg-rose-50 text-rose-700 border-rose-200', tip: 'Planned, MBQ above its stock' },
  MBQ_ZERO: { label: 'Plan, MBQ 0', cls: 'bg-amber-50 text-amber-800 border-amber-300', tip: 'CONT% planned but MBQ 0 (see note)' },
  NO_PLAN: { label: 'No plan', cls: 'bg-gray-50 text-gray-600 border-gray-200', tip: 'No CONT% for the value and no sale of it' },
  AT_MBQ: { label: 'At MBQ', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tip: 'Planned, holds its MBQ already' },
}
const PLAN_TIP = 'Where the store’s CONT% for the value comes from: STORE = its own row in the plan table, '
  + 'CO = the national row (ST_CD = CO) because the store has no own row for the value, NONE = neither (CONT blank → MBQ 0)'
const RNG_ORDER = ['E', 'V', 'P', 'SP']
const pct = (v) => (v == null || v === '' ? '' : `${v}%`)
const ON_TIP = 'Grid Hierarchy flag of the MAJ_CAT for this grid: 1 (or no row) = the grid applies in allocation; '
  + '0 = it does not, so its plan does not limit allocation — stock goes by the MAJ_CAT’s need'
const SZ_ON_TIP = 'SZ_APPLICABLE of the MAJ_CAT in Grid Hierarchy: Y (or no row) = allocation sizes by the curve; '
  + 'N = sizes without CONT% get an even share of each option, so the curve does not limit what is sent'
const isSize = (grid) => grid?.ROLE === 'Size'
const onTip = (grid) => (isSize(grid) ? SZ_ON_TIP : ON_TIP)
function OnChip({ r, size }) {
  return (
    <span title={`${size ? SZ_ON_TIP : ON_TIP}
Flag: ${r.GRID_FLAG}`}
      className={`inline-block px-1.5 rounded text-[10px] font-semibold ${r.GRID_ON ? 'bg-indigo-100 text-indigo-800' : 'bg-gray-100 text-gray-500'}`}>
      {r.GRID_ON ? 'ON' : 'OFF'}
    </span>
  )
}
const NEED_TIP = 'Σ over stores of MAX(MBQ − store stock, 0) in the value: MBQ at 100% (before the run’s growth %), stock incl. pending allocation — the need left after the last approved run'

function Chip({ meta, text }) {
  if (!meta) return <span>{text}</span>
  return <span title={meta.tip} className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap ${meta.cls}`}>{meta.label}</span>
}

// long text kept to one line so every row stays the same height; full text on hover
function OneLine({ text }) {
  return <span title={text || ''} className="block truncate">{text}</span>
}

// RDC stock with its split by RDC in a hover card (fixed, so the table's scroll box does not clip it)
function RdcStock({ total, by, rdcs, bold = true }) {
  const [at, setAt] = useState(null)
  const parts = rdcs.map(x => [x, by?.[x] || 0])
  return (
    <span className={`cursor-help border-b border-dotted border-gray-400 ${bold ? 'font-semibold' : ''}`}
      onMouseEnter={e => { const b = e.currentTarget.getBoundingClientRect(); setAt({ x: b.right, y: b.bottom }) }}
      onMouseLeave={() => setAt(null)}>
      <Num v={total} />
      {at && (
        <span style={{ left: Math.max(8, at.x - 200), top: Math.min(at.y + 4, window.innerHeight - 40 - 22 * parts.length) }}
          className="fixed z-[80] w-[200px] bg-white border border-gray-200 rounded-lg shadow-xl p-2 text-xs text-gray-700 font-normal text-left pointer-events-none">
          <span className="block text-[10px] font-semibold text-gray-500 uppercase tracking-wide mb-1">RDC stock (FNL_Q) by RDC</span>
          {parts.map(([x, q]) => (
            <span key={x} className="flex justify-between py-0.5"><span>{x}</span><span className="tabular-nums">{fmt(q)}</span></span>
          ))}
          <span className="flex justify-between border-t border-gray-300 mt-1 pt-1 font-semibold text-gray-900">
            <span>Total</span><span className="tabular-nums">{fmt(total)}</span>
          </span>
        </span>
      )}
    </span>
  )
}

// a figure tile; hover shows how it is calculated and what adds up to it (info)
function Tile({ label, value, sub, tone = 'text-gray-900', onClick, on, info }) {
  const [side, setSide] = useState(null)
  return (
    <div className="relative"
      onMouseEnter={e => setSide(e.currentTarget.getBoundingClientRect().left + 340 > window.innerWidth ? 'right' : 'left')}
      onMouseLeave={() => setSide(null)}>
      <button onClick={onClick}
        className={`h-full text-left bg-white border rounded-lg px-3 py-2 hover:border-indigo-300 hover:shadow-sm transition min-w-[130px] ${on ? 'border-indigo-500 ring-2 ring-indigo-200' : 'border-gray-200'}`}>
        <div className="text-[11px] text-gray-500 whitespace-nowrap">{label}</div>
        <div className={`text-xl font-bold tabular-nums ${tone}`}>{value}</div>
        {sub && <div className="text-[11px] text-gray-400 whitespace-nowrap">{sub}</div>}
      </button>
      {side && info && <TileCard info={info} side={side} />}
    </div>
  )
}

const DETAIL_MAX_KEY = 'gridStockValidation.detailMax'

// ── one MAJ_CAT × value: stores and articles ────────────────────────────────
function DetailModal({ grid, row, rdc, rdcs, onClose }) {
  const [tab, setTab] = useState('stores')
  const [stores, setStores] = useState(null)
  const [arts, setArts] = useState(null)
  const [why, setWhy] = useState(null)                // stores with need: sent in the last run and why not
  const [stf, setStf] = useState('')                 // store status filter
  const [whyF, setWhyF] = useState('')               // why-not-sent filter
  const [whyOpen, setWhyOpen] = useState(undefined)  // option / size window: null = every store with need, ST_CD = one store
  const [max, setMax] = useState(() => { try { return localStorage.getItem(DETAIL_MAX_KEY) === '1' } catch { return false } })
  useEffect(() => { try { localStorage.setItem(DETAIL_MAX_KEY, max ? '1' : '0') } catch { /* private window */ } }, [max])
  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const params = useMemo(() => ({ grid: grid.GRID, maj_cat: row.MAJ_CAT, value: row.VALUE, ...(rdc ? { rdc } : {}) }),
    [grid.GRID, row.MAJ_CAT, row.VALUE, rdc])
  useEffect(() => {
    setStores(null); setArts(null)
    gridStockValidationAPI.stores(params).then(r => setStores(r.data?.data || { rows: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the stores'); setStores({ rows: [] }) })
  }, [params])
  useEffect(() => {
    setWhy(null); setWhyF('')
    if (!(row.NEED > 0)) { setWhy({ rows: [], summary: [], none: true }); return }
    gridStockValidationAPI.why(params).then(r => setWhy(r.data?.data || { rows: [], summary: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the last run'); setWhy({ rows: [], summary: [], failed: true }) })
  }, [params, row.NEED])
  useEffect(() => {
    if (tab !== 'articles' || arts) return
    gridStockValidationAPI.articles(params).then(r => setArts(r.data?.data || { rows: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the articles'); setArts({ rows: [] }) })
  }, [tab, arts, params])

  const v = row.VALUE, col = grid.COLUMN
  const size = isSize(grid)
  const stats = [
    ['RDC STOCK', row.RDC_STOCK, rdc ? `Stock at ${rdc}` : 'Σ FNL_Q over every RDC', 'text-gray-900'],
    ...(!rdc ? rdcs.map(x => [`STOCK ${x}`, row.MSA_BY?.[x] || 0, `FNL_Q at ${x}`]) : []),
    ['NEED (100%)', row.NEED, NEED_TIP, row.NEED > 0 ? 'text-rose-700' : ''],
    ['CAN GO', row.CAN_GO, 'MIN(RDC stock, need)'],
    ['NOT NEEDED', row.NOT_NEEDED, 'MAX(RDC stock − need, 0)', row.NOT_NEEDED > 0 ? 'text-amber-700' : ''],
    ['PLAN OWN · CO · NONE', `${fmt(row.PLAN_OWN)} · ${fmt(row.PLAN_CO)} · ${fmt(row.PLAN_NONE)}`, PLAN_TIP],
    ['CO CONT %', row.CO_CONT == null ? 'no CO row' : pct(row.CO_CONT), 'The national (ST_CD = CO) CONT% for the value'],
    ['STORES CONT > 0', `${fmt(row.PLANNED)} / ${fmt(row.STORES)}`, 'Stores whose CONT% for the value (own row or CO) is above 0'],
    ['SALE L-7', row.SALE_7D, 'Last 7 days sale of the value over the stores (LW growth taken back out)'],
    ['MAJ_CAT NEED', row.MJ_NEED, 'Need of the MAJ_CAT as a whole (MJ grid) — 0 means a plan alone will not send stock'],
  ]
  const counts = stores?.counts || {}
  const whyBy = useMemo(() => Object.fromEntries((why?.rows || []).map(w => [w.ST_CD, w])), [why])
  const storeRows = useMemo(() => (stores?.rows || [])
    .map(r => { const w = whyBy[r.ST_CD]; return w ? { ...r, SENT: w.SHIP + w.HOLD, WHY: w.WHY, _why: w } : r })
    .filter(r => (!stf || r.STATUS === stf) && (!whyF || r.WHY === whyF)), [stores, stf, whyF, whyBy])
  const storeCols = [
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold text-gray-800">{r.ST_CD}</span> },
    { key: 'ST_NM', label: 'STORE' },
    { key: 'RDC', label: 'RDC' },
    { key: 'STATUS', label: 'STATUS', value: r => r.STATUS_TEXT, render: r => <Chip meta={STORE_STATUS[r.STATUS]} text={r.STATUS_TEXT} /> },
    { key: 'PLAN', label: 'PLAN FROM', tip: PLAN_TIP },
    { key: 'OWN_CONT', label: 'OWN CONT %', align: 'right', tip: `The store’s own row for ${v} in ${stores?.plan_table || 'the plan table'}`, render: r => pct(r.OWN_CONT) },
    { key: 'CO_CONT', label: 'CO CONT %', align: 'right', tip: `The CO (national) row for ${v}`, render: r => pct(r.CO_CONT) },
    { key: 'CONT', label: 'CONT % USED', align: 'right', tip: 'CONT on the grid row — the plan Grid Builder used', render: r => <span className={r.CONT > 0 ? 'font-semibold' : 'text-gray-400'}>{pct(r.CONT ?? 0)}</span> },
    { key: 'PLAN_TOTAL', label: 'PLAN TOTAL %', align: 'right',
      tip: size
        ? `Σ CONT used over the store’s ${col} rows of the MAJ_CAT here (planned or stocked sizes). A curve can hold two size sets (A = 100% beside 28…42), so 200% is normal`
        : `Σ CONT % USED over the store’s grid rows of the MAJ_CAT (every ${col} value Grid Builder made a row for). A planned value with no grid row at the store is not counted, so it can be below OWN PLAN %. Red = above 100%`,
      render: r => <span className={!size && r.PLAN_TOTAL > 100.01 ? 'font-semibold text-red-700' : ''}>{pct(r.PLAN_TOTAL)}</span> },
    { key: 'OWN_PLAN_TOTAL', label: 'OWN PLAN %', align: 'right',
      tip: `Σ of the store’s own rows for the MAJ_CAT in ${stores?.plan_table || 'the plan table'} (every ${col} value, grid row or not); blank = the store has no own rows`,
      render: r => pct(r.OWN_PLAN_TOTAL) },
    { key: 'MBQ', label: 'MBQ (100%)', align: 'right' },
    { key: 'STK', label: 'STOCK', align: 'right', tip: 'Store stock of the value incl. pending allocation' },
    { key: 'NEED', label: 'NEED', align: 'right', render: r => <span className={r.NEED > 0 ? 'font-semibold text-rose-700' : 'text-gray-400'}><Num v={r.NEED} /></span> },
    { key: 'SENT', label: 'SENT LAST RUN', align: 'right',
      tip: `Shipped + held for the store in ${v} by the last Listing & Alloc run${why?.run ? ` (${why.run.SESSION_ID})` : ''} — stores with need only`,
      render: r => (r.SENT == null ? '' : <span className={r.SENT > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Num v={r.SENT} /></span>) },
    { key: 'WHY', label: 'WHY NOT SENT', w: 230,
      tip: 'For a store that needs stock: why the last run did not send it — first match: sent in the run · the run’s own reason (allocator SKIP_REASON or listing gate) that held back the most · no RDC stock · MAJ_CAT needs nothing · no option of the value in the run. Hover a reason for its rule and fix',
      value: r => (r.WHY ? whyInfo(r.WHY).label : ''),
      render: r => (r._why
        ? <Hover className="block truncate cursor-pointer" onClick={e => { e.stopPropagation(); setWhyOpen(r.ST_CD) }}
            card={<WhyCard code={r.WHY} stage={r._why.WHY_STAGE} w={r._why} run={why?.run} hint="Click: option by option and size by size for this store" />}>
            <span className={`underline decoration-dotted underline-offset-2 ${r.WHY === 'SENT_LAST_RUN' ? 'text-emerald-700' : 'text-gray-800'}`}>{whyInfo(r.WHY).label}</span>
          </Hover>
        : (r.NEED > 0 && !why ? <span className="text-gray-300">…</span> : '')) },
    { key: 'SALE_7D', label: 'SALE L-7', align: 'right', tip: `Last 7 days sale of ${v} at the store`, render: r => <span className={r.SALE_7D > 0 ? 'font-semibold' : 'text-gray-400'}><Num v={r.SALE_7D} /></span> },
    { key: 'MC_SALE_7D', label: 'MAJ_CAT SALE L-7', align: 'right', tip: `Last 7 days sale of the MAJ_CAT at the store (all ${col} values)` },
    { key: 'SALE_SHARE', label: 'SALE SHARE %', align: 'right', tip: `${v}’s share of the store’s MAJ_CAT sale — a guide for its CONT%`, render: r => pct(r.SALE_SHARE) },
    { key: 'MJ_DISP_Q', label: 'DISPLAY (MAJ_CAT)', align: 'right', tip: 'DISP_Q of the MAJ_CAT at the store (MJ grid) — 0 = no display, MBQ 0' },
    { key: 'MJ_MBQ', label: 'MJ MBQ', align: 'right', tip: 'MBQ of the MAJ_CAT at the store (MJ grid, 100%)' },
    { key: 'MJ_STK', label: 'MJ STOCK', align: 'right' },
    { key: 'MJ_NEED', label: 'MJ NEED', align: 'right', tip: 'MAJ_CAT need at the store — 0 = the store needs nothing of the MAJ_CAT now' },
    { key: 'NOTE', label: 'NOTE', w: 280, tip: 'Hover for the full text', render: r => <OneLine text={r.NOTE} /> },
  ]
  const artCols = [
    { key: 'RDC', label: 'RDC' },
    { key: 'GEN_ART_NUMBER', label: 'GEN_ART', render: r => <span className="font-semibold text-gray-800">{r.GEN_ART_NUMBER}</span> },
    { key: 'GEN_ART_DESC', label: 'DESCRIPTION', w: 260 },
    { key: 'CLR', label: 'CLR' },
    { key: 'MRP', label: 'MRP', align: 'right', render: r => r.MRP ?? '' },
    { key: 'SSN', label: 'SSN' },
    { key: 'M_VND_NM', label: 'VENDOR' },
    { key: 'ARTICLES', label: 'ARTICLES', align: 'right', tip: 'Variant articles (sizes) with stock' },
    { key: 'FNL_Q', label: 'RDC STOCK (FNL_Q)', align: 'right', render: r => <span className="font-semibold"><Num v={r.FNL_Q} /></span> },
    { key: 'STK_QTY', label: 'STK_QTY', align: 'right', tip: 'RDC stock before pending allocation' },
    { key: 'PEND_QTY', label: 'PEND_QTY', align: 'right', tip: 'Pending allocation held against it' },
  ]
  return (
    <div className={`fixed inset-0 z-[70] bg-black/30 flex items-center justify-center ${max ? 'p-2' : 'p-4'}`} onClick={onClose}>
      <div className={`bg-white rounded-lg shadow-2xl w-full flex flex-col ${max ? 'h-full' : 'max-w-7xl max-h-[92vh]'}`} onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <PackageSearch size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">{row.MAJ_CAT} · {col} {v}</span>
          <Chip meta={STATUS[row.STATUS]} text={row.STATUS_TEXT} />
          <span className="text-gray-500">{size ? 'sizes' : 'grid'} <OnChip r={row} size={size} /> ({size ? 'SZ_APPLICABLE' : 'flag'} {row.GRID_FLAG})</span>
          <span className="text-gray-500">{rdc ? `${rdc} stock against ${rdc} stores` : 'National — every RDC against every store'}</span>
          <div className="flex-1" />
          <button onClick={() => setMax(m => !m)} title={max ? 'Back to a window' : 'Full screen'}
            className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600">
            {max ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-2 flex-1 min-h-0">
          <div className="text-gray-700"><span className="font-semibold">Action: </span>{row.ACTION}</div>
          <div className="flex flex-wrap gap-1.5">
            {stats.map(([l, val, tip, cls]) => (
              <div key={l} title={typeof val === 'number' && Math.abs(val) >= 1000 ? `${tip}\n= ${fmt(val)}` : tip}
                className="px-2 py-1 rounded border border-gray-200 bg-gray-50 min-w-[92px]">
                <div className="text-[10px] font-semibold text-gray-500 whitespace-nowrap">{l}</div>
                <div className={`text-sm font-semibold tabular-nums ${cls || 'text-gray-800'}`}>{typeof val === 'number' ? fk(val) : val}</div>
              </div>
            ))}
          </div>
          <div className="flex gap-1 border-b border-gray-200">
            {[['stores', 'Stores', Store], ['articles', 'Articles at RDC', Boxes]].map(([k, l, Icon]) => (
              <button key={k} onClick={() => setTab(k)}
                className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${tab === k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                <Icon size={13} /> {l}{k === 'stores' && stores ? ` · ${fmt(stores.rows.length)}` : ''}{k === 'articles' && arts ? ` · ${fmt(arts.rows.length)}` : ''}
              </button>
            ))}
          </div>
          {tab === 'stores' && (!stores ? <Loading text="Reading the stores…" /> : (
            <>
              {!why && (
                <div className="flex items-center gap-1.5 text-[11px] text-gray-500">
                  <Loader2 size={12} className="animate-spin" /> Reading the last Listing & Alloc run for why stores with need were not sent…
                </div>
              )}
              {why && !why.none && <WhyPanel why={why} col={col} v={v} whyF={whyF} setWhyF={setWhyF} onOpen={setWhyOpen} />}
              <div className="flex flex-wrap items-center gap-1.5">
                <button onClick={() => setStf('')} className={`px-2 py-0.5 rounded border text-[11px] ${!stf ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-gray-200 text-gray-600'}`}>
                  All {fmt(stores.rows.length)}
                </button>
                {Object.entries(STORE_STATUS).filter(([k]) => counts[k]).map(([k, m]) => (
                  <button key={k} onClick={() => setStf(s => (s === k ? '' : k))} title={m.tip}
                    className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${m.cls} ${stf === k ? 'ring-2 ring-indigo-300' : ''}`}>
                    {m.label} {fmt(counts[k])}
                  </button>
                ))}
              </div>
              <GhTable id="stores" prefsPrefix={PREFS} displayFrom={`matrix.${grid.COLUMN}`} exportPage={PAGE} wrapHeader compact rows={storeRows} columns={inOrder(storeCols, ORDER.stores)} rowKey={r => r.ST_CD}
                totals={shown => Object.fromEntries(['MBQ', 'STK', 'NEED', 'SENT', 'SALE_7D', 'MC_SALE_7D', 'MJ_MBQ', 'MJ_STK', 'MJ_NEED']
                  .map(k => [k, <Num key={k} v={shown.reduce((a, r) => a + (Number(r[k]) || 0), 0)} />]))}
                stickyFirst maxHeight={max ? 'calc(100vh - 330px)' : '50vh'} csvName={`grid_stock_stores_${row.MAJ_CAT}_${col}_${v}`}
                emptyText={row.NO_GRID_ROW
                  ? `${col} ${v} is planned in ${stores.plan_table || 'the plan table'} but has no grid row at any store (no stock anywhere yet).`
                  : 'No stores.'} />
            </>
          ))}
          {tab === 'articles' && (!arts ? <Loading text="Reading the RDC stock…" /> : (
            <>
              {arts.note && <div className="text-amber-700">{arts.note}</div>}
              <GhTable id="articles" prefsPrefix={PREFS} displayFrom={`matrix.${grid.COLUMN}`} exportPage={PAGE} wrapHeader compact rows={arts.rows} columns={inOrder(artCols, ORDER.articles)}
                totals={shown => Object.fromEntries(['ARTICLES', 'FNL_Q', 'STK_QTY', 'PEND_QTY']
                  .map(k => [k, <Num key={k} v={shown.reduce((a, r) => a + (Number(r[k]) || 0), 0)} />]))}
                rowKey={r => `${r.RDC}|${r.GEN_ART_NUMBER}|${r.CLR}`} maxHeight={max ? 'calc(100vh - 300px)' : '50vh'}
                csvName={`grid_stock_articles_${row.MAJ_CAT}_${col}_${v}`} emptyText="No RDC stock in this value."
                toolbar={<span className="text-xs text-gray-500">RDC stock {fmt(arts.total)}</span>} />
            </>
          ))}
          {whyOpen !== undefined && (
            <WhyModal params={params} st={whyOpen} col={col} v={v} why={why} prefs={PREFS} page={PAGE} onClose={() => setWhyOpen(undefined)} />
          )}
          <div className="text-gray-400">
            {size
              ? <>Curve from {stores?.plan_table || 'Master_CONT_SZ'}: the store’s own curve; CO only when the store has no curve for the MAJ_CAT (as allocation reads it). Size MBQ = MJ MBQ × CONT for a size with RDC stock, scaled down when those sizes add up to more than 100%. </>
              : <>Plan from {stores?.plan_table || 'the plan table'}: the store’s own row, else CO, else none. </>}
            Need at 100% MBQ — allocation adds the run’s growth %, so it can still send a little more.
          </div>
        </div>
      </div>
    </div>
  )
}

function Loading({ text }) {
  return <div className="flex items-center gap-2 text-sm text-gray-500 py-8 justify-center"><Loader2 size={16} className="animate-spin" /> {text}</div>
}

// ── MAJ_CAT × value matrix ──────────────────────────────────────────────────
function MatrixTab({ rows, grid, onOpen, filters, onFilters }) {
  const values = useMemo(() => {
    const tot = {}
    rows.forEach(r => { tot[r.VALUE] = (tot[r.VALUE] || 0) + r.RDC_STOCK })
    const vs = Object.keys(tot)
    if (vs.every(x => RNG_ORDER.includes(x) || x === '(BLANK)' || x === 'NA')) {
      return vs.sort((a, b) => (RNG_ORDER.indexOf(a) + 1 || 99) - (RNG_ORDER.indexOf(b) + 1 || 99))
    }
    return vs.sort((a, b) => tot[b] - tot[a])
  }, [rows])
  const mrows = useMemo(() => {
    const by = {}
    rows.forEach(r => {
      const m = by[r.MAJ_CAT] || (by[r.MAJ_CAT] = { MAJ_CAT: r.MAJ_CAT, SEG: r.SEG, DIV: r.DIV, SUB_DIV: r.SUB_DIV, GRID_ON: r.GRID_ON, GRID_FLAG: r.GRID_FLAG, cells: {}, RDC_STOCK: 0, NOT_NEEDED: 0, NEED: 0 })
      m.cells[r.VALUE] = r
      m.RDC_STOCK += r.RDC_STOCK; m.NOT_NEEDED += r.NOT_NEEDED; m.NEED += r.NEED
    })
    return Object.values(by).sort((a, b) => b.NOT_NEEDED - a.NOT_NEEDED)
  }, [rows])
  if (values.length > 40) {
    return <div className="p-4 bg-amber-50 border border-amber-200 rounded text-sm text-amber-800">
      {grid.COLUMN} has {values.length} values in these rows — too many for a matrix. Use By value (filter a MAJ_CAT there).
    </div>
  }
  const cell = (m, v) => {
    const r = m.cells[v]
    if (!r) return <span className="text-gray-300">—</span>
    const st = STATUS[r.STATUS] || {}
    const tip = [`${m.MAJ_CAT} · ${grid.COLUMN} ${v} · ${st.label}`, `RDC stock ${fmt(r.RDC_STOCK)} · need ${fmt(r.NEED)} · can go ${fmt(r.CAN_GO)} · not needed ${fmt(r.NOT_NEEDED)}`,
      `Plan: own ${fmt(r.PLAN_OWN)} · CO ${fmt(r.PLAN_CO)} · none ${fmt(r.PLAN_NONE)}${r.CO_CONT != null ? ` · CO ${r.CO_CONT}%` : ''}`, r.ACTION, 'Click for stores and articles'].join('\n')
    return (
      <button onClick={e => { e.stopPropagation(); onOpen(r) }} title={tip}
        className={`px-1.5 rounded tabular-nums hover:ring-1 hover:ring-indigo-400 ${st.cell || ''}`}>
        {r.STATUS === 'NO_STOCK' ? <span title="need, no RDC stock">0 / <Num v={r.NEED} /></span>
          : r.STATUS === 'PLAN_NO_STOCK' ? <span title="planned, no RDC stock">plan</span> : <Num v={r.RDC_STOCK} />}
      </button>
    )
  }
  const cols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: m => <span className="font-semibold text-gray-800">{m.MAJ_CAT}</span> },
    { key: 'GRID_ON', label: isSize(grid) ? 'SIZES' : 'GRID', tip: onTip(grid), value: m => (m.GRID_ON ? 'ON' : 'OFF'), render: m => <OnChip r={m} size={isSize(grid)} /> },
    { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
    { key: 'RDC_STOCK', label: 'RDC STOCK', align: 'right', nofilter: true },
    { key: 'NOT_NEEDED', label: 'NOT NEEDED', align: 'right', nofilter: true, render: m => <span className={m.NOT_NEEDED > 0 ? 'font-semibold text-amber-700' : 'text-gray-400'}><Num v={m.NOT_NEEDED} /></span> },
    { key: 'NEED', label: 'NEED', align: 'right', nofilter: true, tip: NEED_TIP },
    ...values.map(v => ({
      key: `V:${v}`, label: v, align: 'right', nofilter: true, value: m => m.cells[v]?.RDC_STOCK ?? null,
      tip: `${grid.COLUMN} ${v}: RDC stock, coloured by status (hover a cell for need, plan and action; click for stores)`,
      render: m => cell(m, v),
    })),
  ]
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-gray-500">
        <span>Cell = RDC stock of the value; colour = status.</span>
        {Object.entries(STATUS).map(([k, m]) => <span key={k} className="inline-flex items-center gap-1"><span className={`px-1 rounded ${m.cell}`}>123</span>{m.label}</span>)}
      </div>
      <GhTable id={`matrix.${grid.COLUMN}`} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={mrows} columns={inOrder(cols, ORDER.matrix)} rowKey={m => m.MAJ_CAT}
        stickyFirst maxHeight="62vh" csvName={`grid_stock_matrix_${grid.COLUMN}`} emptyText="No rows."
        filters={filters} onFilters={onFilters}
        totals={shown => ({
          RDC_STOCK: <Num v={shown.reduce((a, m) => a + m.RDC_STOCK, 0)} />, NOT_NEEDED: <Num v={shown.reduce((a, m) => a + m.NOT_NEEDED, 0)} />,
          NEED: <Num v={shown.reduce((a, m) => a + m.NEED, 0)} />,
          ...Object.fromEntries(values.map(v => [`V:${v}`, <Num key={v} v={shown.reduce((a, m) => a + (m.cells[v]?.RDC_STOCK || 0), 0)} />])),
        })} />
    </div>
  )
}

// ── plan checks ─────────────────────────────────────────────────────────────
// mcs = the MAJ_CATs the page's filters leave (null = no filter), rdc = the RDC box
function ChecksTab({ grid, mcs, rdc, filters, onFilters }) {
  const [raw, setRaw] = useState(null)
  useEffect(() => {
    setRaw(null)
    gridStockValidationAPI.checks({ grid: grid.GRID }).then(r => setRaw(r.data?.data || { rows: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the plan check'); setRaw({ rows: [] }) })
  }, [grid.GRID])
  const data = useMemo(() => {
    if (!raw) return null
    const rows = raw.rows.filter(r => (!rdc || r.RDC === rdc) && (!mcs || mcs.has(r.MAJ_CAT)))
    return { ...raw, rows, majcats: new Set(rows.map(r => r.MAJ_CAT)).size, all: raw.rows.length }
  }, [raw, mcs, rdc])
  const cols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <span className="font-semibold text-gray-800">{r.MAJ_CAT}</span> },
    { key: 'ST_CD', label: 'ST_CD' }, { key: 'ST_NM', label: 'STORE' }, { key: 'RDC', label: 'RDC' },
    { key: 'PLAN_TOTAL', label: 'PLAN USED %', align: 'right', tip: `Σ CONT on the store’s grid rows of the MAJ_CAT — what Grid Builder used`,
      render: r => <span className="font-semibold text-red-700">{pct(r.PLAN_TOTAL)}</span> },
    { key: 'OWN_TOTAL', label: 'OWN PLAN %', align: 'right', tip: 'Σ of the store’s own rows in the plan table', render: r => pct(r.OWN_TOTAL) },
    { key: 'CO_ADDED', label: 'CO ADDED %', align: 'right', tip: 'CONT taken from CO for values the store’s own plan has no row for', render: r => pct(r.CO_ADDED) },
    { key: 'CO_VALUES', label: `${grid.COLUMN} FROM CO`, tip: 'The values whose CONT came from CO' },
  ]
  if (!data) return <Loading text="Checking the plan…" />
  return (
    <div className="space-y-2">
      <div className="text-xs text-gray-600">
        {data.note || (<>
          Store × MAJ_CAT whose {grid.COLUMN} plan, as Grid Builder used it, adds up to more than 100%: the store has its own rows in{' '}
          <span className="font-mono">{data.plan_table}</span> but none for a value, so the CO % for that value is added on top.{' '}
          <span className="font-semibold">{fmt(data.rows.length)}</span> store × MAJ_CAT in {fmt(data.majcats)} MAJ_CAT(s)
          {data.rows.length !== data.all && <> (of {fmt(data.all)} — the page’s filters apply)</>}. Fix: give the store a row for the value (0 if it should not take it).
        </>)}
      </div>
      <GhTable id={`checks.${grid.COLUMN}`} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={data.rows} columns={cols}
        filters={filters} onFilters={onFilters}
        rowKey={r => `${r.ST_CD}|${r.MAJ_CAT}`} stickyFirst maxHeight="62vh" csvName={`grid_stock_plan_above_100_${grid.COLUMN}`}
        emptyText="Every store’s plan adds up to 100% or less." />
    </div>
  )
}

export default function GridStockValidationPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : 'values'
  const gridQ = params.get('grid') || ''
  const rdc = params.get('rdc') || ''
  const st = params.get('st') || ''
  const on = params.get('on') || ''
  const mc = (params.get('mc') || '').toUpperCase()
  const dmc = (params.get('dmc') || '').toUpperCase()
  const dv = (params.get('dv') || '').toUpperCase()
  const basis = BASIS.find(b => b.k === (params.get('basis') || '')) || BASIS[0]
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  // column filters and search of the tables, held here so every tab uses the same ones
  const [colFilters, setColFilters] = useState({})
  const [search, setSearch] = useState('')
  const can = useAuthStore(s => s.can)
  const canExport = can(PAGE, 'EXPORT')

  const setQ = useCallback((patch) => {
    setParams(p => {
      const n = new URLSearchParams(p)
      Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
      return n
    }, { replace: true })
  }, [setParams])

  const load = useCallback(async (refresh = false) => {
    setLoading(true)
    try {
      const r = await gridStockValidationAPI.report({ ...(gridQ ? { grid: gridQ } : {}), ...(rdc ? { rdc } : {}), ...(on ? { on } : {}), ...(refresh ? { refresh: true } : {}) })
      setData(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not read the report')
    } finally {
      setLoading(false)
    }
  }, [gridQ, rdc, on])
  useEffect(() => { load() }, [load])
  // Grid Builder is rebuilding the grid: no rows yet, ask again every 30 s until it is done
  const building = data?.building
  useEffect(() => {
    if (!building) return undefined
    const t = setInterval(() => { if (!document.hidden) load() }, BUILD_RETRY_MS)
    return () => clearInterval(t)
  }, [building, load])

  const grid = data?.grid
  const gridList = data?.grids || (gridQ ? [{ GRID: gridQ, COLUMN: gridQ }] : [])
  // the clicked tab shows at once; a grid= the list does not know falls back to the one read
  const activeGrid = (gridList.find(g => g.GRID.toUpperCase() === gridQ.toUpperCase()) || grid || (building && { GRID: building.GRID }) || {}).GRID
  // pre = the MAJ_CAT and rows filters; rows = pre of the chosen status (By value)
  const pre = useMemo(() => {
    let out = data?.rows || []
    if (mc) out = out.filter(r => r.MAJ_CAT === mc)
    return basis.test ? out.filter(basis.test) : out
  }, [data, mc, basis])
  const rows = useMemo(() => (st ? pre.filter(r => r.STATUS === st) : pre), [pre, st])
  const pick = useMemo(() => (dmc && dv ? (data?.rows || []).find(r => r.MAJ_CAT === dmc && r.VALUE === dv) : null), [data, dmc, dv])
  const open = useCallback(r => setQ({ dmc: r.MAJ_CAT, dv: r.VALUE }), [setQ])
  // a value filter belongs to one grid's values
  useEffect(() => { setColFilters(f => { const { VALUE, ...rest } = f; return VALUE ? rest : f }) }, [grid?.GRID])

  const doExport = async () => {
    setExporting(true)
    try {
      saveBlob(await gridStockValidationAPI.export({ grid: grid?.GRID, ...(rdc ? { rdc } : {}), ...(on ? { on } : {}) }), 'grid_stock.xlsx')
    } catch {
      toast.error('Export failed')
    } finally {
      setExporting(false)
    }
  }

  const oc = data?.on_counts
  const rdcs = useMemo(() => data?.rdcs || [], [data])
  const cols = useMemo(() => (grid ? [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <span className="font-semibold text-gray-800">{r.MAJ_CAT}</span> },
    { key: 'VALUE', label: grid.COLUMN, render: r => <span className="font-semibold text-indigo-700">{r.VALUE}</span> },
    { key: 'GRID_ON', label: isSize(grid) ? 'SIZES' : 'GRID', tip: onTip(grid), value: r => (r.GRID_ON ? 'ON' : 'OFF'), render: r => <OnChip r={r} size={isSize(grid)} /> },
    { key: 'STATUS', label: 'STATUS', value: r => r.STATUS_TEXT, render: r => <Chip meta={STATUS[r.STATUS]} text={r.STATUS_TEXT} /> },
    { key: 'RDC_STOCK', label: 'RDC STOCK', align: 'right',
      tip: rdc ? `FNL_Q at ${rdc}` : `Σ FNL_Q of ARS_MSA_TOTAL over every RDC — hover a figure for ${rdcs.join(' / ') || 'each RDC'}`,
      render: r => (rdc ? <Num className="font-semibold" v={r.RDC_STOCK} /> : <RdcStock total={r.RDC_STOCK} by={r.MSA_BY} rdcs={rdcs} />) },
    { key: 'NOT_NEEDED', label: 'NOT NEEDED', align: 'right', tip: 'MAX(RDC stock − need, 0): stock the stores do not need in this value',
      render: r => <span className={r.NOT_NEEDED > 0 ? 'font-semibold text-amber-700' : 'text-gray-400'}><Num v={r.NOT_NEEDED} /></span> },
    { key: 'CAN_GO', label: 'CAN GO', align: 'right', tip: 'MIN(RDC stock, need)' },
    { key: 'NEED', label: 'NEED (100%)', align: 'right', tip: NEED_TIP, render: r => <span className={r.NEED > 0 ? 'text-rose-700' : 'text-gray-400'}><Num v={r.NEED} /></span> },
    { key: 'STORES_SHORT', label: 'STORES SHORT', align: 'right', render: r => <span><Fig v={r.STORES_SHORT} /><span className="text-gray-400"> / <Fig v={r.STORES} /></span></span> },
    { key: 'PLAN', label: 'PLAN OWN · CO · NONE', tip: `Stores whose CONT% for the value comes from their own row / the CO row / neither (${grid.PLAN_TABLE || 'no plan table: 1 / N'})`,
      value: r => r.PLAN_OWN, render: r => <span className="tabular-nums"><Fig v={r.PLAN_OWN} /> · <Fig v={r.PLAN_CO} /> · <span className={r.PLAN_NONE ? 'text-orange-700 font-semibold' : ''}><Fig v={r.PLAN_NONE} /></span></span> },
    { key: 'CO_CONT', label: 'CO CONT %', align: 'right', tip: 'The national (ST_CD = CO) CONT% for the value; blank = no CO row', render: r => pct(r.CO_CONT) },
    { key: 'PLANNED', label: 'STORES CONT > 0', align: 'right', tip: 'Stores with CONT% above 0 for the value (own row or CO)' },
    { key: 'AVG_CONT', label: 'AVG CONT %', align: 'right', tip: 'Average CONT% over those stores', render: r => pct(r.AVG_CONT) },
    { key: 'MBQ_STORES', label: 'STORES MBQ > 0', align: 'right' },
    { key: 'MBQ', label: 'MBQ (100%)', align: 'right' },
    { key: 'STORE_STK', label: 'STORE STOCK', align: 'right', tip: 'Incl. pending allocation' },
    { key: 'SALE_7D', label: 'SALE L-7', align: 'right', tip: 'Last 7 days sale of the value over the stores' },
    { key: 'UNPLANNED_SALE_STORES', label: 'SELLING, NO PLAN', align: 'right', tip: 'Stores with no CONT% for the value that sold it in the last 7 days (pcs after the ·)',
      render: r => (r.UNPLANNED_SALE_STORES ? <span className="font-semibold text-orange-700"><Fig v={r.UNPLANNED_SALE_STORES} /><span className="font-normal text-gray-400"> · <Num v={r.UNPLANNED_SALE_7D} /></span></span> : <span className="text-gray-300">0</span>) },
    { key: 'MJ_NEED', label: 'MAJ_CAT NEED', align: 'right', tip: 'Need of the MAJ_CAT as a whole (MJ grid) — 0 = it needs nothing now' },
    { key: 'ACTION', label: 'ACTION', w: 360, tip: 'One line per row — hover for the full text, or click the row', render: r => <OneLine text={r.ACTION} /> },
    { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
  ] : []), [grid, rdc, rdcs])

  // By value's rows after its column filters and search — what Matrix and Plan checks show too
  const colActive = Object.entries(colFilters).filter(([, f]) => filterActive(f)).length
  // every filter but the status → the tiles; then the status → Matrix and Plan checks
  const tileRows = useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    let out = pre.filter(r => cols.every(c => passColumn(colFilters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, cols.map(c => val(c, r))))
    return out
  }, [pre, cols, colFilters, search])
  const filtered = useMemo(() => (st ? tileRows.filter(r => r.STATUS === st) : tileRows), [tileRows, st])
  const anyFilter = !!(st || mc || basis.k || on || colActive || search.trim())
  const mcs = useMemo(() => (anyFilter ? new Set(filtered.map(r => r.MAJ_CAT)) : null), [anyFilter, filtered])
  const clearFilters = () => { setColFilters({}); setSearch(''); setQ({ st: '', mc: '', basis: '', on: '' }) }
  // the tiles follow every filter but the status (no filter = the server's summary)
  const s = useMemo(() => (data ? summarize(tileRows) : null), [data, tileRows])
  const valuesTotals = useCallback(shown => {
    const sum = k => <Num v={shown.reduce((a, r) => a + (Number(r[k]) || 0), 0)} />
    const by = {}
    shown.forEach(r => Object.entries(r.MSA_BY || {}).forEach(([x, q]) => { by[x] = (by[x] || 0) + q }))
    const stock = shown.reduce((a, r) => a + (r.RDC_STOCK || 0), 0)
    return {
      RDC_STOCK: rdc ? <Num v={stock} /> : <RdcStock total={stock} by={by} rdcs={rdcs} />,
      NOT_NEEDED: sum('NOT_NEEDED'), CAN_GO: sum('CAN_GO'), NEED: sum('NEED'),
      MBQ: sum('MBQ'), STORE_STK: sum('STORE_STK'), SALE_7D: sum('SALE_7D'),
    }
  }, [rdc, rdcs])

  const tiles = s ? [
    ...['NO_PLAN', 'MBQ_ZERO', 'AT_MBQ', 'MORE_THAN_NEED', 'OK', 'NO_STOCK', 'PLAN_NO_STOCK'].map(k => {
      const b = s.by_status[k] || {}
      return {
        k, label: STATUS[k].label, tip: STATUS[k].tip,
        value: k === 'NO_STOCK' ? fk(b.NEED) : k === 'PLAN_NO_STOCK' ? fk(b.CELLS) : fk(b.RDC_STOCK),
        sub: k === 'NO_STOCK' ? `need · ${fmt(b.CELLS)} values`
          : k === 'PLAN_NO_STOCK' ? `values · ${fmt(b.MAJ_CATS)} MAJ_CAT · not in MSA`
            : `${fmt(b.CELLS)} values · ${fmt(b.MAJ_CATS)} MAJ_CAT${k === 'MORE_THAN_NEED' ? ` · ${fk(b.NOT_NEEDED)} not needed` : ''}`,
        tone: { NO_PLAN: 'text-orange-700', MBQ_ZERO: 'text-amber-700', AT_MBQ: 'text-yellow-700', MORE_THAN_NEED: 'text-rose-700', OK: 'text-emerald-700', NO_STOCK: 'text-sky-700', PLAN_NO_STOCK: 'text-violet-700' }[k],
      }
    }),
  ] : []

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          <PackageSearch size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">Grid Stock Validation <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">
              RDC stock in each grid value against the CONT% plan and what the stores need — find stock with no plan or no need, plan it or arrange it at the RDC.
            </p>
          </div>
        </div>
        <div className="flex-1" />
        <label className="flex items-center gap-1 text-xs text-gray-600" title="National = every RDC’s stock against every store; an RDC = its stock against the stores it serves">
          RDC
          <select value={rdc} onChange={e => setQ({ rdc: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1 text-xs">
            <option value="">All RDCs (national)</option>
            {rdcs.map(x => <option key={x} value={x}>{x}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1 text-xs text-gray-600" title={BASIS.map(b => `${b.label}: ${b.tip}`).join('\n')}>
          Rows
          <select value={basis.k} onChange={e => setQ({ basis: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1 text-xs">
            {BASIS.map(b => <option key={b.k} value={b.k}>{b.label}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1 text-xs text-gray-600" title={onTip(grid)}>
          {isSize(grid) ? 'SZ_APPLICABLE' : 'Grid Hierarchy'}
          <select value={on} onChange={e => setQ({ on: e.target.value })} className="border border-gray-300 rounded px-1.5 py-1 text-xs">
            <option value="">On and off</option>
            <option value="on">On only{oc ? ` (${fmt(oc.on.MAJ_CATS)} MAJ_CAT)` : ''}</option>
            <option value="off">Off only{oc ? ` (${fmt(oc.off.MAJ_CATS)} MAJ_CAT)` : ''}</option>
          </select>
        </label>
        <button onClick={() => load(true)} disabled={loading} title="Read the grid table, the plan and the MSA again (otherwise kept 5 minutes)"
          className="flex items-center gap-1 px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Re-read
        </button>
        {canExport && (
          <button onClick={doExport} disabled={exporting || !data}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {exporting ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />} Export Excel
          </button>
        )}
      </div>

      {gridList.length > 0 && (
        <div className="flex flex-wrap gap-1 border-b-2 border-gray-200">
          {gridList.map(g => {
            const on = g.GRID === activeGrid
            return (
              <button key={g.GRID} onClick={() => !on && setQ({ grid: g.GRID, dmc: '', dv: '', mc: '' })}
                title={`${g.GRID}${g.ROLE ? ` · ${g.ROLE}` : ''}${g.BUILT_AT ? ` · built ${g.BUILT_AT}` : ''}${g.BUILDING ? ' · Grid Builder is rebuilding it now' : ''}`}
                className={`flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-semibold rounded-t border border-b-0 -mb-0.5 ${on ? 'bg-white border-gray-200 border-t-2 border-t-indigo-600 text-indigo-700' : 'bg-gray-50 border-transparent text-gray-500 hover:text-gray-800 hover:bg-gray-100'}`}>
                {on && loading && g.GRID !== grid?.GRID && <Loader2 size={12} className="animate-spin" />}
                {g.BUILDING && <Hammer size={11} className="text-amber-600" />}
                {g.COLUMN}
              </button>
            )
          })}
        </div>
      )}

      {!data && loading && <Loading text="Reading the grid, the CONT% plan and the MSA…" />}

      {building && (
        <div className="flex items-start gap-2 rounded border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-900">
          <Hammer size={16} className="mt-0.5 shrink-0 text-amber-600" />
          <div className="flex-1">
            <div className="font-semibold">Grid Builder is rebuilding {building.BUILDING_GRID} — the report waits for it</div>
            <div className="mt-0.5">{building.MESSAGE}</div>
            <div className="mt-0.5 text-amber-700">Checking again every 30 seconds{loading ? ' · checking…' : ''}.</div>
          </div>
          <button onClick={() => load()} disabled={loading}
            className="flex items-center gap-1 px-2.5 py-1 border border-amber-300 rounded bg-white hover:bg-amber-100 disabled:opacity-50">
            {loading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />} Try now
          </button>
        </div>
      )}

      {data && grid && (
        <>
          <div className="text-[11px] text-gray-500">
            <span className="font-semibold text-gray-700">{grid.COLUMN}</span> · {grid.ROLE_TEXT} · grid <span className="font-mono">{grid.TABLE}</span> built {grid.BUILT_AT || '?'}
            {' '}· plan <span className="font-mono">{grid.PLAN_TABLE || 'none (Grid Builder splits 1 / N)'}</span>
            {isSize(grid) ? ' (store’s own curve, CO only for a store with no curve — as allocation reads it)' : ' (store row, else CO, else none)'}
            {' '}· {rdc ? `${rdc} stock against ${rdc} stores` : 'national: every RDC against every store'} · read {data.computed_at}
          </div>
          {oc && isSize(grid) && (
            <div className="text-[11px] text-gray-600" title={SZ_ON_TIP}>
              SZ_APPLICABLE: sizes follow the curve for <button onClick={() => setQ({ on: 'on' })} className="font-semibold text-indigo-700 hover:underline">{fmt(oc.on.MAJ_CATS)} MAJ_CAT</button> ({fmt(oc.on.RDC_STOCK)} RDC stock)
              {' '}and not for <button onClick={() => setQ({ on: 'off' })} className="font-semibold text-gray-700 hover:underline">{fmt(oc.off.MAJ_CATS)}</button> ({fmt(oc.off.RDC_STOCK)}, N) — there sizes without CONT% get an even share of each option.
              {on && <> Showing <span className="font-semibold">{on === 'on' ? 'Y' : 'N'}</span> only · <button onClick={() => setQ({ on: '' })} className="text-indigo-600 hover:underline">show both</button></>}
            </div>
          )}
          {oc && !isSize(grid) && (
            <div className="text-[11px] text-gray-600" title={ON_TIP}>
              Grid Hierarchy: {grid.COLUMN} is <button onClick={() => setQ({ on: 'on' })} className="font-semibold text-indigo-700 hover:underline">on for {fmt(oc.on.MAJ_CATS)} MAJ_CAT</button> ({fmt(oc.on.RDC_STOCK)} RDC stock)
              {' '}and <button onClick={() => setQ({ on: 'off' })} className="font-semibold text-gray-700 hover:underline">off for {fmt(oc.off.MAJ_CATS)}</button> ({fmt(oc.off.RDC_STOCK)}) — where it is off, its plan does not limit allocation.
              {on && <> Showing <span className="font-semibold">{on === 'on' ? 'grid on' : 'grid off'}</span> only · <button onClick={() => setQ({ on: '' })} className="text-indigo-600 hover:underline">show both</button></>}
            </div>
          )}
          <div className="flex flex-wrap gap-2">
            <Tile label="RDC stock" value={fk(s.RDC_STOCK)} sub={`${fmt(s.CELLS)} values · ${fmt(s.MAJ_CATS)} MAJ_CAT`} on={!st}
              onClick={() => setQ({ st: '' })} info={tileInfo('RDC', s, isSize(grid))} />
            <Tile label="Can go" value={fk(s.CAN_GO)} sub="within the need" tone="text-emerald-700" info={tileInfo('CAN_GO', s, isSize(grid))} />
            <Tile label="Not needed" value={fk(s.NOT_NEEDED)} sub={s.RDC_STOCK ? `${Math.round(s.NOT_NEEDED / s.RDC_STOCK * 100)}% of the RDC stock` : ''}
              tone="text-amber-700" info={tileInfo('NOT_NEEDED', s, isSize(grid))} />
            <div className="w-px bg-gray-200 mx-1" />
            {tiles.map(t => (
              <Tile key={t.k} label={t.label} value={t.value} sub={t.sub} tone={t.tone} info={tileInfo(t.k, s, isSize(grid))}
                on={st === t.k} onClick={() => setQ({ st: st === t.k ? '' : t.k })} />
            ))}
          </div>

          <div className="flex gap-1 border-b border-gray-200 items-center">
            {TABS.map(t => {
              const Icon = t.icon
              const on = tab === t.k
              return (
                <button key={t.k} onClick={() => setQ({ tab: t.k })}
                  className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${on ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                  <Icon size={13} /> {t.label}
                </button>
              )
            })}
            <div className="flex-1" />
            {st && (
              <span className="text-xs px-2 py-0.5 rounded bg-indigo-50 border border-indigo-200 text-indigo-700">
                {STATUS[st]?.label} <button onClick={() => setQ({ st: '' })} className="align-middle ml-1"><X size={11} /></button>
              </span>
            )}
            {mc && (
              <span className="text-xs px-2 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700">
                MAJ_CAT {mc} <button onClick={() => setQ({ mc: '' })} className="align-middle ml-1"><X size={11} /></button>
              </span>
            )}
            {basis.k && (
              <span className="text-xs px-2 py-0.5 rounded bg-sky-50 border border-sky-200 text-sky-700">
                Rows: {basis.label} <button onClick={() => setQ({ basis: '' })} className="align-middle ml-1"><X size={11} /></button>
              </span>
            )}
            {(colActive > 0 || search.trim()) && (
              <span className="text-xs px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800"
                title="Column filters and search of By value — applied on every tab">
                {[colActive ? `${colActive} column filter${colActive > 1 ? 's' : ''}` : '', search.trim() ? `search “${search.trim()}”` : ''].filter(Boolean).join(' · ')}
                <button onClick={() => { setColFilters({}); setSearch('') }} className="align-middle ml-1"><X size={11} /></button>
              </span>
            )}
            {anyFilter && (
              <button onClick={clearFilters} className="text-xs text-indigo-600 hover:underline px-1"
                title="Clear the status, MAJ_CAT, rows, grid on / off, column filters and search">Clear all</button>
            )}
          </div>
          {anyFilter && (
            <div className="text-[11px] text-gray-500 -mt-1">
              Filters apply on every tab: {fmt(filtered.length)} value{filtered.length === 1 ? '' : 's'} in {fmt(mcs?.size || 0)} MAJ_CAT — Matrix shows these, Plan checks those MAJ_CATs{rdc ? ` at ${rdc}` : ''}.
            </div>
          )}

          {tab === 'values' && (
            <GhTable id={`values.${grid.COLUMN}`} prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={rows} columns={inOrder(cols, ORDER.values)}
              filters={colFilters} onFilters={setColFilters} search={search} onSearch={setSearch}
              totals={valuesTotals}
              rowKey={r => `${r.MAJ_CAT}|${r.VALUE}`} stickyFirst maxHeight="60vh" csvName={`grid_stock_${grid.COLUMN}${rdc ? `_${rdc}` : ''}`}
              onRowClick={open}
              rowClass={r => (r.MAJ_CAT === dmc && r.VALUE === dv ? 'bg-indigo-50' : '')}
              emptyText={st ? `No values with status “${STATUS[st]?.label}”.` : 'No values.'} />
          )}
          {tab === 'matrix' && <MatrixTab rows={filtered} grid={grid} onOpen={open} filters={colFilters} onFilters={setColFilters} />}
          {tab === 'checks' && <ChecksTab grid={grid} mcs={mcs} rdc={rdc} filters={colFilters} onFilters={setColFilters} />}
        </>
      )}
      {pick && grid && <DetailModal grid={grid} row={pick} rdc={rdc} rdcs={rdcs} onClose={() => setQ({ dmc: '', dv: '' })} />}
    </div>
  )
}
