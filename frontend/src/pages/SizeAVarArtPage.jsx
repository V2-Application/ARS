/**
 * Master › Size A Articles — VAR_ARTs allocation treats as size 'A'.
 *
 * Size 'A' / 'NA' is a single-size option: allocation Stage B gives it CONT 100 %, so it
 * targets the option's whole MBQ (SZ_MBQ = OPT_MBQ). A VAR_ART on this list counts as
 * size 'A' whatever its own size — it joins its option's 'A' rows in that one 100 %
 * (shared by MSA stock when several), in every MAJ_CAT. The option's other sizes keep
 * their plan (Master_CONT_SZ). The list (Master_ALC_INPUT_SZ_A_VAR_ART) is read live
 * by every allocation run; MSA, Grid and Listing keep the article's own size.
 *
 * Period: From date, then a To date, till stock end (the MSA shows no warehouse stock),
 * or no end. An entry that ended at stock end is never reactivated by a restock — the
 * page shows it as Restocked (from the history) and someone reactivates it.
 *
 *   Size A list     one row per listed VAR_ART: status, period, plan CONT %, MSA stock,
 *                   option, what the list does; Add (paste / upload, checked first),
 *                   Set period / reactivate, Remove (PAGE_SZ_A_VAR_ART.*)
 *   Change history  every add / change / reactivate / remove / stock end
 *   Approvals / My requests / Who approves
 *                   every save (add, set period / reactivate, remove; screen or file) is a REQUEST approved
 *                   per Settings › Approvals (module Size A Articles: approval set + engine; each approver
 *                   approves the MAJ_CATs of their data scope; written as soon as nothing more is needed) —
 *                   the shared request screens (components/approvals/ModuleRequests.jsx); an admin's or the
 *                   set's top-level approver's own save is written at once
 */
import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useSearchParams } from 'react-router-dom'
import {
  Maximize2, RefreshCw, Loader2, Download, X, Plus, Trash2, Info, History, Table2, Upload, FileDown, Search, Lock,
  CalendarRange, RotateCcw, AlertTriangle, Inbox, ListChecks, Layers, Clock, Send,
} from 'lucide-react'
import toast from 'react-hot-toast'
import * as XLSX from 'xlsx'
import { szAVarArtAPI, approvalsAPI } from '../services/api'
import { RequestsTab, RequestWindow, RoutePreview } from '@/components/approvals/ModuleRequests'
import WhoApproves from '@/components/approvals/WhoApproves'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, Kpi, fmt, Fig } from '@/components/reports/GhTable'
import DetailHover from '@/components/reports/DetailHover'

const PAGE = 'PAGE_SZ_A_VAR_ART'          // its VIEW code; actions in backend access_pages/master.py
const PREFS = 'sizeAVarArt.table.'        // + table id = where each table's layout is kept
const TABLE = 'Master_ALC_INPUT_SZ_A_VAR_ART'
const MODULE = 'SIZE_A'                   // its key in Settings › Approvals
const TABS = [
  { k: 'list', label: 'Size A list', icon: Table2 },
  { k: 'history', label: 'Change history', icon: History },
  { k: 'approve', label: 'Approvals', icon: Inbox },
  { k: 'mine', label: 'My requests', icon: ListChecks },
  { k: 'levels', label: 'Who approves', icon: Layers },
]
const bell = () => window.dispatchEvent(new Event('ars:bell'))
// the save button: no approval needed → it writes; else it goes for approval
const sendText = (rt, writes) => (rt?.direct ? writes : 'Submit for approval')
const SendIcon = ({ rt, busy, icon }) => (busy ? <Loader2 size={13} className="animate-spin" /> : rt && !rt.direct ? <Send size={13} /> : icon)
// what the list does to the VAR_ART in allocation (backend STATES)
const STATE = {
  BESIDE_SIZES: { label: 'Own 100 %, sizes keep plan', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tone: 'text-emerald-700' },
  WHOLE_OPTION: { label: 'Whole option 100 %', cls: 'bg-indigo-50 text-indigo-700 border-indigo-200', tone: 'text-indigo-700' },
  ALREADY_A: { label: 'Already size A', cls: 'bg-amber-50 text-amber-800 border-amber-300', tone: 'text-amber-700' },
  NO_STOCK: { label: 'No MSA stock', cls: 'bg-gray-50 text-gray-600 border-gray-200', tone: 'text-gray-600' },
  NOT_IN_MASTER: { label: 'Not in master', cls: 'bg-red-50 text-red-700 border-red-200', tone: 'text-red-600' },
}
// where the entry's period stands today (backend STATUSES)
const STATUS = {
  ACTIVE: { label: 'In effect', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tone: 'text-emerald-700' },
  SCHEDULED: { label: 'Scheduled', cls: 'bg-sky-50 text-sky-700 border-sky-200', tone: 'text-sky-700' },
  RESTOCKED: { label: 'Restocked — reactivate?', cls: 'bg-amber-100 text-amber-900 border-amber-400', tone: 'text-amber-700' },
  STOCK_ENDED: { label: 'Ended — stock out', cls: 'bg-gray-100 text-gray-600 border-gray-300', tone: 'text-gray-600' },
  EXPIRED: { label: 'Ended — To date', cls: 'bg-gray-100 text-gray-600 border-gray-300', tone: 'text-gray-600' },
}
const ENDED = new Set(['RESTOCKED', 'STOCK_ENDED'])
const WHAT = { ADD: 'Added', CHANGE: 'Period changed', REACTIVATE: 'Reactivated', REMOVE: 'Removed', END: 'Ended at stock end' }
const HOW = { PAGE: 'Page', UPLOAD: 'Upload', MSA: 'MSA run', ALLOC: 'Allocation run' }
const DETAIL_TABLE = { exportPage: PAGE, prefsPrefix: PREFS, stickyFirst: true }

const saveBlob = (res, fallback) => {
  const cd = res.headers?.['content-disposition'] || ''
  const m = /filename=([^;]+)/.exec(cd)
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url; a.download = m ? m[1].replace(/"/g, '') : fallback; a.click()
  URL.revokeObjectURL(url)
}
// '1135100701001', 1135100701001, '000001135100701001' (SAP MATNR), '1.135100701001E+12' → '1135100701001'
const normVar = (v) => {
  if (v == null) return null
  let s = String(v).trim()
  if (/^\d+\.0+$/.test(s)) s = s.split('.')[0]
  if (/^\d+(\.\d+)?e\+\d+$/i.test(s)) { const n = Number(s); s = Number.isSafeInteger(n) ? String(n) : s }
  if (!/^\d{1,19}$/.test(s)) return null
  s = s.replace(/^0+/, '')
  return s || null
}
const splitPaste = (txt) => txt.split(/[\s,;|]+/).map(x => x.trim()).filter(Boolean)
const pad = (n) => String(n).padStart(2, '0')
const isoOf = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const localToday = () => isoOf(new Date())
const dmy = (s) => (s ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : '')
// an Excel / CSV date cell → 'YYYY-MM-DD' ('' blank, null unreadable)
const cellDate = (v) => {
  if (v == null || v === '') return ''
  if (v instanceof Date && !Number.isNaN(v.getTime())) return isoOf(v)
  if (typeof v === 'number') { const p = XLSX.SSF.parse_date_code(v); return p ? `${p.y}-${pad(p.m)}-${pad(p.d)}` : null }
  const s = String(v).trim()
  let m = /^(\d{4})-(\d{1,2})-(\d{1,2})/.exec(s)
  if (m) return `${m[1]}-${pad(m[2])}-${pad(m[3])}`
  m = /^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})$/.exec(s)          // DD-MM-YYYY (as the app shows dates)
  if (m) return `${m[3]}-${pad(m[2])}-${pad(m[1])}`
  return null
}
const cellFlag = (v) => {
  const s = String(v ?? '').trim().toUpperCase()
  if (!s) return null
  if (['Y', 'YES', '1', 'TRUE'].includes(s)) return true
  if (['N', 'NO', '0', 'FALSE'].includes(s)) return false
  return undefined
}
const pctTxt = (v) => (v == null ? '' : `${Math.round(v * 1000) / 10}%`)

