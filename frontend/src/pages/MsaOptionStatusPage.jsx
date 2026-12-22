/**
 * Reports › MSA Option Status — every option with MSA (RDC) stock, company level (every
 * RDC together), and what a Listing & Alloc run did with it in the stores
 * (backend services/msa_option_status.py; every column's meaning, formula and source table
 * in msaOptionStatusHelp.js — the Help window and the header tips read it).
 *
 *   Stock      of the run by default: the run's own MSA snapshot (the MSA it read). The
 *              "Live stock" box switches the stock columns to the latest MSA.
 *   Only free stock  ticked by default: only options with free stock (FREE > 0); untick for
 *              every option with stock. A Rows choice (stock none free / sold out) unticks it.
 *   Stores     listed = the store has a display planned for the MAJ_CAT (MJ_DISP_Q > 0);
 *              stores with no display are counted apart (how many, their stock), not listed.
 *   Tiles      options, RDC stock, size sets; the run's listed store × options, requirement,
 *              sent, still required; the option's dispatch — click to filter.
 *   OPT_STATUS listed store × option counts after allocation (+ total) — click: options with
 *              at least one store in that status.
 *   Options    one row per option in column groups (option · dispatch & why · RDC stock · stores ·
 *              requirement & dispatch · status after · type before · attributes); a whole group
 *              moves (drag its header or ‹ ›), a column moves inside its group.
 *   By MAJ_CAT the options shown, added up per MAJ_CAT (click → its options; a MAJ_CAT picked
 *              stays one highlighted row of many).
 *   Why not sent  reasons over the options shown (click → options; the reason picked likewise).
 *   Option     click a row: Stores, Sizes (all stores or one store) and Check in SQL.
 * Filters apply on every tab and CASCADE (Table Standard 5.7): every filter's choices — tile
 * and chip counts, the Rows box (n), the By MAJ_CAT / Why not sent pickers, a column filter's
 * values (with row counts) — come from the rows every other filter leaves, never its own.
 * URL: ?run=&live=1&tab=&st=&sz=&os=&why=&mc=&rows=&o=MAJ_CAT|GEN_ART|CLR
 */