// ── period: From, then To date / till stock end (optionally "or by" a date) / no end ──
const NEW_PERIOD = (today) => ({ from: today, end: 'NONE', to: '' })
const toPeriod = (p) => ({ from_date: p.from || null, to_date: p.end !== 'NONE' && p.to ? p.to : null, till_stock_end: p.end === 'STOCK' })
const periodError = (p, today) => {
  if (!p.from) return 'Pick a From date'
  if (p.end === 'DATE' && !p.to) return 'Pick a To date'
  if (p.to && p.end !== 'NONE' && p.to < today) return 'To date has already passed'
  if (p.to && p.end !== 'NONE' && p.to < p.from) return 'To date is before From date'
  return null
}
const endText = (till, to) => (till && to ? `Till stock end or ${dmy(to)}` : till ? 'Till stock end' : to ? `To ${dmy(to)}` : 'No end')
const periodText = (p) => `From ${dmy(p.from)} · ${endText(p.end === 'STOCK', p.end !== 'NONE' ? p.to : null)}`

function PeriodPicker({ value, onChange, today }) {
  const set = (patch) => onChange({ ...value, ...patch })
  const minTo = value.from && value.from > today ? value.from : today
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs">
      <label className="flex items-center gap-1 font-semibold text-gray-700">From
        <input type="date" value={value.from} onChange={e => set({ from: e.target.value })}
          className="font-normal border border-gray-300 rounded px-1 py-0.5" />
      </label>
      <span className="font-semibold text-gray-700">Ends</span>
      <label className="flex items-center gap-1">
        <input type="radio" checked={value.end === 'DATE'} onChange={() => set({ end: 'DATE' })} /> on To date
        <input type="date" value={value.end === 'DATE' ? value.to : ''} min={minTo} disabled={value.end !== 'DATE'}
          onChange={e => set({ to: e.target.value })} className="border border-gray-300 rounded px-1 py-0.5 disabled:opacity-40" />
      </label>
      <label className="flex items-center gap-1" title="Ends once the MSA shows no warehouse stock (STK_QTY) of the VAR_ART after it had some. A restock never reactivates it — this page suggests it.">
        <input type="radio" checked={value.end === 'STOCK'} onChange={() => set({ end: 'STOCK' })} /> till stock end
      </label>
      {value.end === 'STOCK' && (
        <label className="flex items-center gap-1 text-gray-600" title="Optional: also end on this date, whichever comes first">
          or by <input type="date" value={value.to} min={minTo} onChange={e => set({ to: e.target.value })}
            className="border border-gray-300 rounded px-1 py-0.5" /> <span className="text-gray-400">(optional)</span>
        </label>
      )}
      <label className="flex items-center gap-1">
        <input type="radio" checked={value.end === 'NONE'} onChange={() => set({ end: 'NONE', to: '' })} /> no end date
      </label>
    </div>
  )
}

function Badge({ map, s, title }) {
  const st = map[s] || {}
  return <span title={title} className={`inline-block px-1.5 py-0.5 rounded border text-[11px] whitespace-nowrap ${st.cls || ''}`}>{st.label || s}</span>
}

// hover = the option's variants in the MSA (listed / size A marked); click = the same in GhTable
const OPT_COLS = [
  { key: 'VAR_ART', label: 'VAR_ART', render: x => <span className={x._self ? 'font-bold' : ''}>{x.VAR_ART}</span> },
  { key: 'SZ', label: 'MSA SIZE' },
  { key: 'PLAN', label: 'PLAN CONT % (CO)', align: 'right', tip: 'Master_CONT_SZ CO row for the size — blank = not in the plan', value: x => (x.PLAN_CO == null ? null : Math.round(x.PLAN_CO * 1000) / 10) },
  { key: 'FNL_Q', label: 'MSA FNL_Q', align: 'right', tip: 'ARS_MSA_VAR_ART.FNL_Q (FRESH), all RDCs' },
  { key: 'TAKES', label: 'ALLOCATION TAKES' },
]
const takes = (x) => (x.LISTED ? 'Size A list → 100 % share' : x.FULL ? 'Size A → 100 % share' : x.PLAN_CO != null || x.PLAN_AVG != null ? 'Size plan (CONT)' : 'Size plan — not planned (CONT 0)')
const optDetail = (r) => {
  const list = (r.OPT_VARIANTS || []).map(x => ({ ...x, VAR_ART: String(x.VAR_ART), TAKES: takes(x), _self: String(x.VAR_ART) === r.VAR_ART }))
  const mark = {}
  list.forEach((x, i) => { if (x.LISTED || x.FULL) mark[i] = 'bg-indigo-50' })
  return {
    title: `Option ${r.GEN_ART_NUMBER ?? '?'} · ${r.CLR ?? '?'} — ${list.length} variant${list.length === 1 ? '' : 's'} in the MSA`,
    sub: 'Allocation option = store × MAJ_CAT × GEN_ART × CLR. The listed and size A variants share one 100 % of OPT_MBQ (by MSA stock); the rest keep the size plan.',
    head: ['VAR_ART', 'MSA SIZE', 'PLAN CONT %', 'MSA FNL_Q', 'ALLOCATION TAKES'], right: new Set([2, 3]), mark,
    rows: list.map(x => [<span key="v" className={x._self ? 'font-bold' : ''}>{x.VAR_ART}</span>, x.SZ, x.PLAN_CO == null ? '—' : pctTxt(x.PLAN_CO), fmt(x.FNL_Q), takes(x)]),
    empty: 'The VAR_ART is not in the latest MSA',
    table: { id: 'detail-option', columns: OPT_COLS, rows: list, rowKey: x => x.VAR_ART, rowClass: x => (x.LISTED || x.FULL ? 'bg-indigo-50' : ''), csvName: `option_${r.GEN_ART_NUMBER}_${r.CLR}` },
  }
}
const RDC_COLS = [
  { key: 'RDC', label: 'RDC', render: x => <b>{x.RDC}</b> },
  { key: 'STK', label: 'STK_QTY', align: 'right', tip: 'ARS_MSA_VAR_ART.STK_QTY at the RDC (every pool) — what "till stock end" watches' },
  { key: 'FNL_Q', label: 'FNL_Q', align: 'right', tip: 'ARS_MSA_VAR_ART.FNL_Q (FRESH) at the RDC — free to allocate' },
]
const rdcDetail = (r) => ({
  title: `VAR_ART ${r.VAR_ART} — MSA stock by RDC`,
  sub: 'Latest MSA run · STK_QTY = warehouse stock (till stock end watches it) · FNL_Q = free to allocate',
  head: ['RDC', 'STK_QTY', 'FNL_Q'], right: new Set([1, 2]),
  rows: (r.RDC_LIST || []).map(x => [<b key="r">{x.RDC}</b>, fmt(x.STK), fmt(x.FNL_Q)]),
  total: ['Total', fmt(r.STK), fmt(r.FNL_Q)],
  table: { id: 'detail-rdc', columns: RDC_COLS, rows: r.RDC_LIST || [], rowKey: x => x.RDC, csvName: `msa_stock_by_rdc_${r.VAR_ART}` },
})

// columns shared by the list and the check table in the Add window
const effectColumns = () => [
  { key: 'STATE', label: 'WHAT THE LIST DOES', value: r => STATE[r.STATE]?.label, render: r => <Badge map={STATE} s={r.STATE} title={r.STATE_TEXT} /> },
  { key: 'MAJ_CAT', label: 'MAJ_CAT', w: 150 },
  { key: 'GEN_ART_NUMBER', label: 'GEN_ART' },
  { key: 'CLR', label: 'CLR' },
  { key: 'SZ', label: 'SIZE', tip: 'Size in the product master (VW_MASTER_PRODUCT, after the size swap) — what MSA, Grid and Listing keep' },
  {
    key: 'PLAN', label: 'PLAN CONT %', align: 'right',
    tip: 'The size plan for this size (Master_CONT_SZ, CONT > 0): the CO row\'s CONT, and the mean over the planned stores. '
      + 'Allocation would give this share without the list; on the list it takes 100 % instead. "not in plan" = CONT 0 today.',
    value: r => (r.PLAN_CO != null ? Math.round(r.PLAN_CO * 1000) / 10 : r.PLAN_AVG != null ? Math.round(r.PLAN_AVG * 1000) / 10 : null),
    render: r => (r.PLAN_CO == null && r.PLAN_AVG == null
      ? <span className="text-red-600" title={r.PLAN_SIZES?.length ? `Plan sizes of ${r.MAJ_CAT}: ${r.PLAN_SIZES.join(', ')}` : `${r.MAJ_CAT || 'MAJ_CAT'} has no size plan`}>not in plan</span>
      : <span title={`CO ${pctTxt(r.PLAN_CO) || '—'} · mean ${pctTxt(r.PLAN_AVG)} over ${r.PLAN_STORES} store(s) + CO · plan sizes: ${(r.PLAN_SIZES || []).join(', ')}`}>
        {r.PLAN_CO != null ? <b>{pctTxt(r.PLAN_CO)}</b> : <span className="text-gray-400">no CO</span>}
        <span className="text-gray-500 text-[11px]"> · avg {pctTxt(r.PLAN_AVG)} · {fmt(r.PLAN_STORES)} st</span>
      </span>),
  },
  {
    key: 'STK', label: 'MSA STK', align: 'right',
    tip: 'Warehouse stock on the latest MSA (ARS_MSA_VAR_ART.STK_QTY, every RDC and pool) — "till stock end" ends when it is 0. Hover for RDCs, click for the table.',
    render: r => (r.STK || r.FNL_Q
      ? <DetailHover detail={rdcDetail(r)} tableProps={DETAIL_TABLE} className="border-b border-dotted border-gray-400 hover:text-indigo-600"><Fig v={r.STK} /></DetailHover>
      : <span className="text-gray-300">0</span>),
  },
  { key: 'FNL_Q', label: 'MSA FNL_Q', align: 'right', tip: 'Free to allocate (ARS_MSA_VAR_ART.FNL_Q, FRESH, all RDCs)', render: r => (r.FNL_Q ? <Fig v={r.FNL_Q} /> : <span className="text-gray-300">0</span>) },
  {
    key: 'OPT_SIZES', label: 'OPTION', align: 'right',
    tip: 'Variants of its option (GEN_ART × CLR) in the MSA. Hover for which share the 100 % and which keep the size plan, click for the table.',
    render: r => (r.OPT_SIZES
      ? <DetailHover detail={optDetail(r)} tableProps={DETAIL_TABLE} className="border-b border-dotted border-gray-400 hover:text-indigo-600">{r.OPT_SIZES} var</DetailHover>
      : <span className="text-gray-300">—</span>),
  },
  { key: 'OPT_OTHER_SIZES', label: 'SIZES KEEP PLAN', tip: 'Sizes of the option that are not listed and not A — they keep their CONT from the size plan' },
  { key: 'SZ_APPLICABLE', label: 'SZ_APPLICABLE' },
  { key: 'ARTICLE_DESC', label: 'ARTICLE_DESC', w: 200 },
  { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
  { key: 'MRP', label: 'MRP', align: 'right' },
]

// header checkbox: tick = select every shown row, untick = clear (half = some selected)
function SelectAll({ shownRef, sel, setSel }) {
  const shown = shownRef.current || []
  const n = shown.reduce((a, r) => a + (sel.has(r.VAR_ART) ? 1 : 0), 0)
  const all = shown.length > 0 && n === shown.length
  return (
    <input type="checkbox" aria-label="Select all shown rows / clear" checked={all} disabled={!shown.length}
      ref={el => { if (el) el.indeterminate = n > 0 && !all }}
      title={all ? 'Clear the selection' : `Select all ${shown.length} shown row(s)`}
      onChange={() => setSel(all || n > 0 ? new Set() : new Set(shown.map(r => r.VAR_ART)))}
      onClick={e => e.stopPropagation()} />
  )
}

function Dialog({ title, onClose, wide, children, foot }) {
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4">
      <div className={`bg-white rounded-lg shadow-2xl w-full ${wide ? 'max-w-6xl max-h-[92vh]' : 'max-w-xl max-h-[85vh]'} flex flex-col`}>
        <div className="flex items-center px-4 py-3 border-b border-gray-100">
          <span className="font-semibold text-gray-800 text-sm flex items-center gap-1">{title}</span>
          <button onClick={onClose} className="ml-auto" aria-label="Close"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-3">{children}</div>
        <div className="flex justify-end gap-2 px-4 py-3 border-t border-gray-100">{foot}</div>
      </div>
    </div>
  )
}

function Remarks({ value, onChange, placeholder, autoFocus }) {
  return (
    <div>
      <label className="font-semibold text-gray-700">Remarks <span className="text-red-500">*</span></label>
      <textarea value={value} onChange={e => onChange(e.target.value)} rows={2} maxLength={1000} autoFocus={autoFocus}
        placeholder={placeholder} className="mt-1 w-full border border-gray-300 rounded p-2 focus:outline-none focus:border-indigo-400" />
    </div>
  )
}