import { useState, useEffect, useMemo, useCallback } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import {
  PackageCheck, RefreshCw, Loader2, X, Table2, Layers, ListTree, Maximize2, Minimize2, Store, Ruler, ArrowLeft,
  HelpCircle, Database, Copy,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { msaOptionStatusAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, fmt, fk, Num, Fig } from '@/components/reports/GhTable'
import { passColumn, matchGlobal, filterActive } from '@/components/facons/ColumnFilter'
import { Hover, WhyCard, whyInfo, whyArea, remarkText, WHY_STAGE } from './GridStockWhy'
import { AllocNoteCell, AllocResultChip } from '@/components/reports/AllocNoteCell'
import { HoverTable } from '@/components/reports/HoverTable'
import { ArticleImageButton } from '@/components/reports/ArticleImage'
import {
  OPTION, OPTIONS_HELP, OPTION_GROUP, MAJCAT_HELP, REASON_HELP, STORE_HELP, SIZE_HELP, HELP_TABLES, GROUPS,
  bandsFor, tipOf, fillSrc, optionSql, OS_RULE_STEPS, osRuleG,
} from './msaOptionStatusHelp'

const PAGE = 'PAGE_MSA_OPTION_STATUS'   // its VIEW code; Export in backend access_pages/reports.py
const PREFS = 'msaOptionStatus.table.v2.'   // v2: column groups (2026-11-04)

// ── words ───────────────────────────────────────────────────────────────────
const STATUS = {
  NOT_SENT: { label: 'Needed, nothing sent', cls: 'bg-rose-50 text-rose-700 border-rose-200', tone: 'text-rose-700',
    tip: 'Listed stores needed the option in the run, and nothing of it was sent (shipped or held)' },
  PART_SENT: { label: 'Part sent, need left', cls: 'bg-amber-50 text-amber-800 border-amber-200', tone: 'text-amber-700',
    tip: 'Sent to some listed stores, but requirement is left in some (REQ LEFT > 0)' },
  ALL_SENT: { label: 'All need sent', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tone: 'text-emerald-700',
    tip: 'Every listed store’s requirement of the option was sent' },
  NO_REQ: { label: 'No store need', cls: 'bg-gray-50 text-gray-600 border-gray-200', tone: 'text-gray-600',
    tip: 'Listed stores, but none had requirement for it (store stock covers the target)' },
  NO_DISPLAY: { label: 'No display planned', cls: 'bg-orange-50 text-orange-700 border-orange-200', tone: 'text-orange-700',
    tip: 'In the run, but no store has a display planned for its MAJ_CAT (MJ_DISP_Q ≤ 0) — no listed store' },
  NOT_IN_RUN: { label: 'Not in the run', cls: 'bg-sky-50 text-sky-700 border-sky-200', tone: 'text-sky-700',
    tip: 'The run had no listing row of the option (stock came to the RDC after the run, or it was not listed anywhere)' },
}
const STATUS_KEYS = ['NOT_SENT', 'PART_SENT', 'ALL_SENT', 'NO_REQ', 'NO_DISPLAY', 'NOT_IN_RUN']
const SIZE_SET = {
  COMPLETE: { label: 'Complete sizes', short: 'Full', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tone: 'text-emerald-700',
    tip: 'Every size of the option has free RDC stock (FNL_Q > 0, all RDCs together) — sizes = the planned sizes (company CONT %) + any free size not planned' },
  BROKEN: { label: 'Broken sizes', short: 'Broken', cls: 'bg-amber-50 text-amber-800 border-amber-200', tone: 'text-amber-700',
    tip: 'Some sizes have free RDC stock, some have none (SIZES WITHOUT STOCK lists them)' },
  NO_FREE: { label: 'No free stock', short: 'No free', cls: 'bg-gray-50 text-gray-600 border-gray-200', tone: 'text-gray-600',
    tip: 'No size has free stock: the RDC stock is all pending allocation / held' },
}
const SIZE_KEYS = ['COMPLETE', 'BROKEN', 'NO_FREE']
export const OPT_STATUS = {
  NL: { label: 'NL · Newly listed', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tip: 'New option (TBL) sent and its display covered' },
  RL: { label: 'RL · Repeat listed', cls: 'bg-teal-50 text-teal-700 border-teal-200', tip: 'Live option refilled, or TBC sent to full cover' },
  WRL: { label: 'WRL · Waiting RL', cls: 'bg-amber-50 text-amber-800 border-amber-200', tip: 'Live option (RL): nothing sent this run' },
  UNQ: { label: 'UNQ · Unqualified', cls: 'bg-rose-50 text-rose-700 border-rose-200', tip: 'New option (TBL): nothing sent this run' },
  MIX: { label: 'MIX · Mixed', cls: 'bg-violet-50 text-violet-700 border-violet-200', tip: 'Sent something but the display is still under threshold (also TBC that got nothing), or MIX before allocation' },
  L: { label: 'L · Covered', cls: 'bg-gray-50 text-gray-600 border-gray-200', tip: 'Store already covered, no RDC stock or hold for it — never allocated' },
}
const OS_KEYS = ['NL', 'RL', 'WRL', 'UNQ', 'MIX', 'L']
// OPT_STATUS worked out (a kept run has no stamp): the rule, as a table on hover (Table Standard 7.3)
function OsRuleCard({ rule }) {
  return (
    <HoverTable title="Status after allocation, worked out by the listing’s rule (first match)" head={['#', 'THE STORE × OPTION', 'STATUS']}
      align={['right', 'left', 'left']} rows={OS_RULE_STEPS.map(([when, s], i) => [i + 1, when, <span key="s" className="font-semibold">{s}</span>])}
      note={`${osRuleG(rule)} — the run’s own settings. The listing stamps OPT_STATUS (Part 8.5) after it has kept the run’s rows, so a kept run has none; the working table, while it holds the latest run, has the stamp and it is used.`} />
  )
}
const OsRuleNote = ({ rule }) => (rule?.BASIS === 'RULE' ? (
  <Hover width={460} card={<OsRuleCard rule={rule} />}>
    <span className="text-[11px] text-gray-500 underline decoration-dotted cursor-help">worked out by the listing’s rule</span>
  </Hover>
) : null)
// FREE AFTER ALC: the sum behind it (every store of the option, also when store statuses are picked)
const FreeAftCard = ({ r }) => {
  const alc = r.ALC_ALL ?? r.ALC_Q
  return (
    <HoverTable title="Free stock after the run" align={['left', 'right']}
      rows={[['FREE BEFORE ALC', fmt(r.FREE)], ['− ALC_Q (allocated, every store)', fmt(alc)], ['− Held for stores', fmt(r.HELD_ALL)]]}
      foot={['FREE AFTER ALC', fmt(r.FREE_AFT)]}
      note={r.FREE - alc - (r.HELD_ALL || 0) < 0 ? 'The run took more than this stock shows: it stops at 0' : 'The run’s own MSA snapshot less what the run allocated and held'} />
  )
}
const OT_KEYS = ['RL', 'TBC', 'TBL', 'MIX', 'L']
// reason labels: the run's codes from msaAllocReviewReasons.js, the report codes (OPT_*) from GridStockWhy
const optWhy = whyInfo
const areaOfWhy = whyArea
const ROWS = [
  { k: '', label: 'All options with stock', tip: 'RDC stock (of the run, or now with Live stock), or free stock when the run read the MSA' },
  { k: 'pending', label: 'Stock, none free', tip: 'RDC stock but all of it pending allocation / held', test: r => r.STK > 0 && !(r.FREE > 0) },
  { k: 'gone', label: 'Sold out since the run', tip: 'Live stock only: free stock at the run, no RDC stock now', test: r => !(r.STK > 0) && r.MSA_RUN > 0, live: true },
]
// FREE SZ / SIZES with what makes up the sizes, for the cell's hover
const szText = (r) => (r.SZ ? `${fmt(r.SZ_FREE)}/${fmt(r.SZ)}` : '')
// FREE SZ CONT %: Σ company CONT % of the free planned sizes (4 / 5 → the 4 sizes' plan share)
const pctText = (v) => (v == null ? '' : `${Number(v).toLocaleString('en-IN', { maximumFractionDigits: 2 })}%`)
const contTone = (v) => (v == null ? '' : v >= 99.995 ? 'text-emerald-700' : v > 0 ? 'text-amber-700' : 'text-gray-400')
// the option's sizes on hover, size by size — a table, as every hover card (Table Standard 7.3):
// planned CONT %, free stock, available or not; the foot adds up the CONT % of the available and the
// not-available (no free stock) planned sizes
function SizeCard({ r }) {
  const plan = r.SZ_BASIS === 'PLAN'
  const full = (z) => z === 'A' || z === 'NA'
  const rows = (r.SZ_ROWS || []).map(([z, c, free, stk]) => [
    <span key="z" className="font-semibold">{z}</span>,
    c == null ? <span key="c" className="text-gray-400">{plan ? 'not planned' : '—'}</span> : pctText(c),
    free > 0 ? fmt(free) : <span key="f" className="text-gray-400">0{stk > 0 ? ` (stock ${fmt(stk)}, all pending / held)` : ''}</span>,
    // a one-size option: real sizes free beside the A / NA article are listed, not counted
    r.SZ_BASIS === 'ONE_SIZE' && !full(z) ? <span key="a" className="text-gray-500">free, not counted (A / NA is the option)</span>
      : free > 0 ? <span key="a" className="font-semibold text-emerald-700">✓ available</span> : <span key="a" className="font-semibold text-rose-600">✕ no stock</span>,
  ])
  const basis = plan ? `${fmt(r.SZ_PLAN)} planned sizes (company CONT %)${r.SZ_OFF_PLAN ? ' + free sizes not planned' : ''}`
    : r.SZ_BASIS === 'ONE_SIZE' ? 'one-size option: the A / NA article is the whole option (every size in one)'
      : r.SZ_BASIS === 'MSA' ? 'no company CONT % plan for the MAJ_CAT: the option’s sizes in the MSA' : ''
  const foot = r.SZ_FREE_CONT == null ? null : [
    [`Available ${fmt(r.SZ_FREE)} of ${fmt(r.SZ)}`, pctText(r.SZ_FREE_CONT), '', ''],
    [`No stock ${fmt((r.SZ || 0) - (r.SZ_FREE || 0))}`, pctText(r.SZ_MISS_CONT), '', ''],
    ...(plan && r.SZ_PLAN_CONT != null && Math.abs(r.SZ_PLAN_CONT - 100) > 0.01 ? [['The plan adds up to', pctText(r.SZ_PLAN_CONT), '', '']] : []),
  ]
  return (
    <HoverTable title={`Sizes of the option · ${basis}`} head={['SIZE', 'PLAN CONT %', 'FREE', 'AVAILABLE']} align={['left', 'right', 'right', 'left']}
      rows={rows} foot={foot} note={rows.length ? null : 'No size rows in the MSA'} />
  )
}
// the size card on hover — only when there is something to show: a 0 cell has no hover (user rule 2026-11-10)
const SzHover = ({ r, className, children }) => <Hover width={430} className={className} card={<SizeCard r={r} />}>{children}</Hover>

// A count opens its rows (Table Standard 7.7, user rule 2026-11-10): a store figure above 0 is a link
// to the option's stores that make it up; 0 is plain. all = no-display stores count too (else listed only)
const up = (v) => String(v ?? '').trim().toUpperCase()
const ST_KEYS = ['OLD', 'NEW', 'UPC']        // store status (ST_STATUS) shown on their own; the rest = other / blank
const stLabel = (v) => up(v) || '(blank)'
const FOCUS_PFX = { SS: 'STORE STATUS ', OS: 'STATUS AFTER ', OT: 'TYPE BEFORE ' }
const ST_TONE = { OLD: 'bg-slate-50 text-slate-700 border-slate-200', NEW: 'bg-emerald-50 text-emerald-700 border-emerald-200', UPC: 'bg-violet-50 text-violet-700 border-violet-200' }
const always = () => true
const DRILL = {
  RUN_STORES: { all: true, test: always },
  NO_DISP_STORES: { all: true, test: s => !s.DISPLAY },
  NO_DISP_STK_STORES: { all: true, test: s => !s.DISPLAY && s.ST_STK > 0 },
  NO_DISP_STK: { all: true, test: s => !s.DISPLAY && s.ST_STK > 0 },
  NO_DISP_SENT: { all: true, test: s => !s.DISPLAY && s.SENT > 0 },
  ALC_Q: { all: true, test: s => s.SHIP > 0 },
  STORES: { test: always },
  REQ_STORES: { test: s => s.REQ > 0 }, REQ: { test: s => s.REQ > 0 },
  NO_REQ_STORES: { test: s => !(s.REQ > 0) },
  SENT_STORES: { test: s => s.SENT > 0 }, SENT: { test: s => s.SENT > 0 },
  LEFT_STORES: { test: s => s.REQ_LEFT > 0 }, REQ_LEFT: { test: s => s.REQ_LEFT > 0 },
  NONE_STORES: { test: s => s.REQ > 0 && !(s.SENT > 0) },
  IN_ALLOC: { test: s => Number(s.LISTED) === 1 && (s.ELIG == null || Number(s.ELIG) === 1) },
  ST_STK_STORES: { test: s => s.ST_STK > 0 }, ST_STK: { test: s => s.ST_STK > 0 },
  OS_TOTAL: { test: always }, OT_TOTAL: { test: always },
  ...Object.fromEntries(['NL', 'RL', 'WRL', 'UNQ', 'MIX', 'L'].map(k => [`OS_${k}`, { test: s => s.OPT_STATUS === k }])),
  ...Object.fromEntries(['RL', 'TBC', 'TBL', 'MIX', 'L'].map(k => [`OT_${k}`, { test: s => up(s.OPT_TYPE) === k }])),
  // the store's own status at the run (ST_STATUS): OLD / NEW / UPC, the rest (blank / other) together
  ...Object.fromEntries(ST_KEYS.map(k => [`SS_${k}`, { test: s => up(s.ST_STATUS) === k }])),
  SS_OTHER: { test: s => !ST_KEYS.includes(up(s.ST_STATUS)) }, SS_TOTAL: { test: always },
}
const sum = (rows, k) => rows.reduce((a, r) => a + (Number(r[k]) || 0), 0)

// ── Store status pick on the page (user, 2026-11-10: "456 stores listed → check them by status too") ──
// every store figure of an option counts only the stores of the statuses picked; stock, sizes and the run's
// pool (MSA_RUN / MSA_LEFT) stay the option's. The service keeps each option's store figures per bucket:
// SSB = the one bucket of all its store rows, else SSP {bucket: [ss_fields values]} + SSR {bucket: reasons}.
const SS_BUCKETS = [...ST_KEYS, 'OTHER']
const SS_LABEL = { OLD: 'OLD', NEW: 'NEW', UPC: 'UPC', OTHER: 'OTHER / BLANK' }
const ssBucket = (v) => (ST_KEYS.includes(up(v)) ? up(v) : 'OTHER')
const dispatchStatus = (o) => (!o.RUN_STORES ? 'NOT_IN_RUN' : !o.STORES ? 'NO_DISPLAY' : !(o.REQ > 0) ? 'NO_REQ'
  : !(o.SENT > 0) ? 'NOT_SENT' : o.REQ_LEFT >= 0.5 ? 'PART_SENT' : 'ALL_SENT')     // = the service's dispatch_status
const byCode = (a, b) => (a < b ? -1 : a > b ? 1 : 0)
// the option's row for the store statuses picked (sel, a Set): its store figures added up over those buckets,
// the figures worked out from them again (as the service does); null = no store row of those statuses in the run
function forStatus(r, sel, F) {
  if (r.SSB) return sel.has(r.SSB) ? r : null
  if (!r.SSP) return null
  const has = Object.keys(r.SSP)
  const bs = has.filter(b => sel.has(b))
  if (!bs.length) return null
  if (bs.length === has.length) return r
  const o = { ...r, ALC_ALL: r.ALC_ALL ?? r.ALC_Q }      // FREE AFTER ALC stays the option's: its hover uses every store's ALC_Q
  F.forEach((f, i) => { o[f] = bs.reduce((a, b) => a + (Number(r.SSP[b][i]) || 0), 0) })
  SS_BUCKETS.forEach(b => { if (!bs.includes(b)) o[`SS_${b}`] = 0 })
  o.SENT = o.SHIP + o.HOLD_RUN
  o.NO_REQ_STORES = o.STORES - o.REQ_STORES
  o.PART_STORES = Math.max(o.LEFT_STORES - o.NONE_STORES, 0)
  o.OS_OTHER = Math.max(o.STORES - OS_KEYS.reduce((a, k) => a + (o[`OS_${k}`] || 0), 0), 0)
  o.OT_OTHER = Math.max(o.STORES - OT_KEYS.reduce((a, k) => a + (o[`OT_${k}`] || 0), 0), 0)
  o.OS_TOTAL = o.OT_TOTAL = o.SS_TOTAL = o.STORES
  o.STATUS = dispatchStatus(o)
  const m = {}
  bs.forEach(b => (r.SSR?.[b] || []).forEach(([c, s, n, q]) => {
    const key = `${c}\u0001${s}`
    const x = m[key] || (m[key] = { CODE: c, STAGE: s, STORES: 0, QTY: 0 })
    x.STORES += n; x.QTY += q
  }))
  o.REASONS = Object.values(m).sort((a, b) => b.QTY - a.QTY || b.STORES - a.STORES || byCode(String(a.CODE), String(b.CODE)))
  o.WHY = o.REASONS[0]?.CODE || null
  o.WHY_STAGE = o.REASONS[0]?.STAGE || null
  o.WHY_STORES = o.REASONS[0]?.STORES || 0
  return o
}
// TOTAL row of a CONT % column: the average over the options shown that have one (a % does not add up)
const contAvg = (rows, k = 'SZ_FREE_CONT') => {
  const v = rows.filter(r => r[k] != null)
  if (!v.length) return null
  return <span title={`average over ${fmt(v.length)} options with a size plan`}>avg {pctText(Math.round((sum(v, k) / v.length) * 100) / 100)}</span>
}
const pct = (a, b) => (b ? `${Math.round((a / b) * 100)}%` : '')
const okey = (r) => `${r.MAJ_CAT}|${r.GEN_ART_NUMBER}|${r.CLR}`
const red = (v) => <span className={v > 0 ? 'font-semibold text-rose-700' : 'text-gray-400'}><Num v={v} /></span>
const green = (v) => <span className={v > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Num v={v} /></span>
const dim = (v) => <span className={v ? '' : 'text-gray-300'}><Fig v={v} /></span>

function Chip({ meta, text, title }) {
  if (!meta) return <span>{text}</span>
  return <span title={title === null ? undefined : (title || meta.tip)} className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-semibold whitespace-nowrap ${meta.cls}`}>{text || meta.label}</span>
}

function ByRdc({ total, by, rdcs, bold }) {
  const parts = rdcs.filter(x => by?.[x])
  if (!parts.length) return <Num v={total} className={bold ? 'font-semibold' : ''} />
  return (
    <Hover width={200} card={<HoverTable head={['RDC', 'QTY']} align={['left', 'right']} rows={parts.map(x => [x, fmt(by[x])])} foot={['Total', fmt(total)]} />}>
      <Num v={total} className={`${bold ? 'font-semibold' : ''} underline decoration-dotted underline-offset-2 cursor-help`} />
    </Hover>
  )
}

function WhyText({ code, stage, extra, hint }) {
  if (!code) return null
  return (
    <Hover className="block truncate cursor-help" width={360}
      card={<WhyCard code={code} stage={stage} extra={extra} hint={hint} />}>
      <span className="inline-block w-1.5 h-1.5 rounded-full mr-1 align-middle" style={{ background: areaOfWhy(code).c }} />
      <span className="underline decoration-dotted underline-offset-2">{optWhy(code).label}</span>
    </Hover>
  )
}
// reasons with their figures — a table, as every hover card (Table Standard 7.3)
const ReasonRows = ({ rows, unit = 'stores' }) => {
  const st = rows.some(x => x.STORES != null)
  return (
    <HoverTable className="mt-2" title={<span className="text-[10px] uppercase tracking-wide text-gray-500">Requirement not sent, by reason</span>}
      head={['REASON', 'QTY', ...(st ? [(unit || 'stores').toUpperCase()] : [])]} align={['left', 'right', 'right']}
      rows={rows.slice(0, 10).map(x => [
        <span key="r"><span className="inline-block w-1.5 h-1.5 rounded-full mr-1 align-middle" style={{ background: areaOfWhy(x.CODE).c }} />{optWhy(x.CODE).label}</span>,
        <Fig key="q" v={x.QTY} />, ...(st ? [x.STORES != null ? fmt(x.STORES) : ''] : [])])}
      note={rows.length > 10 ? `+ ${rows.length - 10} more` : null} />
  )
}

function Tile({ label, value, sub, tone = 'text-gray-900', onClick, on, tip }) {
  return (
    <button onClick={onClick} title={tip} disabled={!onClick}
      className={`text-left bg-white border rounded-lg px-3 py-2 min-w-[130px] ${onClick ? 'hover:border-indigo-300 hover:shadow-sm' : 'cursor-default'} ${on ? 'border-indigo-400 ring-1 ring-indigo-200' : 'border-gray-200'}`}>
      <div className="text-[11px] text-gray-500 whitespace-nowrap">{label}</div>
      <div className={`text-xl font-bold tabular-nums ${tone}`}>{value}</div>
      {sub && <div className="text-[11px] text-gray-400 whitespace-nowrap">{sub}</div>}
    </button>
  )
}

function Loading({ text }) {
  return <div className="flex items-center gap-2 text-sm text-gray-500 py-8 justify-center"><Loader2 size={16} className="animate-spin" /> {text}</div>
}

// a column from the help: label + tip (what · how · source) + group, page bits on top
const helpCol = (help, sources, key, extra = {}) => ({ key, label: help[key]?.label || key, tip: tipOf(help[key], sources), ...extra })

function stockWords(stock) {
  if (!stock) return { band: 'RDC STOCK', short: 'RDC stock', line: '' }
  if (stock.BASIS === 'RUN') {
    return { band: `RDC STOCK AT RUN · MSA #${stock.SEQ ?? '?'}`, short: 'RDC stock at the run',
      line: `the run’s own MSA snapshot (#${stock.SEQ ?? '?'}${stock.AT ? `, worked out ${stock.AT}` : ''}; ${stock.TABLE} [${stock.FILTER}])` }
  }
  return { band: `RDC STOCK NOW · LIVE MSA #${stock.SEQ ?? '?'}`, short: 'RDC stock now (live)',
    line: `the latest MSA (#${stock.SEQ ?? '?'}${stock.AT ? `, worked out ${stock.AT}` : ''}; ${stock.TABLE} [${stock.FILTER}]) — its pending follows the ledger after every approve / DO while its stock stays at the MSA’s stock date` }
}