// ── Add window: paste or upload → period → check → add ───────────────────
function AddDialog({ acc, listed, today, onClose, onSaved }) {
  const [mode, setMode] = useState(acc.create ? 'paste' : 'upload')
  const [text, setText] = useState('')
  const [file, setFile] = useState(null)            // { name, items: [{ var_art, remarks, from_date, to_date, till_stock_end }] }
  const [replace, setReplace] = useState(false)
  const [updateExisting, setUpdateExisting] = useState(false)
  const [period, setPeriod] = useState(() => NEW_PERIOD(today))
  const [checked, setChecked] = useState(null)
  const [busy, setBusy] = useState(false)
  const [remarks, setRemarks] = useState('')
  const [errors, setErrors] = useState(null)
  const [rt, setRt] = useState(null)                 // who approves (RoutePreview): { direct, error }

  const items = useMemo(() => {
    if (mode === 'upload') return file?.items || []
    return splitPaste(text).map(v => ({ var_art: v }))
  }, [mode, file, text])
  const own = useMemo(() => Object.fromEntries(items.filter(x => normVar(x.var_art)).map(x => [normVar(x.var_art), x])), [items])

  const readFile = async (f) => {
    setChecked(null); setErrors(null)
    if (!f) return
    try {
      const wb = XLSX.read(await f.arrayBuffer(), { type: 'array', cellDates: true })
      const ws = wb.Sheets[wb.SheetNames[0]]
      const rows = XLSX.utils.sheet_to_json(ws, { header: 1, defval: '', raw: true })
      if (!rows.length) return toast.error('The file is empty')
      const head = rows[0].map(h => String(h).trim().toUpperCase().replace(/\s+/g, '_'))
      const at = (...names) => head.findIndex(h => names.includes(h))
      let vi = at('VAR_ART', 'ARTICLE_NUMBER', 'ARTICLE', 'MATNR')
      const ri = at('REMARKS', 'REMARK'), fi = at('FROM_DATE', 'FROM'), ti = at('TO_DATE', 'TO'), si = at('TILL_STOCK_END', 'TILL_STOCK')
      let body = rows.slice(1)
      if (vi < 0) {                     // no header → first column, from the first row
        vi = 0; body = rows
        if (!normVar(rows[0][0])) return toast.error('No VAR_ART column — download the template')
      }
      const bad = []
      const out = body.map((r, i) => {
        const x = { var_art: String(r[vi] ?? '').trim(), remarks: ri >= 0 ? String(r[ri] ?? '').trim() || null : null }
        if (fi >= 0) { const d = cellDate(r[fi]); if (d === null) bad.push(`row ${i + 2} FROM_DATE`); else if (d) x.from_date = d }
        if (ti >= 0) { const d = cellDate(r[ti]); if (d === null) bad.push(`row ${i + 2} TO_DATE`); else if (d) x.to_date = d }
        if (si >= 0) { const b = cellFlag(r[si]); if (b === undefined) bad.push(`row ${i + 2} TILL_STOCK_END`); else if (b !== null) x.till_stock_end = b }
        return x
      }).filter(x => x.var_art)
      if (bad.length) toast.error(`Unreadable: ${bad.slice(0, 5).join(', ')}${bad.length > 5 ? ` +${bad.length - 5}` : ''} — dates as YYYY-MM-DD or DD-MM-YYYY, Y / N`)
      setFile({ name: f.name, items: out })
      toast.success(`${f.name}: ${out.length} row(s) read`)
    } catch {
      toast.error(`Could not read ${f.name}`)
    }
  }
  const template = () => {
    const ws = XLSX.utils.aoa_to_sheet([
      ['VAR_ART', 'FROM_DATE', 'TO_DATE', 'TILL_STOCK_END', 'REMARKS'],
      ['1135100701002', today, '', 'Y', 'blank cells take the window\'s period / remarks'],
    ])
    ws['!cols'] = [{ wch: 18 }, { wch: 12 }, { wch: 12 }, { wch: 15 }, { wch: 60 }]
    const wb = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(wb, ws, 'Size A list')
    XLSX.writeFile(wb, 'size_a_var_art_template.xlsx')
  }
  const runCheck = async () => {
    if (!items.length) return toast.error(mode === 'upload' ? 'Choose a file first' : 'Paste VAR_ARTs first')
    setBusy(true); setErrors(null)
    try {
      const r = await szAVarArtAPI.check({ var_arts: items.map(x => x.var_art) })
      setChecked(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Check failed')
    } finally {
      setBusy(false)
    }
  }
  const rows = checked?.rows || []
  const ok = (r) => r.STATE !== 'NOT_IN_MASTER' && r.IN_SCOPE
  const addable = rows.filter(r => ok(r) && !r.LISTED)
  const updatable = updateExisting ? rows.filter(r => ok(r) && r.LISTED) : []
  const fileSet = useMemo(() => new Set(rows.map(r => r.VAR_ART)), [rows])
  const toRemove = mode === 'upload' && replace ? listed.filter(v => !fileSet.has(v)) : []
  const skipped = {
    listed: rows.filter(r => r.LISTED && !updateExisting).length,
    master: rows.filter(r => r.STATE === 'NOT_IN_MASTER').length,
    scope: rows.filter(r => r.STATE !== 'NOT_IN_MASTER' && !r.IN_SCOPE).length,
  }
  const perr = periodError(period, today)
  const rowPeriod = (v) => {             // a file row's own cells over the window's period
    const o = own[v] || {}, p = toPeriod(period)
    const till = o.till_stock_end ?? p.till_stock_end
    return { from: o.from_date || p.from_date, to: o.to_date || p.to_date, till }
  }
  const onSave = (r) => (!ok(r) ? (r.STATE === 'NOT_IN_MASTER' ? 'Skipped — not in master' : 'Skipped — outside your scope')
    : !r.LISTED ? 'Added' : !updateExisting ? 'Already listed — unchanged' : ENDED.has(r.STATUS) ? 'Reactivated' : 'Period updated')
  const body = (rmk) => ({
    add: [...addable, ...updatable].map(x => {
      const o = own[x.VAR_ART] || {}
      return { var_art: x.VAR_ART, remarks: o.remarks || null, from_date: o.from_date || null, to_date: o.to_date || null, till_stock_end: o.till_stock_end ?? null }
    }),
    remove: toRemove, period: toPeriod(period), update_existing: updateExisting, remarks: rmk,
    source: mode === 'upload' ? 'UPLOAD' : 'PAGE',
  })
  const save = async () => {
    setBusy(true); setErrors(null)
    try {
      const r = await szAVarArtAPI.save(body(remarks))
      toast.success(r.data?.message || 'Saved', { duration: 8000 })
      bell(); onSaved(); onClose()
    } catch (e) {
      const d = e?.response?.data || {}
      if (d.errors) setErrors(d.errors)
      else toast.error(d.detail || 'Save failed')
    } finally {
      setBusy(false)
    }
  }
  const checkCols = useMemo(() => [
    { key: 'VAR_ART', label: 'VAR_ART', w: 130 },
    {
      key: 'ON_SAVE', label: 'ON SAVE', value: onSave,
      render: r => { const t = onSave(r); return <span className={t.startsWith('Skipped') ? 'text-red-600' : t.startsWith('Already') ? 'text-gray-500' : 'font-semibold text-emerald-700'}>{t}</span> },
    },
    { key: 'PERIOD', label: 'PERIOD', value: r => { const p = rowPeriod(r.VAR_ART); return `${dmy(p.from)} · ${endText(p.till, p.to)}` } },
    { key: 'STATUS', label: 'NOW', value: r => (r.STATUS ? STATUS[r.STATUS]?.label : 'Not listed'), render: r => (r.STATUS ? <Badge map={STATUS} s={r.STATUS} /> : <span className="text-gray-400">Not listed</span>) },
    ...effectColumns(),
    ...(mode === 'upload' ? [{ key: 'OWN_REMARKS', label: 'FILE REMARKS', value: r => own[r.VAR_ART]?.remarks || '' }] : []),
  ], [mode, own, period, updateExisting])   // eslint-disable-line react-hooks/exhaustive-deps
  const n = addable.length + updatable.length + toRemove.length

  return (
    <Dialog wide title={<><Plus size={14} /> Add VAR_ARTs to the Size A list</>} onClose={onClose}
      foot={<>
        <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
        <button onClick={save} disabled={busy || !checked || !n || !!perr || remarks.trim().length < 3 || !rt || !!rt.error}
          title={perr || rt?.error || ''}
          className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
          <SendIcon rt={rt} busy={busy && checked} icon={<Plus size={13} />} />
          {sendText(rt, [`Add ${addable.length}`, updatable.length ? `update ${updatable.length}` : '', toRemove.length ? `remove ${toRemove.length}` : ''].filter(Boolean).join(', '))}
        </button>
      </>}>
      <div className="flex gap-1">
        {acc.create && (
          <button onClick={() => { setMode('paste'); setChecked(null) }}
            className={`px-3 py-1 rounded border ${mode === 'paste' ? 'bg-indigo-600 text-white border-indigo-600' : 'border-gray-300 hover:bg-gray-50'}`}>Paste VAR_ARTs</button>
        )}
        {acc.upload && (
          <button onClick={() => { setMode('upload'); setChecked(null) }}
            className={`px-3 py-1 rounded border ${mode === 'upload' ? 'bg-indigo-600 text-white border-indigo-600' : 'border-gray-300 hover:bg-gray-50'}`}>Upload file</button>
        )}
      </div>
      {mode === 'paste' ? (
        <div>
          <textarea value={text} onChange={e => { setText(e.target.value); setChecked(null) }} rows={4} autoFocus
            placeholder="VAR_ARTs — one per line, or separated by comma / space (copy a column from Excel)"
            className="w-full border border-gray-300 rounded p-2 font-mono focus:outline-none focus:border-indigo-400" />
          <div className="text-[11px] text-gray-500">{items.length} value(s) · SAP MATNR with leading zeros is read as the VAR_ART</div>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <input type="file" accept=".xlsx,.xls,.csv" onChange={e => readFile(e.target.files?.[0])} className="text-xs" />
          <button onClick={template} className="flex items-center gap-1 px-2 py-1 border border-gray-300 rounded hover:bg-gray-50"><FileDown size={12} /> Template</button>
          {file && <span className="text-gray-600">{file.name}: {file.items.length} row(s)</span>}
          <label className={`flex items-center gap-1 ${acc.remove ? '' : 'opacity-50'}`}
            title={acc.remove ? 'Remove listed VAR_ARTs that are not in the file (inside your scope)' : 'Needs Remove VAR_ART (Settings → Roles › Master › Size A Articles)'}>
            <input type="checkbox" checked={replace} disabled={!acc.remove} onChange={e => setReplace(e.target.checked)} />
            Replace the list (remove VAR_ARTs not in the file)
          </label>
          <span className="w-full text-[11px] text-gray-500">Columns: <b>VAR_ART</b> (or ARTICLE_NUMBER / MATNR); optional <b>FROM_DATE</b>, <b>TO_DATE</b> (YYYY-MM-DD or DD-MM-YYYY), <b>TILL_STOCK_END</b> (Y / N), <b>REMARKS</b> per row — a blank cell takes the period below. First sheet is read.</span>
        </div>
      )}
      <div className="p-2 rounded border border-gray-200 bg-slate-50 space-y-1">
        <div className="flex items-center gap-1 font-semibold text-gray-700"><CalendarRange size={13} /> Period {mode === 'upload' && <span className="font-normal text-gray-500">(for rows whose cells are blank)</span>}</div>
        <PeriodPicker value={period} onChange={setPeriod} today={today} />
        {perr && <div className="text-red-600">{perr}</div>}
        {acc.edit && (
          <label className="flex items-center gap-1 text-gray-700" title="VAR_ARTs already on the list take this period too; ended ones are reactivated">
            <input type="checkbox" checked={updateExisting} onChange={e => setUpdateExisting(e.target.checked)} />
            Also set this period on VAR_ARTs already on the list (reactivates ended ones)
          </label>
        )}
      </div>
      <div className="flex items-center gap-2">
        <button onClick={runCheck} disabled={busy || !items.length}
          className="flex items-center gap-1 px-3 py-1.5 border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50 disabled:opacity-50">
          {busy && !checked ? <Loader2 size={13} className="animate-spin" /> : <Search size={13} />} Check {items.length || ''} VAR_ART{items.length === 1 ? '' : 's'}
        </button>
        {checked && (
          <span className="text-gray-600">
            <b className="text-emerald-700">{addable.length} to add</b>
            {updatable.length > 0 && <> · <b className="text-indigo-700">{updatable.length} period updated</b></>}
            {skipped.listed > 0 && <> · {skipped.listed} already listed</>}
            {skipped.master > 0 && <> · <span className="text-red-600">{skipped.master} not in master</span></>}
            {skipped.scope > 0 && <> · <span className="text-red-600">{skipped.scope} outside your scope</span></>}
            {checked.invalid?.length > 0 && <> · <span className="text-red-600" title={checked.invalid.slice(0, 50).join(', ')}>{checked.invalid.length} not a number</span></>}
            {checked.duplicates > 0 && <> · {checked.duplicates} duplicate(s) ignored</>}
            {toRemove.length > 0 && <> · <span className="text-red-700 font-semibold">{toRemove.length} removed (not in file)</span></>}
            {' '}· MSA free stock on those to add: <b>{fmt(addable.reduce((s, r) => s + (r.FNL_Q || 0), 0))}</b> pcs
          </span>
        )}
      </div>
      {checked && (
        <GhTable id="check" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={checkCols} stickyFirst maxHeight="36vh"
          rowKey={r => r.VAR_ART} csvName="size_a_check" emptyText="No VAR_ART number in the input"
          rowClass={r => (r.LISTED && !updateExisting ? 'text-gray-400' : !ok(r) ? 'bg-red-50/40' : '')} />
      )}
      {errors?.length > 0 && (
        <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700">
          <div className="font-semibold mb-1">Not saved — fix these first:</div>
          {errors.slice(0, 50).map((e, i) => <div key={i}>{e.where}: {e.error}</div>)}
        </div>
      )}
      {checked && (
        <>
          <div className="p-2 rounded border border-sky-200 bg-sky-50 text-sky-800">
            Written to <span className="font-mono">{TABLE}</span> once approved (at once when no approval is needed). While in effect, the <b>allocation runs</b> treat each VAR_ART as size A: 100 % of
            its option's MBQ (shared by MSA stock with other size A / listed variants of the option); the option's other sizes keep their size plan.
            <b> Till stock end</b>: it ends once the MSA shows no warehouse stock; a later restock does not switch it back on — this page suggests it.
          </div>
          {n > 0 && <RoutePreview module={MODULE} payload={body('preview')} onState={setRt} />}
          <Remarks value={remarks} onChange={setRemarks}
            placeholder="Why do these VAR_ARTs ship as size A? (kept with each one and in the history with your name and the time)" />
        </>
      )}
    </Dialog>
  )
}

// ── Set period / reactivate window (selected rows) ────────────────────────
function PeriodDialog({ rows, today, onClose, onSaved }) {
  const ended = rows.filter(r => ENDED.has(r.STATUS))
  const [period, setPeriod] = useState(() => ({ ...NEW_PERIOD(today), end: ended.length === rows.length ? 'STOCK' : 'NONE' }))
  const [remarks, setRemarks] = useState('')
  const [busy, setBusy] = useState(false)
  const [rt, setRt] = useState(null)
  const perr = periodError(period, today)
  const body = (rmk) => ({ update: rows.map(x => x.VAR_ART), period: toPeriod(period), remarks: rmk, source: 'PAGE' })
  const save = async () => {
    setBusy(true)
    try {
      const r = await szAVarArtAPI.save(body(remarks))
      toast.success(r.data?.message || 'Saved', { duration: 8000 })
      bell(); onSaved(); onClose()
    } catch (e) {
      const d = e?.response?.data || {}
      toast.error(d.errors ? d.errors.slice(0, 5).map(x => `${x.where}: ${x.error}`).join(' · ') : d.detail || 'Save failed')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog title={<><CalendarRange size={14} /> {ended.length ? `Reactivate / set period — ${rows.length} VAR_ART${rows.length === 1 ? '' : 's'}` : `Set period — ${rows.length} VAR_ART${rows.length === 1 ? '' : 's'}`}</>}
      onClose={onClose}
      foot={<>
        <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
        <button onClick={save} disabled={busy || !!perr || remarks.trim().length < 3 || !rt || !!rt.error} title={perr || rt?.error || ''}
          className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
          <SendIcon rt={rt} busy={busy} icon={ended.length ? <RotateCcw size={13} /> : <CalendarRange size={13} />} /> {sendText(rt, 'Save with remarks')}
        </button>
      </>}>
      <div className="max-h-36 overflow-auto font-mono text-gray-700">
        {rows.map(r => (
          <div key={r.VAR_ART}>{r.VAR_ART} · {r.MAJ_CAT || '?'} · {r.SZ || '?'} · <span className="font-sans">{STATUS[r.STATUS]?.label} · {r.END}</span>
            {r.STATUS === 'RESTOCKED' && <span className="font-sans text-amber-700"> · stock now {fmt(r.STK)}</span>}</div>
        ))}
      </div>
      <PeriodPicker value={period} onChange={setPeriod} today={today} />
      {perr && <div className="text-red-600">{perr}</div>}
      <div className="p-2 rounded border border-sky-200 bg-sky-50 text-sky-800">
        {periodText(period)} for all of them.{ended.length > 0 && <> <b>{ended.length}</b> ended at stock end {ended.length === 1 ? 'is' : 'are'} switched on again.</>}
        {' '}Once approved (at once when no approval is needed), the next allocation run reads it.
      </div>
      {!perr && <RoutePreview module={MODULE} payload={body('preview')} onState={setRt} />}
      <Remarks value={remarks} onChange={setRemarks} autoFocus placeholder="Why does the period change / why reactivate? (kept in the history)" />
    </Dialog>
  )
}

// ── Remove window ─────────────────────────────────────────────────────────
function RemoveDialog({ rows, onClose, onSaved }) {
  const [remarks, setRemarks] = useState('')
  const [busy, setBusy] = useState(false)
  const [rt, setRt] = useState(null)
  const qty = rows.reduce((s, r) => s + (r.FNL_Q || 0), 0)
  const body = (rmk) => ({ remove: rows.map(x => x.VAR_ART), remarks: rmk, source: 'PAGE' })
  const save = async () => {
    setBusy(true)
    try {
      const r = await szAVarArtAPI.save(body(remarks))
      toast.success(r.data?.message || 'Removed', { duration: 8000 })
      bell(); onSaved(); onClose()
    } catch (e) {
      const d = e?.response?.data || {}
      toast.error(d.errors ? d.errors.slice(0, 5).map(x => `${x.where}: ${x.error}`).join(' · ') : d.detail || 'Remove failed')
    } finally {
      setBusy(false)
    }
  }
  return (
    <Dialog title={`Remove ${rows.length} VAR_ART${rows.length === 1 ? '' : 's'} from the Size A list`} onClose={onClose}
      foot={<>
        <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
        <button onClick={save} disabled={busy || remarks.trim().length < 3 || !rt || !!rt.error} title={rt?.error || ''}
          className="flex items-center gap-1 px-3 py-1.5 text-xs bg-red-600 text-white rounded hover:bg-red-700 disabled:opacity-50">
          <SendIcon rt={rt} busy={busy} icon={<Trash2 size={13} />} /> {sendText(rt, 'Remove with remarks')}
        </button>
      </>}>
      <div className="max-h-40 overflow-auto font-mono text-gray-700">{rows.map(r => <div key={r.VAR_ART}>{r.VAR_ART} · {r.MAJ_CAT || '?'} · {r.SZ || '?'}</div>)}</div>
      <div className="p-2 rounded border border-amber-200 bg-amber-50 text-amber-800">
        Once approved, from the next allocation run these VAR_ARTs go back to their size plan ({fmt(qty)} pcs of MSA free stock on them today) — a size the
        plan does not hold gets CONT 0 and does not ship. To stop one for a while instead, set its period.
      </div>
      <RoutePreview module={MODULE} payload={body('preview')} onState={setRt} />
      <Remarks value={remarks} onChange={setRemarks} autoFocus placeholder="Why are they removed? (kept in the history)" />
    </Dialog>
  )
}

// ── Size A list ───────────────────────────────────────────────────────────
function ListTab({ data, acc, today, status, setStatus, state, setState, onSaved, waiting = {}, openReq }) {
  const [sel, setSel] = useState(() => new Set())
  const [dialog, setDialog] = useState(null)          // 'add' | 'period' | 'remove'
  const shownRef = useRef([])
  useEffect(() => { setSel(new Set()) }, [data])
  const rows = useMemo(() => data.rows.filter(r => (!state || r.STATE === state) && (!status || r.STATUS === status)),
    [data.rows, state, status])
  const canSelect = acc.edit || acc.remove
  const toggle = (v) => setSel(s => { const n = new Set(s); if (n.has(v)) n.delete(v); else n.add(v); return n })
  const columns = useMemo(() => [
    ...(canSelect ? [{
      key: '_SEL', label: 'SELECT', nofilter: true, noexport: true, w: 34, value: r => (sel.has(r.VAR_ART) ? 1 : 0),
      head: <SelectAll shownRef={shownRef} sel={sel} setSel={setSel} />,
      render: r => <input type="checkbox" aria-label={`Select ${r.VAR_ART}`} checked={sel.has(r.VAR_ART)} onChange={() => toggle(r.VAR_ART)} onClick={e => e.stopPropagation()} />,
    }] : []),
    { key: 'VAR_ART', label: 'VAR_ART', w: 150,
      render: r => (waiting[r.VAR_ART]
        ? <span className="flex items-center gap-1">{r.VAR_ART}
          <button onClick={e => { e.stopPropagation(); openReq?.(waiting[r.VAR_ART]) }} title="A change of it waits for approval — open the request"
            className="flex items-center gap-0.5 px-1 rounded bg-amber-100 text-amber-800 text-[10px] font-semibold hover:bg-amber-200"><Clock size={10} />REQ-{waiting[r.VAR_ART]}</button></span>
        : r.VAR_ART) },
    { key: 'STATUS', label: 'STATUS', value: r => STATUS[r.STATUS]?.label, tip: 'Where the period stands today — only "In effect" ships as size A', render: r => <Badge map={STATUS} s={r.STATUS} title={r.STATUS_TEXT} /> },
    { key: 'FROM_DATE', label: 'FROM', value: r => r.FROM_DATE || '', render: r => (r.FROM_DATE ? dmy(r.FROM_DATE) : <span className="text-gray-400">start</span>) },
    { key: 'END', label: 'ENDS', tip: 'To date, till stock end (the MSA shows no warehouse stock), both (whichever first) or no end', value: r => endText(r.TILL_STOCK_END, r.TO_DATE) },
    {
      key: 'SUGGEST', label: 'SUGGESTION', w: 260, wrap: true,
      tip: 'From the history: VAR_ARTs that ended at stock end and have stock again — reactivate them with Set period if they should ship as size A again',
      render: r => (r.SUGGEST ? <span className="text-amber-800" title={r.SUGGEST}><AlertTriangle size={11} className="inline mr-0.5" />{r.SUGGEST}</span>
        : r.STATUS === 'ACTIVE' && r.TILL_STOCK_END && !r.STOCK_SEEN ? <span className="text-gray-500">Waiting for stock — ends after its stock runs out</span> : ''),
    },
    { key: 'ENDED_AT', label: 'ENDED AT (IST)', value: r => r.ENDED_AT || '' },
    ...effectColumns(),
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 240 },
    { key: 'ADDED_BY', label: 'BY' },
    { key: 'ADDED_AT', label: 'LAST CHANGE (IST)' },
    { key: 'CHANGES', label: 'CHANGED', align: 'right', tip: 'Times this VAR_ART was added, changed, reactivated, removed or ended' },
  ], [canSelect, sel, waiting])   // eslint-disable-line react-hooks/exhaustive-deps
  const selRows = data.rows.filter(r => sel.has(r.VAR_ART))
  const restocked = data.rows.filter(r => r.STATUS === 'RESTOCKED')

  return (
    <>
      {restocked.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-2 rounded-lg border border-amber-300 bg-amber-50 text-xs text-amber-900">
          <AlertTriangle size={14} />
          <span><b>{restocked.length}</b> VAR_ART{restocked.length === 1 ? '' : 's'} ended at stock end {restocked.length === 1 ? 'has' : 'have'} stock again
            ({fmt(restocked.reduce((s, r) => s + (r.STK || 0), 0))} pcs in the warehouse). They stay off until someone reactivates them.</span>
          <button onClick={() => { setStatus('RESTOCKED'); setState('') }} className="px-2 py-0.5 border border-amber-400 rounded hover:bg-amber-100">Show them</button>
          {acc.edit && (
            <button onClick={() => { setSel(new Set(restocked.map(r => r.VAR_ART))); setDialog('period') }}
              className="flex items-center gap-1 px-2 py-0.5 bg-amber-600 text-white rounded hover:bg-amber-700"><RotateCcw size={11} /> Reactivate…</button>
          )}
        </div>
      )}
      <GhTable id="list" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} stickyFirst
        rowKey={r => r.VAR_ART} csvName="size_a_var_art"
        rowClass={r => (sel.has(r.VAR_ART) ? 'bg-indigo-50/60' : r.STATUS === 'RESTOCKED' ? 'bg-amber-50/60' : ENDED.has(r.STATUS) || r.STATUS === 'EXPIRED' ? 'text-gray-500' : r.STATE === 'NOT_IN_MASTER' ? 'bg-red-50/30' : '')}
        emptyText={state || status ? 'No VAR_ART with this filter' : 'The Size A list is empty — Add VAR_ARTs to start'}
        toolbar={shownRows => {
          shownRef.current = shownRows
          return (
            <>
              <select value={status} onChange={e => setStatus(e.target.value)} className="text-xs border border-gray-300 rounded px-1 py-1" aria-label="Status">
                <option value="">All statuses ({data.rows.length})</option>
                {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label} ({data.kpis.statuses?.[k]?.rows || 0})</option>)}
              </select>
              <select value={state} onChange={e => setState(e.target.value)} className="text-xs border border-gray-300 rounded px-1 py-1" aria-label="What the list does">
                <option value="">Any effect</option>
                {Object.entries(STATE).map(([k, v]) => <option key={k} value={k}>{v.label} ({data.kpis.states[k]?.rows || 0})</option>)}
              </select>
              {(acc.create || acc.upload) && (
                <button onClick={() => setDialog('add')} className="flex items-center gap-1 px-2 py-1 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700">
                  <Plus size={12} /> Add VAR_ARTs {acc.upload && <span className="opacity-80">/ <Upload size={11} className="inline" /> Upload</span>}
                </button>
              )}
              {canSelect && (
                <span className="text-[11px] text-gray-500">
                  {sel.size ? <>{sel.size} selected · <button onClick={() => setSel(new Set())} className="text-indigo-600 hover:underline">Clear</button></>
                    : <button onClick={() => setSel(new Set(shownRows.map(r => r.VAR_ART)))} className="text-indigo-600 hover:underline" disabled={!shownRows.length}>Select all {shownRows.length}</button>}
                </span>
              )}
              {acc.edit && (
                <button onClick={() => setDialog('period')} disabled={!selRows.length}
                  className="flex items-center gap-1 px-2 py-1 text-xs border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50 disabled:opacity-50">
                  <CalendarRange size={12} /> Set period / reactivate {selRows.length || ''}
                </button>
              )}
              {acc.remove && (
                <button onClick={() => setDialog('remove')} disabled={!selRows.length}
                  className="flex items-center gap-1 px-2 py-1 text-xs border border-red-300 text-red-700 rounded hover:bg-red-50 disabled:opacity-50">
                  <Trash2 size={12} /> Remove {selRows.length || ''}
                </button>
              )}
              {!acc.create && !acc.upload && !acc.remove && !acc.edit && (
                <span className="text-[11px] text-gray-400 flex items-center gap-1" title="Settings → Roles › Master › Size A Articles"><Lock size={11} /> View only</span>
              )}
            </>
          )
        }} />
      {dialog === 'add' && <AddDialog acc={acc} listed={data.rows.map(r => r.VAR_ART)} today={today} onClose={() => setDialog(null)} onSaved={onSaved} />}
      {dialog === 'period' && selRows.length > 0 && <PeriodDialog rows={selRows} today={today} onClose={() => setDialog(null)} onSaved={onSaved} />}
      {dialog === 'remove' && selRows.length > 0 && <RemoveDialog rows={selRows} onClose={() => setDialog(null)} onSaved={onSaved} />}
    </>
  )
}

// ── Change history ────────────────────────────────────────────────────────
function HistoryTab({ reloadKey }) {
  const [hist, setHist] = useState(null)
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    setLoading(true)
    szAVarArtAPI.history()
      .then(r => setHist(r.data?.data || null))
      .catch(e => toast.error(e?.response?.data?.detail || 'Could not read the history'))
      .finally(() => setLoading(false))
  }, [reloadKey])
  const tone = { ADD: 'text-emerald-700', CHANGE: 'text-indigo-700', REACTIVATE: 'text-amber-700', REMOVE: 'text-red-600', END: 'text-gray-600' }
  const columns = useMemo(() => [
    { key: 'CHANGED_AT', label: 'CHANGED AT (IST)' },
    { key: 'BY', label: 'BY', value: r => r.CHANGED_BY_NAME || r.CHANGED_BY, render: r => <span title={r.CHANGED_BY}>{r.CHANGED_BY_NAME || r.CHANGED_BY}</span> },
    { key: 'VAR_ART', label: 'VAR_ART' },
    { key: 'ACTION', label: 'WHAT', value: r => WHAT[r.ACTION] || r.ACTION, render: r => <b className={tone[r.ACTION] || ''}>{WHAT[r.ACTION] || r.ACTION}</b> },
    { key: 'SOURCE', label: 'HOW', value: r => HOW[r.SOURCE] || r.SOURCE },
    { key: 'FROM_DATE', label: 'FROM', value: r => (r.FROM_DATE ? dmy(r.FROM_DATE) : '') },
    { key: 'ENDS', label: 'ENDS', value: r => (r.TILL_STOCK_END == null && !r.TO_DATE ? '' : endText(r.TILL_STOCK_END, r.TO_DATE)) },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'GEN_ART_NUMBER', label: 'GEN_ART' },
    { key: 'CLR', label: 'CLR' },
    { key: 'SZ', label: 'SIZE THEN' },
    { key: 'MSA_STK', label: 'MSA STK THEN', align: 'right' },
    { key: 'MSA_FNL_Q', label: 'MSA FNL_Q THEN', align: 'right' },
    { key: 'MSA_SEQ', label: 'MSA RUN', align: 'right' },
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 280 },
    { key: 'CHANGE_ID', label: 'SAVE' },
  ], [])   // eslint-disable-line react-hooks/exhaustive-deps
  if (!hist) return <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center">{loading ? <><Loader2 size={16} className="animate-spin" /> Reading history…</> : 'No history'}</div>
  return (
    <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} rows={hist.items} columns={columns} rowKey={r => r.ID}
      csvName="size_a_var_art_history" emptyText="No VAR_ART has been changed yet"
      rowClass={r => (r.ACTION === 'END' ? 'bg-gray-50' : '')}
      toolbar={<span className="text-xs text-gray-500">{hist.saves} save(s) by {hist.users.length} user(s) · stock ends are logged by the MSA / allocation run</span>} />
  )
}