// ── Help: every column, how it is worked out and where it is read from ─────
function HelpModal({ data, onClose }) {
  const [tab, setTab] = useState('options')
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  const sources = data?.sources
  const t = HELP_TABLES.find(x => x.k === tab) || HELP_TABLES[0]
  const rows = Object.entries(t.help).map(([k, h], i) => ({
    N: i + 1, KEY: k.startsWith('_') ? '' : k, GROUP: tab === 'options' ? (GROUPS[OPTION_GROUP[k]]?.label || (k === 'MAJ_CAT' ? '(first column)' : '')) : '',
    LABEL: h.label, WHAT: h.what, ALGO: h.algo, SRC: fillSrc(h.src, sources),
  }))
  const cols = [
    { key: 'LABEL', label: 'COLUMN', w: 170, render: r => <span className="font-semibold text-gray-800">{r.LABEL}</span> },
    ...(tab === 'options' ? [{ key: 'GROUP', label: 'GROUP', w: 150 }] : []),
    { key: 'WHAT', label: 'WHAT IT IS', w: 260, wrap: true },
    { key: 'ALGO', label: 'HOW IT IS WORKED OUT', w: 420, wrap: true },
    { key: 'SRC', label: 'SOURCE (TABLE.COLUMN [FILTER])', w: 300, wrap: true, render: r => <span className="font-mono text-[10px]">{r.SRC}</span> },
    { key: 'KEY', label: 'FIELD', w: 120, render: r => <span className="font-mono text-[10px] text-gray-500">{r.KEY}</span> },
  ]
  const sw = stockWords(data?.stock)
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-7xl max-h-[92vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2 px-4 py-3 border-b border-gray-100">
          <HelpCircle size={16} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">MSA Option Status — every column, how it is worked out and where it is read from</span>
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-3 flex-1 min-h-0">
          <div className="grid md:grid-cols-2 gap-3">
            <div className="space-y-1 text-gray-700">
              <div><span className="font-semibold">Row: </span>{OPTION}.</div>
              <div><span className="font-semibold">RDC stock: </span>{sw.line || '—'}. Tick <span className="font-semibold">Live stock</span> for the latest MSA instead.</div>
              <div><span className="font-semibold">Listed store: </span>a store × option row of the run whose store has a display planned for the MAJ_CAT (MJ_DISP_Q &gt; 0). Stores with no display are not counted as listed; they are shown apart (how many, their stock of the option). Every store count, requirement, sent and reason is over listed stores.</div>
              <div><span className="font-semibold">Only free stock </span>(ticked by default): only options with free stock (FREE &gt; 0) — every tile, total and tab counts those. Untick it for every option with RDC stock.</div>
              <div><span className="font-semibold">PENDING counts the sizes × RDCs that hold stock: </span>Σ PEND_QTY where STK_QTY &gt; 0. Pending on a size × RDC with no stock takes nothing off stock (FREE = MAX(STK − PEND − HOLD, 0) row by row), so it is shown apart as PENDING, NO STOCK. RDC STOCK − PENDING − HOLD = FREE except on rows whose pending is above their stock.</div>
              <div><span className="font-semibold">Why live pending can differ: </span>the latest MSA re-syncs PEND_QTY from the open ledger (ARS_PEND_ALC) after every approve and delivery order, but keeps STK_QTY at its stock date — after a DO the pieces leave pending while the stock still holds them until the next MSA, so live FREE can be higher than what the run left.</div>
            </div>
            <div>
              <div className="font-semibold text-gray-700 mb-1">Tables this report read{data?.run ? ` for run ${data.run.SESSION_ID}` : ''}</div>
              <table className="w-full border border-gray-200 text-[11px]">
                <tbody>
                  {Object.entries(sources || {}).map(([k, s]) => (
                    <tr key={k} className="border-b border-gray-100 align-top">
                      <td className="px-2 py-1 font-semibold text-gray-600 whitespace-nowrap">{{ LISTING: 'Listing', ALLOC: 'Allocator rows', STOCK: 'RDC stock', PENDING_LEDGER: 'Pending ledger' }[k] || k}</td>
                      <td className="px-2 py-1 font-mono">{s.TABLE}</td>
                      <td className="px-2 py-1 font-mono text-gray-600">{s.FILTER || '—'}{s.NOTE ? <div className="font-sans text-gray-400">{s.NOTE}</div> : null}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="text-[10px] text-gray-400 mt-1">Open an option and its <span className="font-semibold">Check in SQL</span> tab for queries that give its figures.</div>
            </div>
          </div>
          <div className="flex gap-1 border-b border-gray-200">
            {HELP_TABLES.map(x => (
              <button key={x.k} onClick={() => setTab(x.k)}
                className={`px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${tab === x.k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                {x.label}
              </button>
            ))}
          </div>
          <GhTable id={`help.${tab}`} prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={cols} rowKey={r => r.N}
            maxHeight="52vh" csvName={`msa_option_status_columns_${tab}`} stickyFirst />
        </div>
      </div>
    </div>
  )
}

// ── the option window ───────────────────────────────────────────────────────
function SqlChecks({ sources, opt, rule }) {
  const qs = useMemo(() => optionSql(sources, opt, rule), [sources, opt, rule])
  const copy = (sql) => {
    navigator.clipboard?.writeText(sql).then(() => toast.success('SQL copied')).catch(() => toast.error('Could not copy'))
  }
  return (
    <div className="space-y-3">
      <div className="text-gray-500">Run these in SSMS on Rep_Data to check the figures of this option — the same tables and filters the report read.</div>
      {qs.map(q => (
        <div key={q.title} className="border border-gray-200 rounded">
          <div className="flex items-center gap-2 px-2 py-1 bg-gray-50 border-b border-gray-200">
            <span className="font-semibold text-gray-700">{q.title}</span>
            <div className="flex-1" />
            <button onClick={() => copy(q.sql)} className="flex items-center gap-1 px-2 py-0.5 border border-gray-300 rounded bg-white hover:bg-gray-50"><Copy size={11} /> Copy</button>
          </div>
          <pre className="px-2 py-1.5 text-[11px] font-mono text-gray-800 whitespace-pre-wrap">{q.sql}</pre>
        </div>
      ))}
    </div>
  )
}

function OptionModal({ opt, run, rdcs, live, sources, stock, onClose, focus, onFocus, ssSel, ssText, osRule, onBack }) {
  const [tab, setTab] = useState('stores')
  const [st, setSt] = useState(null)               // the store whose sizes show (null = every store)
  const [stores, setStores] = useState(null)
  const [sizes, setSizes] = useState(null)
  const [osF, setOsF] = useState('')
  const [whyF, setWhyF] = useState('')
  const [ssF, setSsF] = useState('')               // the store's own status (ST_STATUS): OLD / NEW / UPC / (blank)
  const [noDisp, setNoDisp] = useState(false)      // show the stores with no display too
  const [max, setMax] = useState(() => { try { return localStorage.getItem(`${PREFS}max`) === '1' } catch { return false } })
  useEffect(() => { try { localStorage.setItem(`${PREFS}max`, max ? '1' : '0') } catch { /* private window */ } }, [max])
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  const params = useMemo(() => ({ maj_cat: opt.MAJ_CAT, gen_art: opt.GEN_ART_NUMBER, clr: opt.CLR,
    ...(run?.SESSION_ID ? { session_id: run.SESSION_ID } : {}) }), [opt, run])
  const slow = run && run.SOURCE !== 'WORKING'
  useEffect(() => {
    setStores(null)
    msaOptionStatusAPI.stores(params).then(r => setStores(r.data?.data || { rows: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the stores'); setStores({ rows: [] }) })
  }, [params])
  useEffect(() => {
    if (tab !== 'sizes') return
    setSizes(null)
    msaOptionStatusAPI.sizes({ ...params, ...(st ? { st_cd: st } : {}), ...(live ? { live: true } : {}) })
      .then(r => setSizes(r.data?.data || { sizes: [] }))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the sizes'); setSizes({ sizes: [] }) })
  }, [params, tab, st, live])
  const openStore = useCallback((w) => { setSt(w); setTab('sizes') }, [])

  // the page's Store status pick: only those stores (opt's figures already count only them)
  const inPick = useMemo(() => (r) => !ssSel || ssSel.has(ssBucket(r.ST_STATUS)), [ssSel])
  const pickRows = useMemo(() => (stores?.rows || []).filter(inPick), [stores, inPick])
  const listed = useMemo(() => pickRows.filter(r => r.DISPLAY), [pickRows])
  // the figure clicked on the page (Table Standard 7.7): only the stores that make it up
  // a group's short label ("OLD", "MIX") gets its group in front: STORE STATUS OLD, STATUS AFTER MIX
  const fd = focus && DRILL[focus] ? { key: focus, ...DRILL[focus],
    label: `${/^(SS|OS|OT)_/.test(focus) ? FOCUS_PFX[focus.slice(0, 2)] : ''}${OPTIONS_HELP[focus]?.label || focus}` } : null
  useEffect(() => { if (focus) { setTab('stores'); setOsF(''); setWhyF(''); setSsF('') } }, [focus, opt])
  const shownStores = useMemo(() => {
    if (fd) return (fd.all ? pickRows : listed).filter(fd.test)
    return noDisp ? pickRows : listed
  }, [noDisp, pickRows, listed, focus])   // eslint-disable-line react-hooks/exhaustive-deps
  // the three chip filters: OPT_STATUS after allocation, the reason not sent, the store's own status
  const passOs = (r) => !osF || r.OPT_STATUS === osF
  const passWhy = (r) => !whyF || r.WHY === whyF
  const passSs = (r) => !ssF || stLabel(r.ST_STATUS) === ssF
  const storeRows = useMemo(() => shownStores.filter(r => passOs(r) && passWhy(r) && passSs(r)),
    [shownStores, osF, whyF, ssF])   // eslint-disable-line react-hooks/exhaustive-deps
  const noDispN = pickRows.length - listed.length
  const storeName = useMemo(() => Object.fromEntries((stores?.rows || []).map(r => [r.WERKS, r.ST_NAME])), [stores])
  const S = (key, extra) => helpCol(STORE_HELP, sources, key, extra)
  const storeCols = [
    S('WERKS', { render: r => <span className="font-semibold text-gray-800">{r.WERKS}</span> }),
    S('ST_NAME', { w: 150 }),
    S('RDC'),
    S('DISPLAY', { value: r => (r.DISPLAY ? `Planned (${fmt(r.DISP_Q)})` : 'No display'),
      render: r => (r.DISPLAY ? <span className="text-gray-600"><Fig v={r.DISP_Q} /></span> : <span className="text-orange-700 font-semibold">No display</span>) }),
    S('ST_STATUS', { value: r => stLabel(r.ST_STATUS),
      render: r => <span className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-semibold ${ST_TONE[up(r.ST_STATUS)] || 'bg-gray-50 text-gray-500 border-gray-200'}`}>{stLabel(r.ST_STATUS)}</span> }),
    S('OPT_TYPE'),
    S('OPT_STATUS', { render: r => <Chip meta={OPT_STATUS[r.OPT_STATUS]} text={r.OPT_STATUS} /> }),
    S('ST_STK', { align: 'right' }), S('OPT_MBQ', { align: 'right' }), S('I_ROD', { align: 'right' }),
    S('REQ', { align: 'right', render: r => <Num v={r.REQ} className={r.REQ > 0 ? '' : 'text-gray-400'} /> }),
    S('SENT', { align: 'right', render: r => <span className={r.SENT > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Num v={r.SENT} />{r.HOLD ? <span className="text-gray-400"> (<Fig v={r.HOLD} /> held)</span> : ''}</span> }),
    S('REQ_LEFT', { align: 'right', render: r => red(r.REQ_LEFT) }),
    S('WHY', { w: 230, value: r => optWhy(r.WHY).label,
      render: r => <WhyText code={r.WHY} stage={r.WHY_STAGE} hint="Click the row: this store’s sizes"
        extra={r.ALLOC_CODES?.length ? <ReasonRows rows={r.ALLOC_CODES.map(x => ({ ...x, STORES: null }))} unit="" /> : null} /> }),
    S('WHY_STAGE', { value: r => WHY_STAGE[r.WHY_STAGE] || r.WHY_STAGE }),
    S('ALLOC_STATUS'),
    S('MSA_RUN', { align: 'right' }), S('MSA_LEFT', { align: 'right' }),
    S('VAR', { value: r => (r.VAR == null ? '' : `${fmt(r.VAR_FNL ?? 0)} / ${fmt(r.VAR)}`) }),
    S('ST_RANK', { align: 'right' }), S('MJ_REQ_REM', { align: 'right' }),
    S('ELIG_REASON'), S('LISTED_REASON', { w: 200 }),
    S('ALLOC_RESULT', { value: r => r.ALLOC_RESULT || '', render: r => <AllocResultChip row={r} /> }),
    S('ALLOC_NOTE', { w: 360, value: r => r.ALLOC_NOTE || '', render: r => <AllocNoteCell row={r} maxWidth={360} /> }),
    S('REMARKS', { w: 320, value: r => remarkText(r.REMARKS), render: r => <span title={r.REMARKS || ''}>{remarkText(r.REMARKS)}</span> }),
    { key: 'ZONE', label: 'ZONE' }, { key: 'STATE', label: 'STATE' },
  ]
  // cascading (Table Standard 5.7): each chip row counts the stores the OTHER two picks leave (status
  // after allocation · reason not sent · store status) — inside the clicked figure's stores when one is open
  const osCounts = useMemo(() => {
    const c = {}
    shownStores.filter(r => passWhy(r) && passSs(r)).forEach(r => { c[r.OPT_STATUS] = (c[r.OPT_STATUS] || 0) + 1 })
    return c
  }, [shownStores, whyF, ssF])   // eslint-disable-line react-hooks/exhaustive-deps
  const osTotal = useMemo(() => shownStores.filter(r => passWhy(r) && passSs(r)).length, [shownStores, whyF, ssF])   // eslint-disable-line react-hooks/exhaustive-deps
  const whyCounts = useMemo(() => {
    const c = {}
    shownStores.filter(r => r.REQ_LEFT > 0 && passOs(r) && passSs(r)).forEach(r => {
      const x = c[r.WHY] || (c[r.WHY] = { CODE: r.WHY, STAGE: r.WHY_STAGE, STORES: 0, QTY: 0 }); x.STORES += 1; x.QTY += r.REQ_LEFT
    })
    return Object.values(c).sort((a, b) => b.QTY - a.QTY)
  }, [shownStores, osF, ssF])   // eslint-disable-line react-hooks/exhaustive-deps
  const ssBase = useMemo(() => shownStores.filter(r => passOs(r) && passWhy(r)), [shownStores, osF, whyF])   // eslint-disable-line react-hooks/exhaustive-deps
  const ssCounts = useMemo(() => {
    const c = {}
    ssBase.forEach(r => { const k = stLabel(r.ST_STATUS); c[k] = (c[k] || 0) + 1 })
    return c
  }, [ssBase])
  // OLD / NEW / UPC first, then any other status, (blank) last; a picked status stays listed (0) so it can be cleared
  const ssKeys = useMemo(() => {
    const ks = new Set(Object.keys(ssCounts))
    if (ssF) ks.add(ssF)
    return [...ks].sort((a, b) => (ST_KEYS.indexOf(a) + 1 || (a === '(blank)' ? 99 : 50)) - (ST_KEYS.indexOf(b) + 1 || (b === '(blank)' ? 99 : 50)) || a.localeCompare(b))
  }, [ssCounts, ssF])

  const Z = (key, extra) => helpCol(SIZE_HELP, sources, key, extra)
  const sw = stockWords(stock)
  const sizeBands = [
    { key: 'STK', label: sw.band, head: GROUPS.STOCK.head, th: GROUPS.STOCK.th, line: GROUPS.STOCK.line, tip: sw.line },
    { key: 'RUN', label: 'THE RUN', head: GROUPS.QTY.head, th: GROUPS.QTY.th, line: GROUPS.QTY.line, tip: 'The run’s allocator rows of the variant' },
  ]
  const sizeCols = [
    Z('SZ', { render: r => <span className="font-semibold text-gray-800">{r.SZ}</span> }),
    Z('VAR_ART', { render: r => r.VAR_ART ?? <span className="text-gray-400">— no article</span> }),
    // one store: its own size plan, as the allocator used it (store plan, else CO) — user 2026-11-18
    Z('PLAN', { align: 'right', sortValue: r => r.PLAN ?? -1, value: r => (r.PLAN == null ? '' : Math.round(r.PLAN * 1000) / 10),
      ...(st && sizes?.store === st ? (sizes.plan_src === 'ST'
        ? { label: `CONT % PLAN · ${st}`, tip: `Store ${st}’s own size plan for ${opt.MAJ_CAT} (Master_CONT_SZ, ST_CD = ${st}) — the plan the allocator uses for this store (CONT_SRC ST). Blank: not in its plan.` }
        : { label: 'CONT % PLAN · CO', tip: `Store ${st} has no size plan of its own for ${opt.MAJ_CAT}, so the company plan (CO) — as the allocator does (CONT_SRC CO). Blank: not planned.` }) : {}),
      render: r => (r.PLAN == null ? <span className="text-gray-300">not planned</span> : `${Math.round(r.PLAN * 1000) / 10}%`) }),
    Z('STK', { align: 'right', band: 'STK' }),
    Z('PEND', { align: 'right', band: 'STK' }),
    Z('PEND_NO_STK', { align: 'right', band: 'STK', render: r => dim(r.PEND_NO_STK) }),
    Z('FREE', { align: 'right', band: 'STK', render: r => <span className={r.FREE > 0 ? '' : 'text-rose-600'}><ByRdc total={r.FREE} by={r.FREE_BY} rdcs={rdcs} bold /></span> }),
    Z('POOL', { align: 'right', band: 'RUN' }), Z('END', { align: 'right', band: 'RUN' }),
    Z('STORES', { align: 'right', band: 'RUN' }), Z('REQ_STORES', { align: 'right', band: 'RUN' }), Z('REQ', { align: 'right', band: 'RUN' }),
    Z('SENT_STORES', { align: 'right', band: 'RUN' }), Z('SENT', { align: 'right', band: 'RUN', render: r => green(r.SENT) }),
    Z('HELD_STORES', { align: 'right', band: 'RUN' }), Z('HELD', { align: 'right', band: 'RUN', render: r => red(r.HELD) }),
    Z('CODE', { w: 230, band: 'RUN', value: r => optWhy(r.CODE).label,
      render: r => <WhyText code={r.CODE} extra={r.REASONS?.length > 1 ? <ReasonRows rows={r.REASONS} /> : null} /> }),
    Z('PAK_SZ', { align: 'right' }),
  ]
  const storeSizeCols = [
    Z('SZ', { render: r => <span className="font-semibold text-gray-800">{r.SZ}</span> }), Z('VAR_ART'),
    Z('CONT', { align: 'right', render: r => (r.CONT == null ? '' : `${Math.round(r.CONT * 1000) / 10}%`) }),
    Z('SZ_MBQ', { align: 'right' }), Z('SZ_STK', { align: 'right' }), Z('REQ', { align: 'right' }),
    Z('SHIP', { align: 'right', render: r => green(r.SHIP) }), Z('HOLD', { align: 'right' }),
    Z('HELD', { align: 'right', render: r => red(r.HELD) }), Z('STATUS'),
    Z('CODE', { w: 230, value: r => optWhy(r.CODE).label, render: r => <WhyText code={r.CODE} /> }),
    Z('POOL', { align: 'right' }), Z('LEFT', { align: 'right' }), Z('ROUND', { align: 'right' }), Z('SRC_RDC'), Z('PAK_SZ', { align: 'right' }),
    Z('ALLOC_RESULT', { value: r => r.ALLOC_RESULT || '', render: r => <AllocResultChip row={r} /> }),
    Z('ALLOC_NOTE', { w: 360, value: r => r.ALLOC_NOTE || '', render: r => <AllocNoteCell row={r} maxWidth={360} /> }),
    Z('REMARK', { w: 320, value: r => remarkText(r.REMARK), render: r => <span title={r.REMARK || ''}>{remarkText(r.REMARK)}</span> }),
  ]

  const stats = [
    [sw.band.split(' · ')[0], opt.STK, `STK_QTY, every RDC — ${sw.line}`, '', opt.STK_BY],
    [opt.FREE_AFT == null ? 'FREE' : 'FREE BEFORE ALC', opt.FREE, `FNL_Q > 0 — what allocation ${opt.FREE_AFT == null ? 'can send' : 'could send before the run'}`, opt.FREE > 0 ? 'text-indigo-700' : 'text-gray-500', opt.FREE_BY],
    ['PENDING', opt.PEND, `PEND_QTY on the sizes × RDCs with stock${opt.PEND_NO_STK ? ` · ${fmt(opt.PEND_NO_STK)} more on sizes × RDCs with no stock (takes nothing off stock)` : ''}`],
    ['FREE SZ / SIZES', szText(opt) || '0', opt.SZ_FREE > 0 ? <SizeCard key="sz" r={opt} /> : 'No size has free stock'],
    ['NO STOCK SZ CONT %', opt.SZ_MISS_CONT == null ? '—' : pctText(opt.SZ_MISS_CONT), OPTIONS_HELP.SZ_MISS_CONT.what, opt.SZ_MISS_CONT > 0 ? 'text-rose-700' : ''],
    ['ALC_Q', opt.ALC_Q, OPTIONS_HELP.ALC_Q.what],
    ...(opt.FREE_AFT == null ? [] : [['FREE AFTER ALC', opt.FREE_AFT, opt.FREE > 0 ? <FreeAftCard key="fa" r={opt} /> : 'No free stock before the run', opt.FREE_AFT > 0 ? 'text-indigo-700' : 'text-rose-600']]),
    ['LEFT AT RUN END', opt.MSA_LEFT, 'What the run left'],
    ['STORES LISTED', opt.STORES, `Display planned · ${fmt(opt.RUN_STORES)} stores in the run`],
    ['NO DISPLAY', opt.NO_DISP_STORES, `Not listed: no display planned for ${opt.MAJ_CAT} · ${fmt(opt.NO_DISP_STK_STORES)} hold ${fmt(opt.NO_DISP_STK)} pcs of the option`, opt.NO_DISP_STORES ? 'text-orange-700' : ''],
    ['WITH NEED', opt.REQ_STORES, 'Listed stores with requirement'],
    ['REQUIREMENT', opt.REQ, OPTIONS_HELP.REQ.algo],
    ['SENT', opt.SENT, `Shipped + held · ${fmt(opt.SENT_STORES)} stores`, 'text-emerald-700'],
    ['REQ LEFT', opt.REQ_LEFT, `${fmt(opt.LEFT_STORES)} listed stores still short (${fmt(opt.NONE_STORES)} got nothing)`, opt.REQ_LEFT > 0 ? 'text-rose-700' : ''],
  ]
  return (
    <div className={`fixed inset-0 z-[70] bg-black/30 flex items-center justify-center ${max ? 'p-2' : 'p-4'}`} onClick={onClose}>
      <div className={`bg-white rounded-lg shadow-2xl w-full flex flex-col ${max ? 'h-full' : 'max-w-7xl max-h-[92vh]'}`} onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          {onBack && (      // opened from MSA vs Alloc Review: the window covers the page header, so Back is here too
            <button onClick={onBack} title="Back to Reports › MSA vs Alloc Review, where you came from"
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100">
              <ArrowLeft size={13} /> Back to MSA vs Alloc Review
            </button>
          )}
          <PackageCheck size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">{opt.MAJ_CAT} · {opt.GEN_ART_NUMBER} · {opt.CLR}</span>
          <ArticleImageButton ga={opt.GEN_ART_NUMBER} clr={opt.CLR} size={15} className="!ml-0 border border-gray-200" />
          <span className="text-gray-500 truncate max-w-[320px]" title={opt.DESC}>{opt.DESC}</span>
          <Chip meta={STATUS[opt.STATUS]} />
          {(() => {
            const chip = <Chip meta={SIZE_SET[opt.SIZE_SET]} text={`${SIZE_SET[opt.SIZE_SET]?.label} ${szText(opt)}${opt.SZ_FREE_CONT != null ? ` · ${pctText(opt.SZ_FREE_CONT)} of plan` : ''}`} title={opt.SZ_FREE > 0 ? null : undefined} />
            return opt.SZ_FREE > 0 ? <SzHover r={opt}>{chip}</SzHover> : chip     // no hover on 0 free sizes
          })()}
          <div className="flex-1" />
          {run && <span className="text-gray-400">Run {run.SESSION_ID} · stock {stock?.BASIS === 'RUN' ? 'at the run' : 'live'}</span>}
          <button onClick={() => setMax(m => !m)} title={max ? 'Back to a window' : 'Full screen'} className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600">
            {max ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-2 flex-1 min-h-0">
          <div className="flex flex-wrap gap-1.5">
            {stats.map(([l, v, tip, cls, by]) => {
              const box = (
                <div key={l} title={typeof tip === 'string' ? tip : undefined} className="px-2 py-1 rounded border border-gray-200 bg-gray-50 min-w-[92px]">
                  <div className="text-[10px] font-semibold text-gray-500 whitespace-nowrap">{l}</div>
                  <div className={`text-sm font-semibold tabular-nums ${cls || 'text-gray-800'}`}>
                    {by ? <ByRdc total={v} by={by} rdcs={rdcs} /> : typeof v === 'number' ? fk(v) : v ?? ''}
                  </div>
                </div>
              )
              // a card (not a line of text) shows as a table on hover (Table Standard 7.3)
              return typeof tip === 'string' || !tip ? box : <Hover key={l} width={300} card={tip}>{box}</Hover>
            })}
          </div>
          {opt.SZ_MISSING && <div className="text-amber-700">No free stock in size{opt.SZ_MISSING.includes(',') ? 's' : ''}: <span className="font-semibold">{opt.SZ_MISSING}</span></div>}
          {opt.NO_DISP_SENT > 0 && <div className="text-rose-700">The run sent {fmt(opt.NO_DISP_SENT)} to stores with no display — check those stores.</div>}
          {ssSel && (
            <div className="px-2 py-1 rounded border border-violet-200 bg-violet-50 text-violet-800">
              Store status on the page: <span className="font-semibold">{ssText}</span> — the figures and the stores here are only those stores
              {stores ? <> ({fmt(pickRows.length)} of {fmt(stores.rows?.length || 0)} store rows of the option)</> : ''}. Stock, sizes and the run’s pool are the option’s.
            </div>
          )}
          {fd && (
            <div className="flex flex-wrap items-center gap-2 px-2 py-1 rounded border border-indigo-200 bg-indigo-50 text-indigo-800">
              <span>Only the stores behind <span className="font-semibold">{fd.label}</span> ({fmt(opt[fd.key])}{/STORES|IN_ALLOC|_TOTAL|^O[ST]_|^SS_/.test(fd.key) ? '' : ' pcs'})
                {stores ? <> · <span className="font-semibold">{fmt(shownStores.length)}</span> store{shownStores.length === 1 ? '' : 's'}</> : ''}
                {/^NO_DISP/.test(fd.key) ? ' · stores with no display' : fd.all ? ' · listed and no-display stores' : ' · listed stores'}</span>
              <button onClick={() => onFocus?.('')} className="flex items-center gap-1 px-1.5 py-0.5 rounded border border-indigo-300 bg-white hover:bg-indigo-100">
                <X size={11} /> Show every store
              </button>
            </div>
          )}
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-gray-500">{fd ? 'These stores after allocation:' : 'Listed stores after allocation:'}</span>
            <button onClick={() => setOsF('')} className={`px-2 py-0.5 rounded border text-[11px] ${!osF ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-gray-200 text-gray-600'}`}>
              Total {fmt(stores ? osTotal : opt.STORES)}
            </button>
            {OS_KEYS.filter(k => (stores ? osCounts[k] || osF === k : opt[`OS_${k}`])).map(k => (
              <button key={k} onClick={() => setOsF(s => (s === k ? '' : k))} title={OPT_STATUS[k].tip}
                className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${OPT_STATUS[k].cls} ${osF === k ? 'ring-2 ring-indigo-300' : ''}`}>
                {OPT_STATUS[k].label} {fmt(stores ? osCounts[k] || 0 : opt[`OS_${k}`])}
              </button>
            ))}
            <OsRuleNote rule={stores?.os_rule || osRule} />
            {!fd && (stores ? noDispN : opt.NO_DISP_STORES) > 0 && (
              <label className="flex items-center gap-1 ml-2 text-orange-700" title="Stores with no display planned for the MAJ_CAT are not listed stores — tick to see them in the table">
                <input type="checkbox" checked={noDisp} onChange={e => setNoDisp(e.target.checked)} />
                Show {fmt(stores ? noDispN : opt.NO_DISP_STORES)} stores with no display
              </label>
            )}
          </div>
          {stores && ssKeys.length > 0 && (
            // the store's own status at the run (ST_STATUS) — counts follow the other two picks (cascading)
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-gray-500" title={STORE_HELP.ST_STATUS.algo}>Store status:</span>
              <button onClick={() => setSsF('')} className={`px-2 py-0.5 rounded border text-[11px] ${!ssF ? 'border-indigo-500 bg-indigo-50 text-indigo-700' : 'border-gray-200 text-gray-600'}`}>
                All {fmt(ssBase.length)}
              </button>
              {ssKeys.map(k => (
                <button key={k} onClick={() => setSsF(s => (s === k ? '' : k))}
                  className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${ST_TONE[k] || 'bg-gray-50 text-gray-500 border-gray-200'} ${ssF === k ? 'ring-2 ring-indigo-300' : ''}`}>
                  {k} {fmt(ssCounts[k] || 0)}
                </button>
              ))}
            </div>
          )}
          {whyCounts.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-gray-500">Requirement not sent:</span>
              {whyCounts.slice(0, 8).map(x => (
                <Hover key={x.CODE} width={360} card={<WhyCard code={x.CODE} stage={x.STAGE} hint="Click: only these stores" />}>
                  <button onClick={() => { setTab('stores'); setWhyF(f => (f === x.CODE ? '' : x.CODE)) }}
                    className={`px-2 py-0.5 rounded border text-[11px] border-gray-200 bg-white hover:bg-gray-50 ${whyF === x.CODE ? 'ring-2 ring-indigo-300' : ''}`}>
                    <span className="inline-block w-1.5 h-1.5 rounded-full mr-1 align-middle" style={{ background: areaOfWhy(x.CODE).c }} />
                    {optWhy(x.CODE).label} <span className="text-gray-500 tabular-nums">· {fk(x.QTY)} · {fmt(x.STORES)} st</span>
                  </button>
                </Hover>
              ))}
              {whyF && <button onClick={() => setWhyF('')} className="text-indigo-600 hover:underline">show every store</button>}
            </div>
          )}
          <div className="flex gap-1 border-b border-gray-200">
            {[['stores', 'Stores', Store], ['sizes', 'Sizes', Ruler], ['sql', 'Check in SQL', Database]].map(([k, l, Icon]) => (
              <button key={k} onClick={() => setTab(k)}
                className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${tab === k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                <Icon size={13} /> {l}{k === 'stores' && stores ? ` · ${fmt(storeRows.length)}` : ''}{k === 'sizes' && st ? ` · ${st}` : ''}
              </button>
            ))}
          </div>
          {tab === 'stores' && (!stores ? <Loading text={slow ? 'Reading the stores from the run’s history (an older run takes about half a minute)…' : 'Reading the stores…'} /> : (
            <GhTable id="stores" prefsPrefix={PREFS} displayFrom="options" exportPage={PAGE} wrapHeader compact rows={storeRows} columns={storeCols}
              rowKey={r => r.WERKS} stickyFirst maxHeight={max ? 'calc(100vh - 340px)' : '48vh'}
              csvName={`msa_option_stores_${opt.MAJ_CAT}_${opt.GEN_ART_NUMBER}_${opt.CLR}`}
              onRowClick={r => openStore(r.WERKS)}
              rowClass={r => (r.DISPLAY ? '' : 'bg-orange-50/60')}
              totals={shown => Object.fromEntries(['ST_STK', 'OPT_MBQ', 'REQ', 'SENT', 'REQ_LEFT'].map(k => [k, <Num key={k} v={sum(shown, k)} />]))}
              emptyText={opt.RUN_STORES ? 'No stores match.' : 'The run had no listing row of this option (its stock came after the run, or it was not listed).'} />
          ))}
          {tab === 'sizes' && (
            <>
              <div className="flex items-center gap-2">
                {st ? (
                  <>
                    <button onClick={() => setSt(null)} className="flex items-center gap-1 px-2 py-0.5 border border-gray-300 rounded hover:bg-gray-50"><ArrowLeft size={12} /> Every store</button>
                    <span className="font-semibold text-gray-700">Store {st}{storeName[st] ? ` · ${storeName[st]}` : ''}</span>
                    <span className="text-gray-500">— its size rows in the run, then the option’s sizes for this store</span>
                  </>
                ) : <span className="text-gray-500">Every store of the run · click a store in Stores for one store’s sizes</span>}
              </div>
              {!sizes ? <Loading text={slow ? 'Reading the sizes from the run’s history…' : 'Reading the sizes…'} /> : (
                <>
                  {st && (
                    <GhTable id="store-sizes" prefsPrefix={PREFS} displayFrom="options" exportPage={PAGE} wrapHeader compact rows={sizes.store_sizes || []}
                      columns={storeSizeCols} rowKey={r => `${r.VAR_ART}|${r.SZ}`} maxHeight="30vh"
                      csvName={`msa_option_sizes_${opt.MAJ_CAT}_${opt.GEN_ART_NUMBER}_${opt.CLR}_${st}`}
                      totals={shown => Object.fromEntries(['SZ_MBQ', 'SZ_STK', 'REQ', 'SHIP', 'HOLD', 'HELD'].map(k => [k, <Num key={k} v={sum(shown, k)} />]))}
                      emptyText="The allocator made no size rows for this store (the option was held back before allocation — see WHY in Stores)." />
                  )}
                  <GhTable id="sizes" prefsPrefix={PREFS} displayFrom="options" exportPage={PAGE} wrapHeader compact rows={sizes.sizes || []} columns={sizeCols} bands={sizeBands}
                    rowKey={r => r.VAR_ART} maxHeight={max ? 'calc(100vh - 380px)' : '40vh'}
                    csvName={`msa_option_sizes_${opt.MAJ_CAT}_${opt.GEN_ART_NUMBER}_${opt.CLR}${st ? `_${st}` : ''}`}
                    totals={shown => Object.fromEntries(['STK', 'PEND', 'PEND_NO_STK', 'FREE', 'REQ', 'SENT', 'HELD'].map(k => [k, <Num key={k} v={sum(shown, k)} />]))}
                    emptyText="No variants." />
                  <div className="text-gray-400">Stock columns: {stockWords(sizes.stock).line}. The run’s columns {st ? `for store ${st}` : 'over every store'} (pool columns are the variant’s, once).
                    {' '}CONT % PLAN: {st && sizes.store === st
                      ? (sizes.plan_src === 'ST' ? `store ${st}’s own plan (Master_CONT_SZ now), as the allocator uses it` : `the company plan (CO) — store ${st} has no plan of its own for ${opt.MAJ_CAT}`)
                      : 'the company plan (CO); pick a store for its own plan'}.</div>
                </>
              )}
            </>
          )}
          {tab === 'sql' && <SqlChecks sources={sources} opt={opt} rule={stores?.os_rule || osRule} />}
        </div>
      </div>
    </div>
  )
}

// ── the page ────────────────────────────────────────────────────────────────
export default function MsaOptionStatusPage() {
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  // opened from MSA vs Alloc Review (MSA REM OPTS: an option's store count): where to go back to — only that page
  const [backTo] = useState(() => { const b = params.get('back') || ''; return b.startsWith('/reports/msa-alloc') ? b : '' })
  const tab = ['options', 'majcat', 'reasons'].includes(params.get('tab')) ? params.get('tab') : 'options'
  const runQ = params.get('run') || ''
  const live = params.get('live') === '1'
  const st = params.get('st') || ''
  const sz = params.get('sz') || ''
  const os = params.get('os') || ''
  const whyQ = params.get('why') || ''
  const mc = (params.get('mc') || '').toUpperCase()
  const rowsK = ROWS.find(b => b.k === (params.get('rows') || '') && (!b.live || live)) || ROWS[0]
  // Only free stock: on unless free=0; a Rows choice (none free / sold out) turns it off
  const freeOnly = !rowsK.k && params.get('free') !== '0'
  const oQ = params.get('o') || ''
  const fQ = params.get('f') || ''     // the store figure clicked: the option window opens on those stores (7.7)
  const ssQ = params.get('ss') || ''   // store statuses picked (OLD,UPC …): the store figures count only those stores
  const ssSel = useMemo(() => new Set(ssQ.split(',').map(up).filter(b => SS_BUCKETS.includes(b))), [ssQ])
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [help, setHelp] = useState(false)
  const [colFilters, setColFilters] = useState({})
  const [search, setSearch] = useState('')
  const can = useAuthStore(s => s.can)
  const canExport = can(PAGE, 'EXPORT')   // the tables' Export ▾ follows it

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
      const r = await msaOptionStatusAPI.report({ ...(runQ ? { session_id: runQ } : {}), ...(live ? { live: true } : {}), ...(refresh ? { refresh: true } : {}) })
      setData(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not read the report')
    } finally {
      setLoading(false)
    }
  }, [runQ, live])
  useEffect(() => { load() }, [load])

  const run = data?.run
  const stock = data?.stock
  const isLive = !!stock && stock.BASIS !== 'RUN'      // live MSA: no FREE AFTER ALC (its pending already takes off an approved run)
  const sources = data?.sources
  const sw = stockWords(stock)
  const rdcs = useMemo(() => data?.rdcs || [], [data])
  const raw = useMemo(() => data?.rows || [], [data])     // every store
  // the Store status pick: each option's store figures over the statuses picked (options with none of
  // those stores in the run drop out); every filter, tile, total and tab below works on these rows
  const all = useMemo(() => (ssSel.size ? raw.map(r => forStatus(r, ssSel, data?.ss_fields || [])).filter(Boolean) : raw),
    [raw, ssSel, data])
  const bands = useMemo(() => bandsFor(sw.band), [sw.band])

  const cols = useMemo(() => {
    const C = (key, extra = {}) => helpCol(OPTIONS_HELP, sources, key, { band: OPTION_GROUP[key], ...extra })
    // a store figure above 0 opens the option's stores behind it (Table Standard 7.7); 0 stays plain
    const dr = (key, r, inner) => (Number(r[key]) > 0 && DRILL[key] ? (
      <button type="button" onClick={e => { e.stopPropagation(); setQ({ o: okey(r), f: key }) }}
        className="underline decoration-dotted underline-offset-2 hover:text-indigo-700 hover:decoration-solid cursor-pointer">{inner}</button>
    ) : inner)
    const D = (key, extra = {}) => C(key, { align: 'right', ...extra, render: r => dr(key, r, extra.render ? extra.render(r) : <Fig v={r[key]} />) })
    // GEN_ART / CLR: the link that opens the option window (the only way to open it from the table)
    const OpenLink = ({ r, cls, children }) => (
      <button type="button" onClick={e => { e.stopPropagation(); setQ({ o: okey(r), f: '' }) }} title="Open the option: store by store, sizes, SQL"
        className={`underline decoration-dotted underline-offset-2 hover:decoration-solid cursor-pointer ${cls}`}>{children}</button>
    )
    return [
      C('MAJ_CAT', { render: r => <span className="font-semibold text-gray-800">{r.MAJ_CAT}</span> }),
      // the option window opens from GEN_ART or CLR only (user, 2026-11-10) — a click elsewhere on the
      // row does nothing, so hovers and figure links work freely
      C('GEN_ART_NUMBER', { render: r => <><OpenLink r={r} cls="font-semibold text-indigo-700">{r.GEN_ART_NUMBER}</OpenLink><ArticleImageButton ga={r.GEN_ART_NUMBER} clr={r.CLR} /></> }),
      C('CLR', { render: r => <OpenLink r={r} cls="text-indigo-700">{r.CLR}</OpenLink> }), C('DESC', { w: 200 }),
      C('STATUS', { value: r => STATUS[r.STATUS]?.label || r.STATUS, render: r => <Chip meta={STATUS[r.STATUS]} /> }),
      C('WHY', { w: 240, value: r => (r.WHY ? optWhy(r.WHY).label : ''),
        render: r => <WhyText code={r.WHY} stage={r.WHY_STAGE} extra={r.REASONS?.length ? <ReasonRows rows={r.REASONS} /> : null} hint="Click GEN_ART or CLR: store by store" /> }),
      C('SIZE_SET', { value: r => SIZE_SET[r.SIZE_SET]?.short || r.SIZE_SET,
        render: r => <Chip meta={SIZE_SET[r.SIZE_SET]} text={SIZE_SET[r.SIZE_SET]?.short} /> }),
      // one column: free sizes / sizes ("3 / 5" in the CSV so a spreadsheet does not read a date);
      // the size-by-size card on hover — not on a 0 (no free size)
      C('SZ_FREE', { align: 'right', value: r => (r.SZ ? `${r.SZ_FREE} / ${r.SZ}` : ''), sortValue: r => (r.SZ ? r.SZ_FREE / r.SZ + r.SZ / 1e4 : -1),
        render: r => (!r.SZ ? '' : r.SZ_FREE > 0
          ? <SzHover r={r} className={`cursor-help underline decoration-dotted underline-offset-2 ${r.SZ_FREE >= r.SZ ? 'text-emerald-700' : 'text-amber-700'}`}>{szText(r)}</SzHover>
          : <span className="text-gray-400">{szText(r)}</span>) }),
      C('SZ_FREE_CONT', { align: 'right', value: r => (r.SZ_FREE_CONT == null ? '' : r.SZ_FREE_CONT), sortValue: r => (r.SZ_FREE_CONT == null ? -1 : r.SZ_FREE_CONT),
        render: r => (r.SZ_FREE_CONT == null ? '' : r.SZ_FREE_CONT > 0
          ? <SzHover r={r} className={`cursor-help underline decoration-dotted underline-offset-2 ${contTone(r.SZ_FREE_CONT)}`}>{pctText(r.SZ_FREE_CONT)}</SzHover>
          : <span className="text-gray-400">{pctText(0)}</span>) }),
      // the planned CONT % of the sizes with no free stock (plan − free) — hover only when above 0
      C('SZ_MISS_CONT', { align: 'right', value: r => (r.SZ_MISS_CONT == null ? '' : r.SZ_MISS_CONT), sortValue: r => (r.SZ_MISS_CONT == null ? -1 : r.SZ_MISS_CONT),
        render: r => (r.SZ_MISS_CONT == null ? '' : r.SZ_MISS_CONT > 0
          ? <SzHover r={r} className="cursor-help underline decoration-dotted underline-offset-2 text-rose-700">{pctText(r.SZ_MISS_CONT)}</SzHover>
          : <span className="text-gray-400">{pctText(0)}</span>) }),
      C('SZ_MISSING'), C('SZ_OFF_PLAN'),
      C('STK', { align: 'right', render: r => <ByRdc total={r.STK} by={r.STK_BY} rdcs={rdcs} /> }),
      C('PEND', { align: 'right' }), C('PEND_NO_STK', { align: 'right', render: r => dim(r.PEND_NO_STK) }), C('HOLD', { align: 'right' }),
      C('FREE', { align: 'right', ...(isLive ? { label: 'FREE (NOW)' } : {}),
        render: r => <span className={r.FREE > 0 ? '' : 'text-gray-400'}><ByRdc total={r.FREE} by={r.FREE_BY} rdcs={rdcs} bold /></span> }),
      // ALC_Q: what the run allocated out of this stock (hover: the split, as a table; click: the stores)
      D('ALC_Q', { render: r => (r.ALC_Q ? (
        <Hover width={270} card={<HoverTable title="Allocated in the run (ALLOC_QTY)" align={['left', 'right']} rows={[
          ['To listed stores', fmt(r.SHIP)], ['To no-display stores', fmt(r.NO_DISP_SHIP)],
          ['Held for stores (not in ALC_Q)', fmt(r.HOLD_RUN)], ['Listed stores sent', fmt(r.SENT_STORES)]]}
          foot={['ALC_Q', fmt(r.ALC_Q)]} note="Click: the stores that got it" />}>
          <Num v={r.ALC_Q} className="font-semibold text-emerald-700" />
        </Hover>) : dim(0)) }),
      // FREE AFTER ALC: free before − what the run allocated − held (user 2026-11-20); the run's own stock only
      ...(isLive ? [] : [C('FREE_AFT', { align: 'right', sortValue: r => r.FREE_AFT ?? -1,
        render: r => (r.FREE_AFT == null ? '' : !(r.FREE > 0) ? dim(r.FREE_AFT) : (
          <Hover width={290} card={<FreeAftCard r={r} />}>
            <span className={`cursor-help underline decoration-dotted underline-offset-2 font-semibold ${r.FREE_AFT > 0 ? 'text-indigo-700' : 'text-rose-600'}`}><Num v={r.FREE_AFT} /></span>
          </Hover>)) })]),
      D('RUN_STORES'),
      D('NO_DISP_STORES', { render: r => <span className={r.NO_DISP_STORES ? 'text-orange-700' : 'text-gray-300'}><Fig v={r.NO_DISP_STORES} /></span> }),
      D('NO_DISP_STK_STORES', { render: r => dim(r.NO_DISP_STK_STORES) }),
      D('NO_DISP_STK', { render: r => <span className={r.NO_DISP_STK ? 'font-semibold text-orange-700' : 'text-gray-300'}><Num v={r.NO_DISP_STK} /></span> }),
      D('NO_DISP_SENT', { render: r => <span className={r.NO_DISP_SENT ? 'font-semibold text-rose-700' : 'text-gray-300'}><Num v={r.NO_DISP_SENT} /></span> }),
      D('STORES', { render: r => <span className="font-semibold"><Fig v={r.STORES} /></span> }),
      D('REQ_STORES'), D('NO_REQ_STORES'), D('SENT_STORES'),
      D('LEFT_STORES'), D('NONE_STORES'), D('IN_ALLOC'),
      D('ST_STK_STORES'), D('ST_STK', { render: r => <Num v={r.ST_STK} /> }),
      C('MSA_RUN', { align: 'right' }), D('REQ', { render: r => <Num v={r.REQ} /> }),
      D('SENT', { render: r => green(r.SENT) }),
      D('REQ_LEFT', { render: r => red(r.REQ_LEFT) }),
      C('MSA_LEFT', { align: 'right' }),
      C('VAR_RUN', { value: r => (r.VAR_RUN == null ? '' : `${r.VAR_FNL_RUN ?? 0} / ${r.VAR_RUN}`), sortValue: r => r.VAR_FNL_RUN }),
      ...OS_KEYS.map(k => D(`OS_${k}`, { band: 'OS', render: r => dim(r[`OS_${k}`]) })),
      D('OS_TOTAL', { band: 'OS', render: r => <span className="font-semibold"><Fig v={r.OS_TOTAL} /></span> }),
      ...OT_KEYS.map(k => D(`OT_${k}`, { band: 'OT', render: r => dim(r[`OT_${k}`]) })),
      D('OT_TOTAL', { band: 'OT', render: r => <span className="font-semibold"><Fig v={r.OT_TOTAL} /></span> }),
      // listed stores by the store's own status at the run — click a figure for those stores
      ...[...ST_KEYS, 'OTHER'].map(k => D(`SS_${k}`, { band: 'SS', render: r => dim(r[`SS_${k}`]) })),
      D('SS_TOTAL', { band: 'SS', render: r => <span className="font-semibold"><Fig v={r.SS_TOTAL} /></span> }),
      C('MRP', { align: 'right', render: r => r.MRP ?? '' }), C('RNG_SEG'), C('FAB'), C('VENDOR', { w: 160 }), C('SSN'),
      C('SEG'), C('DIV'), C('SUB_DIV'),
    ]
  }, [rdcs, sources, setQ, isLive])

  // filters: rows box · OPT_STATUS · reason · MAJ_CAT → base (the Options table filters its own
  // columns); + the Options table's column filters and search → pre (tiles, other tabs);
  // then the dispatch and size-set tiles.
  // CASCADING (Table Standard 5.7, every ARS report): a filter's choices — its tile / chip
  // counts, the Rows box, the By MAJ_CAT and Why not sent tables (pickers for MAJ_CAT and
  // reason), a column filter's value list — come from the rows EVERY OTHER filter leaves,
  // never its own; so each count says what picking it would show.
  const keepPage = useCallback((skip) => (r) =>
    (skip === 'rows' || ((!freeOnly || r.FREE > 0) && (!rowsK.test || rowsK.test(r))))
    && (skip === 'os' || !os || r[`OS_${os}`] > 0)
    && (skip === 'why' || !whyQ || (r.REASONS || []).some(x => x.CODE === whyQ))
    && (skip === 'mc' || !mc || r.MAJ_CAT === mc), [freeOnly, rowsK, os, whyQ, mc])
  const keepCols = useMemo(() => {     // the Options table's column filters (only those set) and search
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    const on = cols.filter(c => filterActive(colFilters[c.key]))
    const q = search.trim()
    return (r) => on.every(c => passColumn(colFilters[c.key], val(c, r))) && (!q || matchGlobal(q, cols.map(c => val(c, r))))
  }, [cols, colFilters, search])
  const keepTiles = useCallback((r) => (!st || r.STATUS === st) && (!sz || r.SIZE_SET === sz), [st, sz])
  const base = useMemo(() => all.filter(keepPage(null)), [all, keepPage])
  const pre = useMemo(() => base.filter(keepCols), [base, keepCols])
  const bySize = useMemo(() => (sz ? pre.filter(r => r.SIZE_SET === sz) : pre), [pre, sz])        // the dispatch tiles' choices
  const byStatus = useMemo(() => (st ? pre.filter(r => r.STATUS === st) : pre), [pre, st])        // the size-set tiles' choices
  const rows = useMemo(() => (st ? bySize.filter(r => r.STATUS === st) : bySize), [bySize, st])
  const optRows = useMemo(() => base.filter(keepTiles), [base, keepTiles])
  // the rows every filter but one leaves → that filter's choices
  const without = useCallback((skip) => all.filter(r => keepPage(skip)(r) && keepTiles(r) && keepCols(r)), [all, keepPage, keepTiles, keepCols])
  const rowsNoOs = useMemo(() => (os ? without('os') : rows), [os, rows, without])         // OPT_STATUS chips
  const rowsNoMc = useMemo(() => (mc ? without('mc') : rows), [mc, rows, without])         // By MAJ_CAT
  const rowsNoWhy = useMemo(() => (whyQ ? without('why') : rows), [whyQ, rows, without])   // Why not sent
  const rowsNoRows = useMemo(() => without('rows'), [without])                              // Rows box, Only free stock
  const rowsCount = (b) => (b.test ? rowsNoRows.filter(b.test).length : freeOnly ? rowsNoRows.filter(r => r.FREE > 0).length : rowsNoRows.length)
  const count = (list, k, v) => list.reduce((a, r) => a + (r[k] === v ? 1 : 0), 0)
  const k = useMemo(() => ({
    opts: rows.length, stk: sum(rows, 'STK'), free: sum(rows, 'FREE'), freeAft: sum(rows, 'FREE_AFT'), pend: sum(rows, 'PEND'), pendNo: sum(rows, 'PEND_NO_STK'),
    runSt: sum(rows, 'RUN_STORES'), stores: sum(rows, 'STORES'), noDisp: sum(rows, 'NO_DISP_STORES'), noDispStk: sum(rows, 'NO_DISP_STK'),
    reqSt: sum(rows, 'REQ_STORES'), req: sum(rows, 'REQ'), sent: sum(rows, 'SENT'),
    sentSt: sum(rows, 'SENT_STORES'), left: sum(rows, 'REQ_LEFT'), leftSt: sum(rows, 'LEFT_STORES'),
    // chips: over the rows without the chip filter (cascading); shown: over the rows shown
    os: Object.fromEntries(OS_KEYS.map(x => [x, { st: sum(rowsNoOs, `OS_${x}`), opts: rowsNoOs.filter(r => r[`OS_${x}`] > 0).length }])),
    osShown: OS_KEYS.reduce((a, x) => a + sum(rows, `OS_${x}`), 0),
  }), [rows, rowsNoOs])
  // the option window: the row of the statuses picked (then only those stores), else the every-store row
  const openSel = useMemo(() => (oQ ? all.find(r => okey(r) === oQ) : null), [all, oQ])
  const open = useMemo(() => openSel || (oQ ? raw.find(r => okey(r) === oQ) : null), [openSel, raw, oQ])
  // Store status picker counts (cascading, 5.7): listed store × options of each status in the options the
  // other filters leave, judged on every store's row
  const ssPick = useMemo(() => {
    const c = Object.fromEntries(SS_BUCKETS.map(b => [b, { st: 0, opts: 0 }]))
    let total = 0
    raw.forEach(r => {
      if (!(keepPage(null)(r) && keepTiles(r) && keepCols(r))) return
      total += r.STORES || 0
      SS_BUCKETS.forEach(b => { const n = r[`SS_${b}`] || 0; if (n) { c[b].st += n; c[b].opts += 1 } })
    })
    return { ...c, total }
  }, [raw, keepPage, keepTiles, keepCols])
  const ssText = SS_BUCKETS.filter(b => ssSel.has(b)).map(b => SS_LABEL[b]).join(' + ')
  const toggleSs = (b) => {
    const n = new Set(ssSel)
    if (n.has(b)) n.delete(b)
    else n.add(b)
    setQ({ ss: n.size === SS_BUCKETS.length ? '' : SS_BUCKETS.filter(x => n.has(x)).join(',') })
  }

  // By MAJ_CAT: the options of every other filter, added up (the MAJ_CAT picked stays one row of many)
  const MC_SUM = ['STK', 'FREE', 'ALC_Q', 'FREE_AFT', 'PEND', 'PEND_NO_STK', 'MSA_RUN', 'RUN_STORES', 'NO_DISP_STORES', 'NO_DISP_STK', 'STORES', 'REQ_STORES', 'REQ', 'SENT',
    'SENT_STORES', 'REQ_LEFT', 'LEFT_STORES', ...OS_KEYS.map(s => `OS_${s}`), 'OS_TOTAL']
  const mcRows = useMemo(() => {
    const m = {}
    rowsNoMc.forEach(r => {
      const x = m[r.MAJ_CAT] || (m[r.MAJ_CAT] = { MAJ_CAT: r.MAJ_CAT, SEG: r.SEG, DIV: r.DIV, SUB_DIV: r.SUB_DIV, OPTIONS: 0,
        ...Object.fromEntries([...STATUS_KEYS, ...SIZE_KEYS].map(s => [s, 0])), ...Object.fromEntries(MC_SUM.map(f => [f, 0])), why: {} })
      x.OPTIONS += 1
      x[r.STATUS] += 1
      x[r.SIZE_SET] += 1
      MC_SUM.forEach(f => { x[f] += r[f] || 0 })
      ;(r.REASONS || []).forEach(w => {
        const y = x.why[w.CODE] || (x.why[w.CODE] = { CODE: w.CODE, STAGE: w.STAGE, STORES: 0, QTY: 0 }); y.STORES += w.STORES; y.QTY += w.QTY
      })
    })
    return Object.values(m).map(x => {
      const why = Object.values(x.why).sort((a, b) => b.QTY - a.QTY)
      return { ...x, REASONS: why, WHY: why[0]?.CODE || null, WHY_STAGE: why[0]?.STAGE }
    })
  }, [rowsNoMc])   // eslint-disable-line react-hooks/exhaustive-deps
  const mcCols = useMemo(() => {
    const T = (key, label, extra = {}) => {
      const h = OPTIONS_HELP[key]
      return { key, label, align: 'right', tip: h ? `Σ over the MAJ_CAT’s options of: ${tipOf(h, sources)}` : undefined, ...extra }
    }
    return [
      { key: 'MAJ_CAT', label: 'MAJ_CAT', tip: tipOf(MAJCAT_HELP.MAJ_CAT, sources), render: r => <span className="font-semibold text-gray-800">{r.MAJ_CAT}</span> },
      { key: 'OPTIONS', label: 'OPTIONS', align: 'right', tip: tipOf(MAJCAT_HELP.OPTIONS, sources) },
      ...STATUS_KEYS.map(s => ({ key: s, label: STATUS[s].label.toUpperCase(), align: 'right', band: 'RESULT', tip: `Options: ${STATUS[s].tip}`,
        render: r => <span className={r[s] ? STATUS[s].tone : 'text-gray-300'}><Fig v={r[s]} /></span> })),
      ...SIZE_KEYS.map(s => ({ key: s, label: `${SIZE_SET[s].short.toUpperCase()} SIZES`, align: 'right', band: 'STOCK', tip: `Options: ${SIZE_SET[s].tip}`,
        render: r => <span className={r[s] ? SIZE_SET[s].tone : 'text-gray-300'}><Fig v={r[s]} /></span> })),
      T('STK', 'RDC STOCK', { band: 'STOCK' }), T('FREE', isLive ? 'FREE (NOW)' : 'FREE BEFORE ALC', { band: 'STOCK' }),
      T('ALC_Q', 'ALC_Q', { band: 'STOCK' }), ...(isLive ? [] : [T('FREE_AFT', 'FREE AFTER ALC', { band: 'STOCK' })]),
      T('PEND', 'PENDING', { band: 'STOCK' }),
      T('PEND_NO_STK', 'PENDING, NO STOCK', { band: 'STOCK', render: r => dim(r.PEND_NO_STK) }),
      T('RUN_STORES', 'STORE × OPTIONS IN RUN', { band: 'STORES' }),
      T('NO_DISP_STORES', 'NO DISPLAY (NOT LISTED)', { band: 'STORES', render: r => <span className={r.NO_DISP_STORES ? 'text-orange-700' : 'text-gray-300'}><Fig v={r.NO_DISP_STORES} /></span> }),
      T('NO_DISP_STK', 'STOCK AT NO-DISPLAY STORES', { band: 'STORES', render: r => <span className={r.NO_DISP_STK ? 'text-orange-700' : 'text-gray-300'}><Num v={r.NO_DISP_STK} /></span> }),
      T('STORES', 'LISTED STORE × OPTIONS', { band: 'STORES' }), T('REQ_STORES', 'WITH NEED', { band: 'STORES' }),
      T('LEFT_STORES', 'STILL SHORT', { band: 'STORES' }),
      T('MSA_RUN', 'RDC AT RUN (LISTING)', { band: 'QTY' }), T('REQ', 'REQUIREMENT', { band: 'QTY' }),
      T('SENT', 'SENT', { band: 'QTY', render: r => green(r.SENT) }), T('REQ_LEFT', 'REQ LEFT', { band: 'QTY', render: r => red(r.REQ_LEFT) }),
      { key: 'WHY', label: 'MAIN REASON NOT SENT', w: 240, band: 'RESULT', tip: tipOf(MAJCAT_HELP.WHY, sources), value: r => (r.WHY ? optWhy(r.WHY).label : ''),
        render: r => <WhyText code={r.WHY} stage={r.WHY_STAGE} extra={r.REASONS?.length ? <ReasonRows rows={r.REASONS} unit="st × opt" /> : null} hint="Click the row: its options" /> },
      ...OS_KEYS.map(s => T(`OS_${s}`, s, { band: 'OS' })), T('OS_TOTAL', 'TOTAL', { band: 'OS' }),
      { key: 'SEG', label: 'SEG', band: 'ATTR' }, { key: 'DIV', label: 'DIV', band: 'ATTR' }, { key: 'SUB_DIV', label: 'SUB_DIV', band: 'ATTR' },
    ]
  }, [sources, isLive])

  // Why not sent: reasons over the options of every other filter (the reason picked stays one row of many)
  const whyRows = useMemo(() => {
    const m = {}
    rowsNoWhy.forEach(r => (r.REASONS || []).forEach(w => {
      const x = m[w.CODE] || (m[w.CODE] = { CODE: w.CODE, STAGE: w.STAGE, OPTIONS: 0, MAIN: 0, STORES: 0, QTY: 0, MAJ_CATS: new Set() })
      x.OPTIONS += 1; x.STORES += w.STORES; x.QTY += w.QTY; x.MAJ_CATS.add(r.MAJ_CAT)
      if (r.WHY === w.CODE) x.MAIN += 1
    }))
    const total = Object.values(m).reduce((a, x) => a + x.QTY, 0)
    return Object.values(m).map(x => {
      const a = areaOfWhy(x.CODE)
      return { ...x, MAJ_CATS: x.MAJ_CATS.size, AREA: a.l, GRID: a.grid, SHARE: total ? x.QTY / total : 0, LABEL: optWhy(x.CODE).label }
    }).sort((a, b) => b.QTY - a.QTY)
  }, [rowsNoWhy])
  const whyCols = useMemo(() => {
    const R = (key, extra) => helpCol(REASON_HELP, sources, key, extra)
    return [
      R('LABEL', { w: 280, render: r => <WhyText code={r.CODE} stage={r.STAGE} hint="Click the row: its options" /> }),
      R('AREA', { render: r => <span className="whitespace-nowrap"><span className="inline-block w-2 h-2 rounded-full mr-1 align-middle" style={{ background: areaOfWhy(r.CODE).c }} />{r.AREA}</span> }),
      R('GRID'), R('STAGE', { value: r => WHY_STAGE[r.STAGE] || r.STAGE }),
      R('QTY', { align: 'right', render: r => <span className="font-semibold text-rose-700"><Num v={r.QTY} /></span> }),
      R('SHARE', { align: 'right', value: r => Math.round(r.SHARE * 1000) / 10, render: r => `${Math.round(r.SHARE * 1000) / 10}%` }),
      R('STORES', { align: 'right' }), R('OPTIONS', { align: 'right' }), R('MAIN', { align: 'right' }), R('MAJ_CATS', { align: 'right' }),
      R('CODE', { render: r => <span className="font-mono text-[10px] text-gray-500">{r.CODE}</span> }),
    ]
  }, [sources])

  const anyFilter = !!(st || sz || os || whyQ || mc || rowsK.k || ssSel.size || Object.keys(colFilters).length || search.trim())
  const clearAll = () => { setColFilters({}); setSearch(''); setQ({ st: '', sz: '', os: '', why: '', mc: '', rows: '', ss: '' }) }
  const runLabel = (r) => `${r.SESSION_ID} · ${String(r.STARTED_AT || '').slice(0, 16)} · ${r.RDC_MODE === 'all' ? 'All RDCs' : r.RDC_MODE || '?'} · sent ${fk(r.SHIP_QTY)}`
  const TABS = [
    { k: 'options', label: 'Options', icon: Table2, n: rows.length },
    { k: 'majcat', label: 'By MAJ_CAT', icon: Layers, n: mcRows.length },
    { k: 'reasons', label: 'Why not sent', icon: ListTree, n: whyRows.length },
  ]
  const osTotal = k.osShown

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          {backTo && (
            <button onClick={() => navigate(backTo)} title="Back to Reports › MSA vs Alloc Review, where you came from"
                    className="inline-flex items-center gap-1 px-2 py-1 text-xs rounded-md border border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100">
              <ArrowLeft size={14} /> Back to MSA vs Alloc Review
            </button>
          )}
          <PackageCheck size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">MSA Option Status <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">
              Every option with RDC stock, company level — its stock and sizes, and what the allocation run did with it in the listed stores: status after allocation, requirement, sent, still required and why.
            </p>
          </div>
        </div>
        <div className="flex-1" />
        <label className="flex items-center gap-1 text-xs text-gray-600" title="The Listing & Alloc run the report shows (the last 5 successful runs)">
          Run
          <select value={runQ || run?.SESSION_ID || ''} onChange={e => setQ({ run: e.target.value === data?.runs?.[0]?.SESSION_ID ? '' : e.target.value, o: '' })}
            className="border border-gray-300 rounded px-1.5 py-1 text-xs max-w-[360px]">
            {(data?.runs || (runQ ? [{ SESSION_ID: runQ }] : [])).map((r, i) => (
              <option key={r.SESSION_ID} value={r.SESSION_ID}>{i === 0 ? 'Latest · ' : ''}{r.STARTED_AT ? runLabel(r) : r.SESSION_ID}</option>
            ))}
          </select>
        </label>
        <label className={`flex items-center gap-1 text-xs px-2 py-1 rounded border ${live ? 'border-amber-400 bg-amber-50 text-amber-800' : 'border-gray-300 text-gray-600'}`}
          title="Off (default): RDC stock, pending, free and sizes are the run’s own MSA snapshot — what the run read. On: the latest MSA (live) for those columns; the run’s columns stay the run’s.">
          <input type="checkbox" checked={live} onChange={e => setQ({ live: e.target.checked ? '1' : '', rows: '' })} />
          Live stock
        </label>
        <label className={`flex items-center gap-1 text-xs px-2 py-1 rounded border ${freeOnly ? 'border-indigo-300 bg-indigo-50 text-indigo-800' : 'border-gray-300 text-gray-600'}`}
          title={`On (default): only options with free stock (FREE = Σ FNL_Q > 0) — every tile, total and tab counts these. Off: every option with RDC stock (and the Rows box choices).${data ? `\nWith the other filters: on ${fmt(rowsNoRows.filter(r => r.FREE > 0).length)} options · off ${fmt(rowsNoRows.length)}` : ''}`}>
          <input type="checkbox" checked={freeOnly} onChange={e => setQ({ free: e.target.checked ? '' : '0', rows: '' })} />
          Only free stock
        </label>
        <label className="flex items-center gap-1 text-xs text-gray-600" title={`${ROWS.filter(b => !b.live || live).map(b => `${b.label}: ${b.tip}`).join('\n')}\n(n) = options it shows with the other filters`}>
          Rows
          <select value={rowsK.k} onChange={e => setQ({ rows: e.target.value, ...(e.target.value ? { free: '0' } : {}) })} className="border border-gray-300 rounded px-1.5 py-1 text-xs">
            {data && ROWS.filter(b => !b.live || live).map(b => <option key={b.k} value={b.k}>{b.label} ({fmt(rowsCount(b))})</option>)}
            {!data && ROWS.filter(b => !b.live || live).map(b => <option key={b.k} value={b.k}>{b.label}</option>)}
          </select>
        </label>
        <button onClick={() => setHelp(true)} title="Every column: what it is, how it is worked out and its source table"
          className="flex items-center gap-1 px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">
          <HelpCircle size={13} /> Help
        </button>
        <button onClick={() => load(true)} disabled={loading} title="Read the run and the stock again now (otherwise kept 30 minutes, then refreshed in the background)"
          className="flex items-center gap-1 px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Re-read
        </button>
      </div>

      {!data && loading && <Loading text="Reading the run and its stock — the first read takes about half a minute (an older run from history about a minute)…" />}
      {data && !run && <div className="text-sm text-gray-500">No successful Listing & Alloc run yet — stock only.</div>}
      {data && loading && <div className="flex items-center gap-1.5 text-[11px] text-gray-500"><Loader2 size={12} className="animate-spin" /> Reading {live ? 'the live stock' : 'the run’s stock'}…</div>}

      {data && (
        <>
          <div className="text-[11px] text-gray-500">
            {run && <>Run <span className="font-semibold text-gray-700">{run.SESSION_ID}</span> ({run.RDC_MODE === 'all' ? 'All RDCs, pooled' : run.RDC_MODE}) started {run.STARTED_AT}
              {' '}· rows from {run.SOURCE === 'WORKING' ? 'the working tables' : run.SOURCE?.toLowerCase()} · </>}
            Stock: <span className={`font-semibold ${stock?.BASIS === 'LIVE' ? 'text-amber-700' : 'text-gray-700'}`}>{sw.line}</span>
            {' '}· read {data.computed_at}{data.took ? ` in ${data.took} s` : ''}{data.stale ? ' · being read again in the background' : ''}
            {canExport ? '' : ' · export not allowed for your role'}
          </div>
          {stock?.NOTE && <div className="text-[11px] text-amber-700">{stock.NOTE}</div>}
          {run && (
            // Store status: All, or one or more statuses — every store figure then counts only those stores
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="font-semibold text-gray-600">Store status:</span>
              <button onClick={() => setQ({ ss: '' })}
                className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${!ssSel.size ? 'border-indigo-500 bg-indigo-50 text-indigo-700 ring-2 ring-indigo-200' : 'border-gray-300 bg-white text-gray-600 hover:bg-gray-50'}`}>
                All stores {fk(ssPick.total)}
              </button>
              {SS_BUCKETS.filter(b => ssPick[b].st > 0 || ssSel.has(b)).map(b => {
                const on = ssSel.has(b)
                const chip = (
                  <button key={b} onClick={() => toggleSs(b)}
                    className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${ST_TONE[b] || 'bg-gray-50 text-gray-600 border-gray-200'} ${on ? 'ring-2 ring-indigo-400' : 'opacity-90 hover:opacity-100'}`}>
                    {on ? '✓ ' : ''}{SS_LABEL[b]} {fk(ssPick[b].st)} <span className="font-normal opacity-70">· {fmt(ssPick[b].opts)} opt</span>
                  </button>
                )
                // a 0 chip has no hover (user rule 2026-11-10); every hover card is a table (7.3)
                return ssPick[b].st > 0 ? (
                  <Hover key={b} width={330} card={<HoverTable title={`Store status ${SS_LABEL[b]}`} rows={[
                    ['Means', OPTIONS_HELP[`SS_${b}`]?.what || b],
                    ['Listed store × options', fmt(ssPick[b].st)], ['Options', fmt(ssPick[b].opts)],
                    ['Click', on ? 'take these stores out again' : ssSel.size ? 'add these stores to the pick' : 'count only these stores']]} />}>{chip}</Hover>
                ) : chip
              })}
              {ssSel.size > 0 ? (
                <span className="text-[11px] px-2 py-0.5 rounded border border-violet-200 bg-violet-50 text-violet-800">
                  Every store figure counts only <span className="font-semibold">{ssText}</span> stores — tiles, store × options, requirement, sent, still required, status, reasons, every tab.
                  {' '}Stock, sizes and the run’s pool stay the option’s.{raw.length > all.length ? ` ${fmt(raw.length - all.length)} options with no such store in the run are left out.` : ''}
                </span>
              ) : (
                <span className="text-[11px] text-gray-400">Pick one or more to count only those stores (listed store × options shown; counts follow the other filters)</span>
              )}
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            <Tile label="Options" value={fmt(k.opts)} sub={`${fmt(new Set(rows.map(r => r.MAJ_CAT)).size)} MAJ_CAT`} on={!st && !sz} onClick={() => setQ({ st: '', sz: '' })}
              tip={`${OPTION}, with RDC stock or free stock at the run, after the filters`} />
            <Tile label={sw.short} value={fk(k.stk)} sub={isLive ? `free ${fk(k.free)} · pending ${fk(k.pend)}` : `free ${fk(k.free)} → after alloc ${fk(k.freeAft)} · pending ${fk(k.pend)}`} tone="text-indigo-700"
              tip={`STK_QTY over every RDC; free = FNL_Q${isLive ? '' : ` before the run allocated; after alloc = free − ALC_Q − held for stores (${fmt(k.freeAft)})`}; pending = PEND_QTY on the sizes × RDCs with stock (${fmt(k.pend)})${k.pendNo ? ` — another ${fmt(k.pendNo)} pending sits on sizes × RDCs with no stock and takes nothing off stock` : ''} — ${sw.line}`} />
            <div className="w-px bg-gray-200 mx-1" />
            {SIZE_KEYS.map(s => {
              const n = count(byStatus, 'SIZE_SET', s)
              return <Tile key={s} label={SIZE_SET[s].label} value={fmt(n)} sub={`${pct(n, byStatus.length)} of options · ${fk(byStatus.filter(r => r.SIZE_SET === s).reduce((a, r) => a + r.FREE, 0))} free`}
                tone={SIZE_SET[s].tone} tip={SIZE_SET[s].tip} on={sz === s} onClick={() => setQ({ sz: sz === s ? '' : s })} />
            })}
          </div>
          {run && (
            <div className="flex flex-wrap gap-2">
              <Tile label="Listed store × options" value={fk(k.stores)} sub={`${fk(k.reqSt)} with need · ${fk(k.noDisp)} no display`}
                tip={`Listed = display planned for the MAJ_CAT. Of ${fmt(k.runSt)} store × options in the run, ${fmt(k.noDisp)} have no display (not listed; ${fmt(k.noDispStk)} pcs of these options in those stores)`} />
              <Tile label="Requirement" value={fk(k.req)} sub="listed stores" tip={OPTIONS_HELP.REQ.algo} />
              <Tile label="Sent" value={fk(k.sent)} sub={`${fk(k.sentSt)} store × options · ${pct(k.sent, k.req)}`} tone="text-emerald-700" tip="Shipped + held in the run" />
              <Tile label="Still required, not sent" value={fk(k.left)} sub={`${fk(k.leftSt)} store × options short`} tone="text-rose-700"
                tip="Σ MAX(requirement − sent, 0) over listed stores — see Why not sent" onClick={() => setQ({ tab: 'reasons' })} />
              <div className="w-px bg-gray-200 mx-1" />
              {STATUS_KEYS.map(s => {
                const n = count(bySize, 'STATUS', s)
                if (s === 'NO_DISPLAY' && !n) return null
                return <Tile key={s} label={STATUS[s].label} value={fmt(n)} sub={`options · ${fk(bySize.filter(r => r.STATUS === s).reduce((a, r) => a + r.REQ_LEFT, 0))} left`}
                  tone={STATUS[s].tone} tip={STATUS[s].tip} on={st === s} onClick={() => setQ({ st: st === s ? '' : s })} />
              })}
            </div>
          )}
          {run && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              <span className="text-gray-500" title="OPT_STATUS of each listed store × option after allocation (listing Part 8.5). Click: options with at least one store in it">Listed stores by status after allocation:</span>
              {OS_KEYS.map(s => {
                const chip = (
                  <button key={s} onClick={() => setQ({ os: os === s ? '' : s })}
                    className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${OPT_STATUS[s].cls} ${os === s ? 'ring-2 ring-indigo-300' : ''}`}>
                    {OPT_STATUS[s].label} {fk(k.os[s].st)} <span className="font-normal opacity-70">· {fmt(k.os[s].opts)} opt</span>
                  </button>
                )
                // a 0 chip has no hover (user rule 2026-11-10)
                return k.os[s].st > 0 ? (
                  <Hover key={s} width={300} card={<HoverTable title={OPT_STATUS[s].label} rows={[['Means', OPT_STATUS[s].tip],
                    ['Store × options', fmt(k.os[s].st)], ['Options', fmt(k.os[s].opts)], ['Click', 'those options']]} />}>{chip}</Hover>
                ) : chip
              })}
              <span className="px-2 py-0.5 rounded border border-gray-300 bg-white text-[11px] font-semibold text-gray-700" title="Every listed store × option of the options shown">
                Total {fk(osTotal)}
              </span>
              <OsRuleNote rule={data?.os_rule} />
            </div>
          )}

          <div className="flex gap-1 border-b border-gray-200 items-center flex-wrap">
            {TABS.map(t => {
              const Icon = t.icon
              return (
                <button key={t.k} onClick={() => setQ({ tab: t.k === 'options' ? '' : t.k })}
                  className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${tab === t.k ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                  <Icon size={13} /> {t.label} · {fmt(t.n)}
                </button>
              )
            })}
            <div className="flex-1" />
            {[[st, STATUS[st]?.label, { st: '' }], [sz, SIZE_SET[sz]?.label, { sz: '' }], [os, os && `Status ${os}`, { os: '' }],
              [whyQ, whyQ && `Why: ${optWhy(whyQ).label}`, { why: '' }], [mc, mc && `MAJ_CAT ${mc}`, { mc: '' }], [rowsK.k, `Rows: ${rowsK.label}`, { rows: '' }],
              [ssSel.size, `Store status ${ssText}`, { ss: '' }]]
              .filter(([v]) => v).map(([v, l, patch]) => (
                <span key={l} className="text-xs px-2 py-0.5 rounded bg-indigo-50 border border-indigo-200 text-indigo-700">
                  {l} <button onClick={() => setQ(patch)} className="align-middle ml-1" aria-label={`Remove ${l}`}><X size={11} /></button>
                </span>
              ))}
            {anyFilter && <button onClick={clearAll} className="text-xs text-indigo-600 hover:underline px-1">Clear all</button>}
          </div>
          {anyFilter && tab !== 'options' && (
            <div className="text-[11px] text-gray-500 -mt-1">
              Filters apply on every tab (incl. the Options table’s column filters and search): {fmt(rows.length)} options.
              {(mc && tab === 'majcat') || (whyQ && tab === 'reasons') ? ` This tab leaves out its own pick (${tab === 'majcat' ? `MAJ_CAT ${mc}` : optWhy(whyQ).label}, highlighted) so you can switch.` : ''}
            </div>
          )}

          {tab === 'options' && (
            <GhTable id="options" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={optRows} columns={cols} bands={bands.filter(b => cols.some(c => c.band === b.key))}
              filters={colFilters} onFilters={setColFilters} search={search} onSearch={setSearch}
              rowKey={okey} stickyFirst maxHeight="60vh" csvName={`msa_option_status_${live ? 'live' : 'run'}`}
              rowClass={r => (okey(r) === oQ ? 'bg-indigo-50' : '')}
              totals={shown => Object.fromEntries(['STK', 'PEND', 'PEND_NO_STK', 'HOLD', 'FREE', 'ALC_Q', ...(isLive ? [] : ['FREE_AFT']), 'MSA_RUN', 'MSA_LEFT', 'RUN_STORES', 'NO_DISP_STORES', 'NO_DISP_STK_STORES',
                'NO_DISP_STK', 'NO_DISP_SENT', 'STORES', 'REQ_STORES', 'NO_REQ_STORES', 'REQ', 'SENT_STORES', 'SENT', 'LEFT_STORES', 'NONE_STORES', 'REQ_LEFT',
                'IN_ALLOC', 'ST_STK_STORES', 'ST_STK', ...OS_KEYS.map(s => `OS_${s}`), 'OS_TOTAL', ...OT_KEYS.map(s => `OT_${s}`), 'OT_TOTAL',
                ...[...ST_KEYS, 'OTHER', 'TOTAL'].map(s => `SS_${s}`)]
                .map(f => [f, <Num key={f} v={sum(shown, f)} />]).concat([['SZ_FREE_CONT', contAvg(shown)], ['SZ_MISS_CONT', contAvg(shown, 'SZ_MISS_CONT')]]))}
              emptyText="No options match." />
          )}
          {tab === 'majcat' && (
            <GhTable id="majcat" prefsPrefix={PREFS} displayFrom="options" exportPage={PAGE} wrapHeader compact rows={mcRows} columns={mcCols} bands={bands.filter(b => mcCols.some(c => c.band === b.key))}
              rowKey={r => r.MAJ_CAT} stickyFirst maxHeight="60vh" csvName={`msa_option_status_majcat_${live ? 'live' : 'run'}`}
              defaultSort={{ key: 'REQ_LEFT', dir: 'desc' }} scrollToKey={mc || undefined}
              rowClass={r => (r.MAJ_CAT === mc ? 'bg-indigo-50 outline outline-1 outline-indigo-300' : '')}
              onRowClick={r => setQ({ mc: r.MAJ_CAT, tab: '' })}
              totals={shown => Object.fromEntries(['OPTIONS', ...STATUS_KEYS, ...SIZE_KEYS, ...MC_SUM].map(f => [f, <Num key={f} v={sum(shown, f)} />]))}
              emptyText="No MAJ_CATs." />
          )}
          {tab === 'reasons' && (
            <>
              <div className="flex h-3 rounded overflow-hidden border border-gray-200" title="Requirement not sent, by area">
                {Object.values(whyRows.reduce((m, r) => {
                  const a = areaOfWhy(r.CODE)
                  const x = m[a.l] || (m[a.l] = { l: a.l, c: a.c, q: 0 }); x.q += r.QTY; return m
                }, {})).sort((a, b) => b.q - a.q).map(a => {
                  const t = whyRows.reduce((s, r) => s + r.QTY, 0)
                  return <div key={a.l} style={{ width: `${(a.q / (t || 1)) * 100}%`, background: a.c }} title={`${a.l}: ${fmt(a.q)} (${pct(a.q, t)})`} />
                })}
              </div>
              <GhTable id="reasons" prefsPrefix={PREFS} displayFrom="options" exportPage={PAGE} wrapHeader compact rows={whyRows} columns={whyCols}
                rowKey={r => r.CODE} maxHeight="60vh" csvName="msa_option_status_reasons"
                rowClass={r => (r.CODE === whyQ ? 'bg-indigo-50 outline outline-1 outline-indigo-300' : '')}
                onRowClick={r => setQ({ why: r.CODE, tab: '' })}
                totals={shown => ({ QTY: <Num v={sum(shown, 'QTY')} />, STORES: <Num v={sum(shown, 'STORES')} /> })}
                emptyText="Nothing held back in these options." />
              <div className="text-[11px] text-gray-400">{OPTIONS_HELP.WHY.algo}.</div>
            </>
          )}
        </>
      )}
      {open && <OptionModal opt={open} run={run} rdcs={rdcs} live={live} sources={sources} stock={stock} onClose={() => setQ({ o: '', f: '' })}
        focus={fQ} onFocus={k => setQ({ f: k })} ssSel={openSel && ssSel.size ? ssSel : null} ssText={ssText} osRule={data?.os_rule}
        onBack={backTo ? () => navigate(backTo) : null} />}
      {help && <HelpModal data={data} onClose={() => setHelp(false)} />}
    </div>
  )
}