export default function SizeAVarArtPage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : params.get('tab') === 'all' ? 'mine' : 'list'
  const state = params.get('state') || ''
  const status = params.get('status') || ''
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)
  // Settings → Roles › Master › Size A Articles: View / Add / Edit / Delete / Upload / Export — backend checks the same codes
  // Approve = approve / return / reject requests; ADMIN and SUPER_ADMIN have every action (the approver mechanism)
  const can = useAuthStore(s => s.can)
  const roles = useAuthStore(s => s.roles) || []
  const admin = roles.includes('ADMIN') || roles.includes('SUPER_ADMIN')
  const acc = {
    create: admin || can(PAGE, 'CREATE'), edit: admin || can(PAGE, 'EDIT'), remove: admin || can(PAGE, 'DELETE'),
    upload: admin || can(PAGE, 'UPLOAD'), export: can(PAGE, 'EXPORT'), approve: admin || can(PAGE, 'APPROVE'),
    settings: admin || can('APPROVALS', 'VIEW'),
  }
  const reqId = Number(params.get('req')) || null      // a request window (from the bell / a mail / a list)
  const [waiting, setWaiting] = useState({})           // {VAR_ART: REQ_ID} waiting for approval
  const [waitN, setWaitN] = useState(0)                // requests waiting for my approval

  const setQ = useCallback((patch) => {
    setParams(p => {
      const n = new URLSearchParams(p)
      Object.entries(patch).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
      return n
    }, { replace: true })
  }, [setParams])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await szAVarArtAPI.list()
      setData(r.data?.data || null)
      approvalsAPI.rWaiting(MODULE).then(x => setWaiting(x.data?.data || {})).catch(() => setWaiting({}))
      if (acc.approve) approvalsAPI.rRequests(MODULE, { box: 'approve' }).then(x => setWaitN((x.data?.data || []).length)).catch(() => {})
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not load the Size A list')
    } finally {
      setLoading(false)
    }
  }, [])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { load() }, [load])
  const onSaved = useCallback(() => { load(); setReloadKey(x => x + 1) }, [load])

  const doExport = async () => {
    setExporting(true)
    try {
      saveBlob(await szAVarArtAPI.export(), 'size_a_var_art.xlsx')
    } catch {
      toast.error('Export failed')
    } finally {
      setExporting(false)
    }
  }
  const k = data?.kpis || {}
  const st = (s) => k.states?.[s] || { rows: 0, fnl_q: 0 }
  const ss = (s) => k.statuses?.[s] || { rows: 0, fnl_q: 0, stk: 0 }
  const today = data?.today || localToday()

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          <Maximize2 size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">Size A Articles <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">
              VAR_ARTs allocation treats as size <b>A</b> — each gets <b>100 % of its option's MBQ</b> while in effect
              (<span className="font-mono">{TABLE}</span>).
            </p>
          </div>
        </div>
        <div className="flex-1" />
        {data?.msa?.sequence_id != null && (
          <span className="self-center text-[11px] text-gray-500" title={`Read ${data.read_at} IST`}>
            MSA run #{data.msa.sequence_id}{data.msa.date ? ` · ${dmy(data.msa.date)}` : ''}
          </span>
        )}
        <button onClick={() => { load(); setReloadKey(x => x + 1) }} disabled={loading}
          className="flex items-center gap-1 px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
          {loading ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />} Refresh
        </button>
        {acc.export && (
          <button onClick={doExport} disabled={exporting || !data}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {exporting ? <Loader2 size={13} className="animate-spin" /> : <Download size={13} />} Export Excel
          </button>
        )}
      </div>

      {!data && loading && <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the list, the product master, the size plan and the MSA…</div>}

      {data && (
        <>
          <div className="flex flex-wrap gap-2">
            <Kpi label="On the list" value={fmt(k.rows)} sub={`${fmt(k.options)} options · ${fmt(k.majcats)} MAJ_CATs`}
              active={tab === 'list' && !state && !status} onClick={() => setQ({ tab: 'list', state: '', status: '' })}
              tip={`VAR_ARTs in ${TABLE}`} />
            {Object.entries(STATUS).map(([s, v]) => (
              <Kpi key={s} label={v.label} value={fmt(ss(s).rows)}
                sub={s === 'RESTOCKED' || s === 'STOCK_ENDED' ? `${fmt(ss(s).stk)} pcs in warehouse` : `${fmt(ss(s).fnl_q)} pcs free`}
                tone={s === 'RESTOCKED' && ss(s).rows ? 'text-amber-700' : v.tone}
                active={tab === 'list' && status === s} onClick={() => setQ({ tab: 'list', status: s, state: '' })} tip={data.statuses?.[s]} />
            ))}
          </div>
          <div className="flex flex-wrap gap-2">
            {Object.entries(STATE).map(([s, v]) => (
              <Kpi key={s} label={v.label} value={fmt(st(s).rows)} sub={`${fmt(st(s).fnl_q)} pcs free`} tone={v.tone}
                active={tab === 'list' && state === s} onClick={() => setQ({ tab: 'list', state: s, status: '' })} tip={data.states[s]} />
            ))}
          </div>
          <div className="flex items-start gap-1.5 text-[11px] text-gray-500">
            <Info size={12} className="mt-0.5 shrink-0" />
            <span>
              While <b>in effect</b> (From ≤ today ≤ To, not ended), allocation (Stage B) treats a listed VAR_ART as size A: it joins its option's A rows
              in one 100 % of the option MBQ (shared by MSA stock when there are several), in every MAJ_CAT; the option's other sizes keep their
              size plan (<span className="font-mono">Master_CONT_SZ</span> — PLAN CONT % shows what this size would get without the list).
              <b> Till stock end</b>: after each MSA run (and at the start of each allocation run) an entry whose warehouse stock (MSA STK_QTY) ran out
              ends; a restock never switches it back on — it shows as <b>Restocked</b> and someone reactivates it with Set period. MSA, Grid and
              Listing keep the article's own size.{!data.table_exists && <> The table is created on the first save.</>}
            </span>
          </div>

          <div className="flex gap-1 border-b border-gray-200">
            {TABS.map(t => (
              <button key={t.k} onClick={() => setQ({ tab: t.k })}
                className={`flex items-center gap-1 px-3 py-1.5 text-xs border-b-2 -mb-px ${tab === t.k ? 'border-indigo-600 text-indigo-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                <t.icon size={13} /> {t.label}
                {t.k === 'list' && <span className="ml-1 text-[10px] px-1 rounded bg-gray-100">{k.rows}</span>}
                {t.k === 'list' && ss('RESTOCKED').rows > 0 && <span className="ml-0.5 text-[10px] px-1 rounded bg-amber-100 text-amber-800" title="Restocked — reactivate?">{ss('RESTOCKED').rows}</span>}
                {t.k === 'approve' && waitN > 0 && <span className="ml-1 text-[10px] px-1 rounded bg-amber-100 text-amber-800">{waitN}</span>}
              </button>
            ))}
          </div>

          {tab === 'list' && (
            <ListTab data={data} acc={acc} today={today} status={status} setStatus={s => setQ({ status: s })}
              state={state} setState={s => setQ({ state: s })} onSaved={onSaved} waiting={waiting} openReq={id => setQ({ req: String(id) })} />
          )}
          {tab === 'history' && <HistoryTab reloadKey={reloadKey} />}
          {(tab === 'approve' || tab === 'mine') && (
            <RequestsTab module={MODULE} page={PAGE} prefsPrefix={PREFS} box={params.get('box') === 'all' ? 'all' : tab}
              openReq={id => setQ({ req: String(id) })} reloadKey={reloadKey} />
          )}
          {tab === 'levels' && (
            <WhoApproves load={() => approvalsAPI.rLevels(MODULE)} module={MODULE} scopeWord="kind of change" page={PAGE} prefsPrefix={PREFS}
              csvName="size_a_who_approves" canSettings={acc.settings}
              rightText={<>Approvers need the <b>Approve / return / reject</b> right on Size A Articles and a data scope over the request's MAJ_CATs; someone whose scope holds only some MAJ_CATs approves those, and their VAR_ARTs are written as soon as nothing more is needed for them.</>} />
          )}
          {reqId && (
            <RequestWindow module={MODULE} page={PAGE} prefsPrefix={PREFS} id={reqId} canApprove={acc.approve}
              onClose={() => setQ({ req: '' })} onChanged={onSaved} />
          )}
        </>
      )}
    </div>
  )
}
