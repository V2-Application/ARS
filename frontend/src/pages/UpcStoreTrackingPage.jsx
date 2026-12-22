/**
 * UpcStoreTrackingPage — store-opening lifecycle tracker.
 *
 * The dynamic replacement for the manual "STORE OPENING DATES *.xlsx" workbook.
 * You upload only ST_CD + proposed opening date + share date; identity is
 * joined live from the store master and metrics (MBQ / stock / SLOC-wise /
 * fill-rate) from ARS_GRID_MJ summed per store. Date & remark changes are tracked
 * as event history — counts, first/last, and delays are all derived.
 * See services/upc_store_track_service.py + manual/upc_tracking.md.
 */
import { useState, useEffect, useLayoutEffect, useCallback, useMemo, useRef } from 'react'
import { upcTrackAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import {
  RefreshCw, Upload, Plus, Download, Search, Trash2, Pencil, Eye,
  CalendarClock, AlertTriangle, CheckCircle2, X, Store, History, Clock, FileDown,
  Maximize2, BarChart3, Table as TableIcon, Columns, HelpCircle,
  Filter, ArrowLeftRight, ListChecks, RotateCcw, Minimize2, Scissors, Scale,
} from 'lucide-react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import ColumnFilterPopover, { passColumn, filterActive, exportCsv, countChoices, cascadeValues, matchGlobal } from '@/components/facons/ColumnFilter'
import { GhTable, Fig } from '@/components/reports/GhTable'
import DetailHover from '@/components/reports/DetailHover'
import { HoverTable } from '@/components/reports/HoverTable'
import { createPortal } from 'react-dom'
import {
  BarChart, Bar, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Cell, LabelList,
} from 'recharts'
import { C } from '@/theme/colors'
import { fmtDateTime, todayIst, istStamp } from '@/utils/istTime'

const fmtN = (n) => (n == null ? '—' : Number(n).toLocaleString('en-IN'))
// treat NaN-like junk from old uploads as empty
const cleanTxt = (s) => {
  if (s == null) return ''
  const t = String(s).trim()
  return ['nan','none','nat'].includes(t.toLowerCase()) ? '' : t
}
const fmtD = (iso) => {
  if (!iso) return '—'
  const d = new Date(iso)
  return `${String(d.getDate()).padStart(2,'0')} ${d.toLocaleString('en',{month:'short'})} ${String(d.getFullYear()).slice(2)}`
}
// date + time, for event timestamps (who/when audit)
const fmtDT = (iso) => fmtDateTime(iso, { seconds: false })
// opening month derived from the (latest budgeted) proposed date
const monthLabel = (iso) => {
  if (!iso) return '—'
  const d = new Date(iso)
  return `${d.toLocaleString('en',{month:'short'})} ${String(d.getFullYear()).slice(2)}`
}
const monthKey = (iso) => (iso ? iso.slice(0,7) : '')   // YYYY-MM for grouping/filter

// lifecycle status → label + pill tone
const STATUS_META = {
  ACTIVE:    { label: 'Active',        tone: 'info'  },
  OPENED:    { label: 'Opened',        tone: 'ok'    },
  HOLD:      { label: 'Hold',          tone: 'warn'  },
  CANCELLED: { label: 'Reject/Cancel', tone: 'error' },
}
const STATUS_ORDER = ['ACTIVE', 'OPENED', 'HOLD', 'CANCELLED']

// Store-master check: the three ways this tracker and the store master
// (Master_ALC_INPUT_ST_MASTER, ST_STATUS UPC = upcoming store) can disagree.
const RECON = {
  missing: { title: 'Not scheduled', sub: 'UPC in master, never uploaded here', tone: 'warn',
    what: 'These stores are marked UPC (upcoming) in the store master, but no schedule upload has ever included them, so this tracker has no row for them.',
    todo: 'If a store is due to open, add it to the next schedule upload. If it is no longer planned, or its date in the master is wrong, correct the store master.' },
  not_upc: { title: 'Active here, not UPC in master', sub: 'master says opened, or store not in master', tone: 'error',
    what: 'These stores are still Active / Hold in this tracker, but the store master no longer marks them UPC: it says OLD (already open), or the store code is not in the master.',
    todo: 'If the store has opened, change its status here to Opened with the opening date. Otherwise check the store master.' },
  stale: { title: 'Master still says UPC', sub: 'cancelled or opened here', tone: 'info',
    what: 'These stores are Cancelled or Opened in this tracker, but the store master still marks them UPC, so the grid and allocation still treat them as upcoming stores.',
    todo: 'Ask the store-master owner to update them: OLD if the store opened, or change / remove it if it was cancelled.' },
}

// ── day math for Bal Days (dispatch/opening) + replenishment-window column ──
const DAYMS = 86400000
const _msOf = (iso) => (iso ? Date.parse(String(iso).slice(0, 10)) : null)
const _diffDays = (a, b) => (a == null || b == null) ? null : Math.round((a - b) / DAYMS)
// dispatch date = opening (latest proposed) − lead days; replenishment window =
// days from each milestone (1st share / layout / display) to the dispatch date.
function calcDays(r, lead, todayMs) {
  const lp = _msOf(r.latest_proposed_dt)
  const dispatch = lp == null ? null : lp - lead * DAYMS
  return {
    _dispatchISO:    dispatch == null ? null : new Date(dispatch).toISOString().slice(0, 10),
    _balOpen:        _diffDays(lp, todayMs),        // days to opening
    _balDispatch:    _diffDays(dispatch, todayMs),  // days to last-dispatch date
    _replShare:      _diffDays(dispatch, _msOf(r.first_share_dt)),   // from 1st-ever share
    _replLatestShare:_diffDays(dispatch, _msOf(r.latest_share_dt)),  // from current date's share
    _replLayout:     _diffDays(dispatch, _msOf(r.layout_rec_dt)),
    _replDisplay:    _diffDays(dispatch, _msOf(r.first_disp_dt)),
    _dgap:           _diffDays(lp, _msOf(r.prev_proposed_dt)),  // latest − last-given proposed
  }
}
const _n = (v) => (v == null ? '' : v)

// formatted value per column for the "current view" CSV export
const _d = (iso) => (iso ? fmtD(iso) : '')
const VIEW_CSV = {
  st_cd:               r => r.st_cd,
  site_name:           r => r.site_name || '',
  rdc:                 r => `${r.rdc || ''} / ${r.hub || ''}`,
  first_share_dt:      r => _d(r.first_share_dt),
  first_proposed_dt:   r => _d(r.first_proposed_dt),
  latest_proposed_dt:  r => _d(r.latest_proposed_dt),
  chg_given:           r => `${r.date_change_count || 0}/${r.date_given_count || 0}`,
  total_delay_days:    r => r.total_delay_days ?? '',
  d_gap:               r => r._dgap ?? '',
  repl_days:           r => `${_n(r._replShare)}/${_n(r._replLatestShare)}/${_n(r._replLayout)}/${_n(r._replDisplay)}`,
  bal_days:            r => (r.actual_open_dt ? 'opened' : (r._balOpen == null ? '' : `${_n(r._balDispatch)}/${r._balOpen}`)),
  mbq_100:             r => r.mbq_100 ?? '',
  total_stock:         r => r.total_stock ?? '',
  fill_rate_pct:       r => (r.fill_rate_pct != null ? `${r.fill_rate_pct}%` : ''),
  short_q:             r => r.short_q ?? '',
  excess_q:            r => r.excess_q ?? '',
  stock_bu:            r => r.stock_bu ?? '',
  fr_bu_pct:           r => (r.fr_bu_pct != null ? `${r.fr_bu_pct}%` : ''),
  layout_generated:    r => (r.layout_generated ? `Yes${r.layout_rec_dt ? ' ' + fmtD(r.layout_rec_dt) : ''}` : 'No'),
  display_generated:   r => (r.display_generated ? `Yes${r.first_disp_dt ? ' ' + fmtD(r.first_disp_dt) : ''}` : 'No'),
  last_remarks:        r => (r.last_remarks || '').replace(/^(nan|none|nat)$/i, ''),
  remarks_change_count:r => r.remarks_change_count || 0,
  status_priority:     r => (r.status_priority ?? ''),
  status:              r => (STATUS_META[r.status || 'ACTIVE']?.label || r.status || ''),
}
// value a column FILTER matches on — what the cell shows, except Layout/Display
// which filter as plain Yes/No (their dates would split every store apart)
const filterText = (key, r) =>
  key === 'layout_generated' ? (r.layout_generated ? 'Yes' : 'No')
  : key === 'display_generated' ? (r.display_generated ? 'Yes' : 'No')
  : String(VIEW_CSV[key] ? VIEW_CSV[key](r) ?? '' : '')

// Column widths: unset = fits its content; these two start narrow (long text)
const DEFAULT_W = { site_name: 130, last_remarks: 170 }
// Table text size (per user): cell font px, header font px, cell padding
const TEXT_SIZES = {
  S: { fs: 10,   hfs: 9,  pad: '3px 5px', hpad: '5px 5px' },
  M: { fs: 11,   hfs: 9.5, pad: '4px 7px', hpad: '6px 7px' },
  L: { fs: 12.5, hfs: 10.5, pad: '6px 9px', hpad: '8px 9px' },
}
const MAX_FIT_W = 600
// Safely turn any axios error into a STRING. FastAPI 422s return `detail` as an
// array of objects; passing that straight to toast() renders an object as a
// React child and crashes react-hot-toast (blanking the whole app).
const errMsg = (e, fallback = 'Something went wrong') => {
  const d = e?.response?.data?.detail
  if (typeof d === 'string') return d
  if (Array.isArray(d)) return d.map(x => x?.msg || x?.detail || JSON.stringify(x)).join('; ')
  if (d && typeof d === 'object') return d.msg || JSON.stringify(d)
  return e?.response?.data?.message || e?.message || fallback
}

const dl = (blob, name) => {
  const url = URL.createObjectURL(blob); const a = document.createElement('a')
  a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url)
}

const Btn = ({ icon:Icon, label, onClick, disabled, tone='primary', small, title }) => {
  const t = {
    primary: { bg:C.primary, fg:'#fff', bd:C.primary },
    ghost:   { bg:C.cardBg, fg:C.textSub, bd:C.cardBorder },
    green:   { bg:C.green, fg:'#fff', bd:C.green },
    danger:  { bg:C.cardBg, fg:C.red, bd:C.redBd },
  }[tone]
  return (
    <button onClick={onClick} disabled={disabled} title={title} style={{
      display:'inline-flex', alignItems:'center', gap:6, cursor:disabled?'not-allowed':'pointer',
      padding: small?'4px 8px':'7px 12px', fontSize:small?12:13, fontWeight:600,
      borderRadius:6, border:`1px solid ${t.bd}`, background:t.bg, color:t.fg, opacity:disabled?0.55:1,
    }}>{Icon && <Icon size={small?12:14}/>}{label}</button>
  )
}

const TONES = {
  ok:{ bg:C.greenBg, fg:C.green, bd:C.greenBd }, error:{ bg:C.redBg, fg:C.red, bd:C.redBd },
  warn:{ bg:C.amberBg, fg:C.amber, bd:C.amberBd }, info:{ bg:C.blueBg, fg:C.blue, bd:C.blueBd },
  idle:{ bg:C.grayBg, fg:C.textMuted, bd:C.grayBd },
}
const Pill = ({ children, tone='idle' }) => {
  const t = TONES[tone] || TONES.idle
  return <span style={{ fontSize:11, fontWeight:700, padding:'2px 7px', borderRadius:20,
    background:t.bg, color:t.fg, border:`1px solid ${t.bd}`, whiteSpace:'nowrap' }}>{children}</span>
}

const Tile = ({ label, value, sub, tone }) => (
  <div style={{ flex:1, minWidth:150, background:C.cardBg, border:`1px solid ${C.cardBorder}`,
    borderRadius:10, padding:'12px 14px' }}>
    <div style={{ fontSize:11, fontWeight:700, color:C.textMuted, textTransform:'uppercase', letterSpacing:0.4 }}>{label}</div>
    <div style={{ fontSize:24, fontWeight:800, color:tone||C.text, marginTop:2 }}>{value}</div>
    {sub && <div style={{ fontSize:11, color:C.textMuted, marginTop:1 }}>{sub}</div>}
  </div>
)

const Panel = ({ title, children, right }) => (
  <div style={{ background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:10, padding:14, flex:1, minWidth:320 }}>
    <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:8 }}>
      <div style={{ fontSize:13, fontWeight:700, color:C.text }}>{title}</div>{right}
    </div>
    {children}
  </div>
)

const MiniBtn = ({ icon:Icon, title, onClick }) => (
  <button title={title} onClick={onClick} style={{ border:`1px solid ${C.cardBorder}`, background:C.cardBg,
    borderRadius:5, padding:'3px 5px', cursor:'pointer', display:'inline-flex' }}>
    <Icon size={13} color={C.textSub} />
  </button>
)

// Reusable chart card: chart⇄table toggle, CSV export, zoom, (chart stays clickable
// via the caller's renderChart). `data`/`columns` drive both the table and CSV.
function ChartCard({ title, data = [], columns = [], csvName = 'chart', renderChart, hint }) {
  const canExport = useCanExport()
  const [mode, setMode] = useState('chart')
  const [zoom, setZoom] = useState(false)
  const cell = (c, r) => (c.fmt ? c.fmt(r[c.key], r) : (r[c.key] ?? '—'))
  const exportCsv = () => {
    const head = columns.map(c => `"${c.label}"`).join(',')
    const body = data.map(r => columns.map(c => `"${String(cell(c, r) ?? '').replace(/"/g, '""')}"`).join(',')).join('\n')
    dl(new Blob(['﻿' + head + '\n' + body], { type: 'text/csv;charset=utf-8' }), csvName + '.csv')
  }
  const ChartAt = ({ h }) => <div style={{ height:h }}><ResponsiveContainer width="100%" height="100%">{renderChart()}</ResponsiveContainer></div>
  const TableView = ({ max }) => (
    <div style={{ overflow:'auto', maxHeight:max }}>
      <table style={{ width:'100%', borderCollapse:'collapse', fontSize:12 }}>
        <thead><tr>{columns.map(c => <th key={c.key} style={{ padding:'6px 8px', textAlign:'left', color:C.textSub,
          position:'sticky', top:0, background:C.headerBg, whiteSpace:'nowrap' }}>{c.label}</th>)}</tr></thead>
        <tbody>{data.length ? data.map((r,i) => (
          <tr key={i} style={{ borderTop:`1px solid ${C.cardBorder}` }}>
            {columns.map(c => <td key={c.key} style={{ padding:'5px 8px', color:C.textSub, whiteSpace:'nowrap' }}>{cell(c, r)}</td>)}
          </tr>)) : <tr><td colSpan={columns.length} style={{ padding:16, textAlign:'center', color:C.textMuted }}>No data</td></tr>}
        </tbody>
      </table>
    </div>
  )
  const toolbar = (
    <div style={{ display:'flex', gap:4 }}>
      <MiniBtn icon={mode==='chart'?TableIcon:BarChart3} title={mode==='chart'?'Table view':'Chart view'} onClick={()=>setMode(m=>m==='chart'?'table':'chart')} />
      {canExport && <MiniBtn icon={Download} title="Export CSV" onClick={exportCsv} />}
      <MiniBtn icon={Maximize2} title="Zoom" onClick={()=>setZoom(true)} />
    </div>
  )
  return (
    <Panel title={title} right={toolbar}>
      {hint && <div style={{ fontSize:10, color:C.textMuted, marginTop:-4, marginBottom:4 }}>{hint}</div>}
      {mode==='chart' ? <ChartAt h={200} /> : <TableView max={220} />}
      {zoom && (
        <Overlay onClose={()=>setZoom(false)}>
          <div style={{ width:'90vw', maxWidth:1100, maxHeight:'90vh', overflow:'auto', background:C.cardBg,
            borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
            <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:10 }}>
              <div style={{ fontSize:16, fontWeight:800, color:C.text }}>{title}</div>
              <div style={{ display:'flex', gap:6 }}>{toolbar}<MiniBtn icon={X} title="Close" onClick={()=>setZoom(false)} /></div>
            </div>
            {mode==='chart' ? <ChartAt h={460} /> : <TableView max={'70vh'} />}
          </div>
        </Overlay>
      )}
    </Panel>
  )
}

const Field = ({ label, children }) => (
  <label style={{ display:'block', marginBottom:10 }}>
    <div style={{ fontSize:11, fontWeight:700, color:C.textMuted, marginBottom:3 }}>{label}</div>
    {children}
  </label>
)

// per-store proposed-opening-date trend (used in the detail drawer + Store popover)
function StoreDateChart({ history, height = 200 }) {
  const pts = (history || []).filter(h => h.proposed_opening_dt)
    .map(h => ({ x: h.share_dt || (h.changed_at ? istStamp(h.changed_at).slice(0,10) : ''), proposed: Date.parse(h.proposed_opening_dt) }))
  if (pts.length < 2) return <div style={{ fontSize:12, color:C.textMuted, padding:'8px 0' }}>Not enough date history to chart (need ≥2 points).</div>
  return (
    <div>
      <div style={{ height }}>
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={pts} margin={{ top:6, right:12, left:-6, bottom:0 }}>
            <CartesianGrid strokeDasharray="3 3" stroke={C.cardBorder} />
            <XAxis dataKey="x" tickFormatter={fmtD} tick={{ fontSize:10, fill:C.textMuted }} />
            <YAxis domain={['dataMin','dataMax']} tickFormatter={ms=>fmtD(new Date(ms).toISOString())} tick={{ fontSize:10, fill:C.textMuted }} width={64} />
            <Tooltip labelFormatter={fmtD} formatter={ms=>[fmtD(new Date(ms).toISOString()),'Proposed open']} />
            <Line type="monotone" dataKey="proposed" stroke={C.primary} strokeWidth={2} dot={{ r:3 }} activeDot={{ r:5 }} />
          </LineChart>
        </ResponsiveContainer>
      </div>
      <div style={{ fontSize:10, color:C.textMuted, textAlign:'center' }}>Proposed opening date over time (shared date on X)</div>
    </div>
  )
}

// ── On-page Help: abbreviations + per-column meaning & formula ──────────────────
function HelpModal({ onClose, leadDays = 10, segments = ['APP','GM'] }) {
  const segTxt = (segments && segments.length ? segments.join('+') : 'APP+GM')
  const ABBR = [
    ['ST_CD', 'Store code'], ['RDC', 'Regional distribution centre'], ['Hub', 'Feeding hub / warehouse'],
    ['Bgt', 'Budgeted (opening date)'], ['Chg', 'Number of times changed'], ['Given', 'Times a date was shared/given'],
    ['Repl', 'Replenishment'], ['Bal', 'Balance (days remaining)'], ['MBQ', 'Minimum base quantity (target stock)'],
    ['Stk', 'Stock'], ['FR%', 'Fill rate % = stock ÷ MBQ × 100'], ['SLOC', 'Storage location (stock bucket)'],
    ['SEG', 'Segment (APP=apparel, GM=general merch, …)'], ['R.Chg', 'Remark change count'],
    ['Dispatch date', `Opening date − lead days (currently ${leadDays}) = last date to ship`],
  ]
  const COLS = [
    ['Store', 'Store code (ST_CD). Click it to open that store\'s date-change chart.'],
    ['Name', 'Site name — from the store master.'],
    ['RDC / Hub', 'RDC and feeding hub — from the store master.'],
    ['1st Shared', 'First date the opening date was ever shared (first share date).'],
    ['1st Date', 'First proposed opening date ever given.'],
    ['Latest Bgt', 'Current (latest) budgeted opening date.'],
    ['Chg / Given', 'changes / times-given. Given = how many times an opening date was shared; Chg = how many of those actually changed the date. (First date is the baseline, not a change.)'],
    ['Delay', 'Total slippage = Latest Bgt − 1st Date (days the date has moved since first given).'],
    ['D.GAP', 'Most-recent shift = Latest Bgt − previous given date (the value before the last change). +N = pushed later, −N = pulled earlier, — = never changed. (Delay is the total since day one; D.GAP is just the last move.)'],
    ['Repl Days', `Days available for replenishment, counted up to the DISPATCH date (opening − ${leadDays}d), from each milestone → a/b/c/d = (dispatch − 1st-shared) / (dispatch − latest-shared) / (dispatch − layout-received) / (dispatch − display-shared). "—" if that milestone date is missing.`],
    ['Bal Days', `dispatch / opening. opening = Latest Bgt − today; dispatch = (Latest Bgt − ${leadDays}d) − today. Positive = days left, negative (red) = overdue. "opened" once an actual open date is set.`],
    ['MBQ 100%', `Store target stock = SUM(MBQ) over the selected segments (${segTxt}) from the grid (ARS_GRID_MJ), category SEG from VW_MASTER_PRODUCT.`],
    ['Total Stk', 'Store stock = SUM(STK_TTL) over the selected segments. Click the value to see the SLOC-wise breakdown.'],
    ['FR%', 'Fill rate = Total Stk ÷ MBQ 100% × 100 for the whole store. Green 80–150%, amber <80%, red >150%. Excess in one category can hide a shortage in another — see FR BU%.'],
    ['Short', 'Worked out per MAJ_CAT, then added up: Σ (MBQ − stock) over the categories where stock is below MBQ. Hover for the categories most short.'],
    ['Excess', 'Per MAJ_CAT, added up: Σ (stock − MBQ) over the categories where stock is above MBQ — including categories with MBQ 0. Hover for the categories most in excess.'],
    ['Stk BU', 'Stock that counts toward MBQ: Σ MIN(stock, MBQ) per MAJ_CAT — excess stock left out. Stk BU + Excess = Total Stk; Stk BU + Short = MBQ.'],
    ['FR BU%', 'Actual fill rate = Stk BU ÷ MBQ × 100 (never above 100%). Green ≥80%, amber 50–80%, red <50%.'],
    ['Layout', 'Layout generated ✓/✕ + received date. Click to edit (ticking auto-fills today).'],
    ['Display', 'Display shared ✓/✕ + 1st-display date. Click to edit.'],
    ['Last Remark', 'Most recent remark. Click to add/edit (recorded in history only if it changes).'],
    ['R.Chg', 'How many times the remark has changed.'],
    ['Priority', 'Store priority (number). Synced with the store master MANUAL_ST_PRIORITY — editing here updates the master too. Type directly in the cell.'],
    ['Status', 'Lifecycle: Active (default) / Opened / Hold / Reject-Cancel. Change inline; Opened asks for the actual open date. Each upload is the full schedule — a date given → ACTIVE (reactivates); a blank date → CANCELLED; any Active store NOT in the upload → auto-CANCELLED (opened stores kept).'],
  ]
  const th = { textAlign:'left', padding:'6px 10px', fontSize:11, fontWeight:800, color:C.textSub, position:'sticky', top:0, background:C.headerBg }
  const td = { padding:'6px 10px', fontSize:12.5, color:C.textSub, borderTop:`1px solid ${C.cardBorder}`, verticalAlign:'top' }
  return (
    <Overlay onClose={onClose}>
      <div style={{ width:760, maxWidth:'95vw', maxHeight:'90vh', overflow:'auto', background:C.cardBg,
        borderRadius:12, padding:20, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
        <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:6 }}>
          <div style={{ fontSize:17, fontWeight:800, color:C.text }}>UPC Store Tracking — Help</div>
          <button onClick={onClose} style={{ background:'none', border:'none', cursor:'pointer' }}><X size={18} color={C.textMuted}/></button>
        </div>
        <div style={{ fontSize:12, color:C.textMuted, marginBottom:14 }}>
          Dates & counts come from what you upload/edit; MBQ / stock / FR% are live from the grid for the selected
          segments; dispatch = opening − <b>{leadDays}</b> days (set “Dispatch lead” in the header).
        </div>

        <div style={{ fontSize:13, fontWeight:800, color:C.text, margin:'6px 0' }}>Abbreviations</div>
        <table style={{ width:'100%', borderCollapse:'collapse', marginBottom:16 }}>
          <thead><tr><th style={{...th, width:130}}>Term</th><th style={th}>Meaning</th></tr></thead>
          <tbody>{ABBR.map(([a,m])=>(
            <tr key={a}><td style={{...td, fontWeight:700, color:C.text, whiteSpace:'nowrap'}}>{a}</td><td style={td}>{m}</td></tr>
          ))}</tbody>
        </table>

        <div style={{ fontSize:13, fontWeight:800, color:C.text, margin:'6px 0' }}>Columns — meaning & formula</div>
        <table style={{ width:'100%', borderCollapse:'collapse' }}>
          <thead><tr><th style={{...th, width:110}}>Column</th><th style={th}>How it works</th></tr></thead>
          <tbody>{COLS.map(([c,d])=>(
            <tr key={c}><td style={{...td, fontWeight:700, color:C.text, whiteSpace:'nowrap'}}>{c}</td><td style={td}>{d}</td></tr>
          ))}</tbody>
        </table>

        <div style={{ fontSize:12.5, fontWeight:800, color:C.text, margin:'14px 0 4px' }}>Hover previews</div>
        <div style={{ fontSize:12, color:C.textSub }}>
          Hover any metric cell — <b>Chg/Given, Delay, D.GAP, Repl Days, Bal Days</b> — to see its formula worked out
          with this store's own numbers. Hover the <b>Store</b> code for its date-change chart + history, <b>Total Stk</b>
          for the SLOC-wise split, and <b>Last Remark</b> for the full text.
        </div>
        <div style={{ fontSize:11, color:C.textMuted, marginTop:12 }}>
          Tip: click a column name to sort; hover a header for its funnel icon to filter (pick values or type a,b,c;
          = includes / ≠ excludes). “A A A” sets the table text size.
          “Columns” hides/shows columns; drag a header's right edge to resize, double-click it (or “Auto-fit”) to fit the
          content — your columns and widths are saved for your login. Hover the eye for a history preview, click it for the
          full history. “Bulk Update” sets layout / display / remarks for many stores from one sheet. Set “Dispatch lead” and the “MBQ/Stock segments” in the header.
          Export All = full data (Excel); Export View = the on-screen report (CSV).
        </div>
      </div>
    </Overlay>
  )
}

const inputStyle = { width:'100%', padding:'7px 9px', fontSize:13, borderRadius:6,
  border:`1px solid ${C.inputBorder||C.inputBd}`, background:C.inputBg, color:C.text, boxSizing:'border-box' }

const UPC_PAGE = 'PAGE_UPC_TRACKING'   // Settings → Roles › Reports › UPC Store Tracking
const NO_EDIT = 'Needs Edit on UPC Store Tracking (Settings → Roles)'
// every Excel / CSV download on the page (Export All / View, chart and table CSVs, Excess Control files)
const useCanExport = () => { const can = useAuthStore(s => s.can); return can(UPC_PAGE, 'EXPORT') }

const BLANK = {
  st_cd:'', proposed_opening_dt:'', share_dt:'', remarks:'',
  layout_generated:false, layout_rec_dt:'', display_generated:false, first_disp_dt:'', actual_open_dt:'',
  status:'ACTIVE', status_priority:'',
}

export default function UpcStoreTrackingPage() {
  // backend upc_store_track.py checks the same actions
  const can = useAuthStore(s => s.can)
  const acc = {
    create: can(UPC_PAGE, 'CREATE'), edit: can(UPC_PAGE, 'EDIT'), del: can(UPC_PAGE, 'DELETE'),
    upload: can(UPC_PAGE, 'UPLOAD'), export: can(UPC_PAGE, 'EXPORT'),
  }
  const [rows, setRows]       = useState([])
  const [chart, setChart]     = useState(null)
  const [loading, setLoading] = useState(false)
  const [q, setQ]             = useState('')
  const [onlyDelayed, setOnlyDelayed] = useState(false)
  const [statusFilter, setStatusFilter] = useState('ACTIVE')   // default view: Active only
  const [monthFilter, setMonthFilter]   = useState('ALL')
  const [edit, setEdit]       = useState(null)     // form object for add/edit
  const [detail, setDetail]   = useState(null)     // store detail (with history)
  const [sort, setSort]       = useState({ key: null, dir: 'asc' })
  const [remarkEdit, setRemarkEdit] = useState(null)   // { st_cd, value }
  const [layoutEdit, setLayoutEdit] = useState(null)   // { st_cd, layout_generated, layout_rec_dt }
  const [displayEdit, setDisplayEdit] = useState(null) // { st_cd, display_generated, first_disp_dt }
  const [openedPrompt, setOpenedPrompt] = useState(null) // { st_cd, actual_open_dt } — asks open date
  const [stockView, setStockView] = useState(null)       // { st_cd, sloc, total } — SLOC popover
  const SEG_OPTIONS = ['APP','GM','MKT','ACC','NT','FAB','NA']
  // ?gap=<store>&gtab=…&segs=…&seg=…: back from MSA vs Alloc Review → reopen that store's MAJ_CAT popup
  const [sp, setSp] = useSearchParams()
  const backGap = useRef(sp.get('gap') ? {
    st: sp.get('gap').toUpperCase(), tab: ['all', 'excess', 'short'].includes(sp.get('gtab')) ? sp.get('gtab') : 'all',
    filters: Object.fromEntries(GAP_HIER.map(([k]) => [k, sp.get(k) || ''])),
  } : null)
  // ?rep=1&rtab=…&rview=…&rscope=…: back from MSA vs Alloc Review → reopen the Short / Excess report
  const backRep = useRef(sp.get('rep') ? {
    tab: ['all', 'excess', 'short'].includes(sp.get('rtab')) ? sp.get('rtab') : 'all',
    view: ['rows', 'stores', 'mj'].includes(sp.get('rview')) ? sp.get('rview') : 'rows',
    scope: sp.get('rscope') === 'open' ? 'open' : 'view',
    hier: Object.fromEntries(GAP_HIER.map(([k]) => [k, sp.get(k) || ''])),
  } : null)
  const [report, setReport] = useState(null)        // Short / Excess report open: { tab, view, scope, hier }
  const [segments, setSegments] = useState(() => {                // MBQ/stock scope (SEG); default APP+GM
    const s = (sp.get('segs') || '').split(',').filter(x => SEG_OPTIONS.includes(x))
    return s.length ? s : ['APP','GM']
  })
  const [balBucket, setBalBucket] = useState(null)   // chart drill: balance-days bucket
  const [changeDrill, setChangeDrill] = useState(null) // chart drill: {date, set:Set<st_cd>} from date-changes
  const [dateChartView, setDateChartView] = useState(null) // { store } — per-store date-history popover
  // ── per-user table layout: hidden columns + widths, saved to the server per
  // username (so it follows the user to any PC); localStorage is only a cache.
  const username = useAuthStore(s => s.user?.username) || ''
  const prefsKey = `upc_prefs:${username}`
  const [hiddenCols, setHiddenCols] = useState(() => {
    try { return new Set(JSON.parse(localStorage.getItem('upc_hidden_cols') || '[]')) } catch { return new Set() }
  })
  const [colW, setColW] = useState({})            // { colKey: px } — unset = DEFAULT_W / fit content
  const [textSize, setTextSize] = useState('S')     // S / M / L — see TEXT_SIZES
  const ts = TEXT_SIZES[textSize] || TEXT_SIZES.S
  const [colOrder, setColOrder] = useState([])     // the user's column sequence ([] = default)
  const [showCharts, setShowCharts] = useState(false) // charts collapsed by default (more room for the table)
  // popup tables' old server-saved layouts ({ id: { hidden, widths, order } }) — kept as they were saved;
  // the popups are GhTable now and keep their layout in this browser (upcTracking.table.<id>)
  const [tablePrefs, setTablePrefs] = useState({})
  const [dragCol, setDragCol] = useState(null)     // { from, over } while a header is being dragged
  const prefsJson = (hidden, widths, font, order, charts, tables) =>
    JSON.stringify({ hidden: [...hidden].sort(), widths: widths || {}, font, order: order || [], charts: !!charts, tables: tables || {} })
  const [prefsReady, setPrefsReady] = useState(false)
  const savedPrefs = useRef('')
  const [colMenu, setColMenu] = useState(false)
  const [colq, setColq] = useState({})             // per-column filters { key: {sel,q,mode} }
  const [popFilter, setPopFilter] = useState(null) // { key, x, y } — open filter popover
  const [measuring, setMeasuring] = useState(null) // column keys being auto-fitted
  const tableRef = useRef()
  const [bulkOpen, setBulkOpen] = useState(false)
  const histCache = useRef(new Map())               // st_cd → history (hover preview)
  const gapCache = useRef(new Map())                // st_cd|segments → MJ-wise short / excess
  const [gapModal, setGapModal] = useState(null)    // row whose Short / Excess was clicked
  const [excessScope, setExcessScope] = useState(null) // 'ALL' | st_cd — Excess control open
  const hoverTimer = useRef(null)
  const [helpOpen, setHelpOpen] = useState(false)
  const [compare, setCompare] = useState(null)       // reconcile vs master { missing, extra, ... }
  const [compareModal, setCompareModal] = useState(null)  // 'missing' | 'extra' | null
  const [hoverCard, setHoverCard] = useState(null)   // { kind:'remark'|'stock', r, x, y } — hover preview
  const showHover = (kind, r, e) => setHoverCard({ kind, r, x: e.clientX, y: e.clientY })
  // Place the hover card from its REAL size (content varies — e.g. 16 SLOC rows,
  // or history arriving later): beside the cursor, flipped above / to the left
  // when it would run off screen, never outside the window. Runs before paint.
  const hoverRef = useRef()
  useLayoutEffect(() => {
    const el = hoverRef.current
    if (!el || !hoverCard) return
    const { width: w, height: h } = el.getBoundingClientRect()
    const pad = 8, gap = 14, W = window.innerWidth, H = window.innerHeight
    const { x, y, kind } = hoverCard
    let left = kind === 'history' ? x - gap - w : x + gap          // the eye sits at the right edge
    if (left + w > W - pad) left = x - gap - w
    if (left < pad) left = Math.min(x + gap, W - pad - w)
    let top = kind === 'history' ? y - 40 : y + gap
    if (top + h > H - pad) top = y - gap - h                        // flip above the cursor
    top = Math.max(pad, Math.min(top, H - pad - h))
    el.style.left = `${Math.max(pad, left)}px`
    el.style.top = `${top}px`
  })
  const [leadDays, setLeadDays] = useState(() => {
    const v = parseInt(localStorage.getItem('upc_lead_days'), 10); return Number.isFinite(v) ? v : 10
  })
  const setLead = (v) => { const n = Math.max(0, parseInt(v, 10) || 0); setLeadDays(n); try { localStorage.setItem('upc_lead_days', String(n)) } catch {} }
  const todayMs = useMemo(() => Date.parse(todayIst()), [])
  const toggleCol = (key) => setHiddenCols(cur => {
    const n = new Set(cur); n.has(key) ? n.delete(key) : n.add(key)
    return n
  })
  const fileRef = useRef()

  // load this user's layout: cached copy first (instant), then the server copy
  useEffect(() => {
    if (!username) return
    let alive = true
    const apply = (p) => {
      if (Array.isArray(p?.hidden)) setHiddenCols(new Set(p.hidden))
      setColW(p?.widths && typeof p.widths === 'object' ? p.widths : {})
      setTextSize(TEXT_SIZES[p?.font] ? p.font : 'S')
      setColOrder(Array.isArray(p?.order) ? p.order : [])
      setShowCharts(!!p?.charts)
      setTablePrefs(p?.tables && typeof p.tables === 'object' ? p.tables : {})
    }
    try { const c = JSON.parse(localStorage.getItem(prefsKey) || 'null'); if (c) apply(c) } catch {}
    upcTrackAPI.prefs()
      .then(res => {
        const p = res.data?.data
        if (!alive) return
        if (p?.saved) { apply(p); savedPrefs.current = prefsJson(p.hidden, p.widths, TEXT_SIZES[p.font] ? p.font : 'S', p.order, p.charts, p.tables) }
        else savedPrefs.current = prefsJson([], {}, 'S', [], false, {})   // untouched default — nothing to save
      })
      .catch(() => {})
      .finally(() => { if (alive) setPrefsReady(true) })
    return () => { alive = false }
  }, [username, prefsKey])

  // save on change (debounced) — only once the user's own prefs have loaded
  useEffect(() => {
    if (!prefsReady || !username) return
    const json = prefsJson(hiddenCols, colW, textSize, colOrder, showCharts, tablePrefs)
    try { localStorage.setItem(prefsKey, json) } catch {}
    if (json === savedPrefs.current) return
    const t = setTimeout(() => {
      upcTrackAPI.savePrefs(JSON.parse(json)).then(() => { savedPrefs.current = json }).catch(() => {})
    }, 700)
    return () => clearTimeout(t)
  }, [hiddenCols, colW, textSize, colOrder, showCharts, tablePrefs, prefsReady, username, prefsKey])

  const effW = (key) => colW[key] ?? DEFAULT_W[key]
  // Auto-fit: render the chosen columns at their natural (max-content) width for
  // one layout pass, read the widest cell, store it as that column's width.
  const autoFit = (keys) => setMeasuring(keys)
  useLayoutEffect(() => {
    if (!measuring) return
    const next = { ...colW }
    measuring.forEach(k => {
      let mx = 0
      tableRef.current?.querySelectorAll(`[data-colbox="${k}"]`).forEach(el => {
        mx = Math.max(mx, el.getBoundingClientRect().width)
      })
      if (mx) next[k] = Math.min(MAX_FIT_W, Math.ceil(mx) + 2)
    })
    setMeasuring(null)
    setColW(next)
  }, [measuring]) // eslint-disable-line react-hooks/exhaustive-deps

  // A total wider than its (saved) column width would be cut off — widen just
  // those columns to fit. Converges: after the fit nothing overflows.
  const totalsRowRef = useRef()
  useLayoutEffect(() => {
    if (measuring || !totalsRowRef.current) return
    const over = [...totalsRowRef.current.querySelectorAll('[data-colbox]')]
      .filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.dataset.colbox)
    if (over.length) setMeasuring(over)
  })

  // drag the right edge of a header to resize; double-click it to auto-fit
  const startResize = (key, e) => {
    e.preventDefault(); e.stopPropagation()
    const box = e.currentTarget.parentElement.querySelector(`[data-colbox="${key}"]`)
    const x0 = e.clientX, w0 = box ? box.getBoundingClientRect().width : (effW(key) || 80)
    const move = (ev) => setColW(cur => ({ ...cur, [key]: Math.max(36, Math.round(w0 + ev.clientX - x0)) }))
    const up = () => { window.removeEventListener('mousemove', move); window.removeEventListener('mouseup', up); document.body.style.cursor = '' }
    document.body.style.cursor = 'col-resize'
    window.addEventListener('mousemove', move); window.addEventListener('mouseup', up)
  }
  // the wrapper every header/cell renders in — fixes the width, or measures it
  const boxStyle = (key) => {
    if (measuring?.includes(key)) return { width: 'max-content', whiteSpace: 'nowrap' }
    const w = effW(key)
    return w ? { width: w, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } : { whiteSpace: 'nowrap' }
  }

  const toggleSort = (key) => setSort(s =>
    s.key === key ? { key, dir: s.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: 'asc' })

  const load = useCallback(async () => {
    setLoading(true)
    histCache.current.clear()
    gapCache.current.clear()
    try {
      const [l, c, cmp] = await Promise.all([upcTrackAPI.list(segments), upcTrackAPI.charts(segments), upcTrackAPI.compare()])
      setRows(l.data?.data?.items || [])
      setChart(c.data?.data || null)
      setCompare(cmp.data?.data || null)
    } catch (e) { toast.error(errMsg(e, 'Load failed')) }
    finally { setLoading(false) }
  }, [segments])
  useEffect(() => { load() }, [load])

  // balance-days bucket for a row (mirrors the backend chart buckets)
  const rowBucket = (r) =>
    r.actual_open_dt ? 'opened'
    : r.bal_days==null ? 'no_date'
    : r.bal_days<0 ? 'delayed'
    : r.bal_days<=7 ? '0-7'
    : r.bal_days<=30 ? '8-30' : '30+'

  // one row-matcher used for both the table and the cascading option lists.
  // `skip` lets a filter's OWN dropdown ignore itself when computing its options.
  const matchRow = useCallback((r, skip) => {
    const s = q.trim().toLowerCase()
    return (skip==='delayed' || !onlyDelayed || r.delayed) &&
      (skip==='status' || statusFilter === 'ALL' || (r.status || 'ACTIVE') === statusFilter) &&
      (skip==='month'  || monthFilter === 'ALL'  || monthKey(r.latest_proposed_dt) === monthFilter) &&
      (!balBucket || rowBucket(r) === balBucket) &&
      (!changeDrill || changeDrill.set.has(r.st_cd)) &&
      (skip==='q' || !s || `${r.st_cd} ${r.site_name||''} ${r.rdc||''} ${r.hub||''}`.toLowerCase().includes(s))
  }, [q, onlyDelayed, statusFilter, monthFilter, balBucket, changeDrill])

  // rows enriched with dispatch/opening balance + replenishment-window days
  const enriched = useMemo(() => rows.map(r => ({ ...r, ...calcDays(r, leadDays, todayMs) })),
    [rows, leadDays, todayMs])

  // back from MSA vs Alloc Review: reopen the report / MAJ_CAT popup it was opened from, then tidy the URL
  useEffect(() => {
    const b = backGap.current, br = backRep.current
    if ((!b && !br) || !enriched.length) return
    backGap.current = null
    backRep.current = null
    if (br) setReport(br)
    const r = b && enriched.find(x => x.st_cd === b.st)
    if (r) setGapModal({ r, tab: b.tab, filters: b.filters })
    setSp({}, { replace: true })
  }, [enriched]) // eslint-disable-line react-hooks/exhaustive-deps

  // per-column filters (Excel-style); `skip` = the column whose own popover is open
  const passCols = useCallback((r, skip) =>
    Object.entries(colq).every(([k, f]) => k === skip || passColumn(f, filterText(k, r))), [colq])
  const filtered = useMemo(() => enriched.filter(r => matchRow(r) && passCols(r)), [enriched, matchRow, passCols])
  const colFilterCount = Object.values(colq).filter(filterActive).length

  // Totals of the rows on screen (every filter applied) — pinned under the header.
  // FR% / FR BU% are ratios of the sums over stores that have an MBQ.
  const totals = useMemo(() => {
    const rs = filtered
    const sum = (k, list = rs) => list.reduce((a, r) => a + (Number(r[k]) || 0), 0)
    const withMbq = rs.filter(r => r.mbq_100)
    const mbq = sum('mbq_100', withMbq)
    const delays = rs.map(r => r.total_delay_days).filter(v => v != null)
    return {
      n: rs.length, noMbq: rs.length - withMbq.length,
      mbq: sum('mbq_100'), stock: sum('total_stock'), short: sum('short_q'), excess: sum('excess_q'), bu: sum('stock_bu'),
      fr: mbq ? sum('total_stock', withMbq) / mbq * 100 : null,
      frBu: mbq ? sum('stock_bu', withMbq) / mbq * 100 : null,
      avgDelay: delays.length ? Math.round(delays.reduce((a, b) => a + b, 0) / delays.length) : null,
      chg: sum('date_change_count'), given: sum('date_given_count'), rchg: sum('remarks_change_count'),
      layout: rs.filter(r => r.layout_generated).length, display: rs.filter(r => r.display_generated).length,
      overdue: rs.filter(r => !r.actual_open_dt && r._balOpen != null && r._balOpen < 0).length,
    }
  }, [filtered])

  // Cascading options: each dropdown shows only values available under the OTHER
  // active filters (plus the currently-selected value, so the control stays valid).
  // Each option carries its store count under the other filters (Table Standard 5.7).
  const statusChoice = useMemo(() => {
    const pool = enriched.filter(r => matchRow(r, 'status') && passCols(r))
    const counts = countChoices(pool, r => r.status || 'ACTIVE')
    return { all: pool.length, counts, list: STATUS_ORDER.filter(s => counts.has(s) || s === statusFilter) }
  }, [enriched, matchRow, passCols, statusFilter])
  const statusOptions = statusChoice.list

  const monthChoice = useMemo(() => {
    const seen = new Map(), counts = new Map()
    const pool = enriched.filter(r => matchRow(r, 'month') && passCols(r))
    pool.forEach(r => {
      const k = monthKey(r.latest_proposed_dt)
      if (k) { seen.set(k, monthLabel(r.latest_proposed_dt)); counts.set(k, (counts.get(k) || 0) + 1) }
    })
    if (monthFilter !== 'ALL' && !seen.has(monthFilter)) seen.set(monthFilter, monthFilter)
    return { all: pool.length, list: [...seen.entries()].sort().map(([k, label]) => ({ k, label, n: counts.get(k) || 0 })) }
  }, [enriched, matchRow, passCols, monthFilter])
  const monthOptions = monthChoice.list

  const onUpload = async (e) => {
    const f = e.target.files?.[0]; if (!f) return
    const fd = new FormData(); fd.append('file', f)
    const tid = toast.loading('Uploading…')
    try {
      const res = await upcTrackAPI.upload(fd)
      toast.success(res.data?.message || 'Uploaded', { id:tid })
      load()
    } catch (er) { toast.error(errMsg(er, 'Upload failed'), { id:tid }) }
    finally { if (fileRef.current) fileRef.current.value = '' }
  }

  const save = async () => {
    if (!edit.st_cd?.trim()) { toast.error('ST_CD is required'); return }
    const tid = toast.loading('Saving…')
    try {
      const body = { ...edit, st_cd: edit.st_cd.trim().toUpperCase() }
      if (edit._isNew) await upcTrackAPI.save(body)
      else await upcTrackAPI.update(body.st_cd, body)
      toast.success('Saved', { id:tid }); setEdit(null); load()
    } catch (er) { toast.error(errMsg(er, 'Save failed'), { id:tid }) }
  }

  const remove = async (stCd) => {
    if (!await confirmDialog({ tone: 'danger', title: `Remove tracking for ${stCd}?`, body: 'Its history is deleted too.', confirmLabel: 'Remove' })) return
    try { await upcTrackAPI.remove(stCd); toast.success('Removed'); load() }
    catch (e) { toast.error(errMsg(e, 'Delete failed')) }
  }

  // inline status change from the table — records an audited status event.
  const changeStatus = async (stCd, status, actual_open_dt) => {
    // Opening a store must capture WHEN it opened — prompt for the date first.
    if (status === 'OPENED' && actual_open_dt === undefined) {
      setOpenedPrompt({ st_cd: stCd, actual_open_dt: todayIst() })
      return
    }
    try {
      const body = { st_cd: stCd, status }
      if (actual_open_dt !== undefined) body.actual_open_dt = actual_open_dt || ''
      await upcTrackAPI.update(stCd, body)
      toast.success(`${stCd} → ${STATUS_META[status]?.label || status}`)
      setOpenedPrompt(null); load()
    } catch (e) { toast.error(errMsg(e, 'Status update failed')) }
  }

  // inline remark add/edit (recorded in remark history only if it changed)
  const saveRemark = async () => {
    const { st_cd, value } = remarkEdit
    try {
      await upcTrackAPI.update(st_cd, { st_cd, remarks: value })
      toast.success(`Remark saved for ${st_cd}`); setRemarkEdit(null); load()
    } catch (e) { toast.error(errMsg(e, 'Remark save failed')) }
  }

  // inline layout edit — toggling generated also captures the received date
  const saveLayout = async () => {
    const { st_cd, layout_generated, layout_rec_dt } = layoutEdit
    try {
      await upcTrackAPI.update(st_cd, { st_cd, layout_generated, layout_rec_dt: layout_rec_dt || '' })
      toast.success(`Layout updated for ${st_cd}`); setLayoutEdit(null); load()
    } catch (e) { toast.error(errMsg(e, 'Layout save failed')) }
  }

  // inline display edit — toggling shared also captures the 1st-display date
  const saveDisplay = async () => {
    const { st_cd, display_generated, first_disp_dt } = displayEdit
    try {
      await upcTrackAPI.update(st_cd, { st_cd, display_generated, first_disp_dt: first_disp_dt || '' })
      toast.success(`Display updated for ${st_cd}`); setDisplayEdit(null); load()
    } catch (e) { toast.error(errMsg(e, 'Display save failed')) }
  }

  // inline priority — typed directly in the cell, saved on blur/Enter
  const savePriority = async (stCd, value) => {
    try {
      await upcTrackAPI.update(stCd, { st_cd: stCd, status_priority: value })
      toast.success(`Priority ${value || 'cleared'} · ${stCd}`); load()
    } catch (e) { toast.error(errMsg(e, 'Priority save failed')) }
  }

  const openDetail = async (stCd) => {
    try { const r = await upcTrackAPI.get(stCd); setDetail(r.data?.data) }
    catch (e) { toast.error(errMsg(e, 'Could not load detail')) }
  }

  // History (eye): hovering previews the store's history (fetched once, cached
  // until the next reload); clicking still opens the full history drawer.
  const showHistoryHover = (r, e) => {
    const x = e.clientX, y = e.clientY
    clearTimeout(hoverTimer.current)
    hoverTimer.current = setTimeout(() => {
      const cached = histCache.current.get(r.st_cd)
      setHoverCard({ kind: 'history', r, x, y, hist: cached || null })
      if (cached) return
      const put = (h) => setHoverCard(cur => (cur?.kind === 'history' && cur.r.st_cd === r.st_cd ? { ...cur, hist: h } : cur))
      upcTrackAPI.history(r.st_cd)
        .then(res => { const h = res.data?.data || {}; histCache.current.set(r.st_cd, h); put(h) })
        .catch(() => put({ error: true }))
    }, 200)
  }
  const hideHover = () => { clearTimeout(hoverTimer.current); setHoverCard(null) }

  // Short / Excess: hovering shows the MAJ_CAT-wise detail (fetched once per
  // store + segments, cached until the next reload)
  const showGapHover = (r, e, kind = 'gap') => {
    const x = e.clientX, y = e.clientY, key = `${r.st_cd}|${segments.join(',')}`
    clearTimeout(hoverTimer.current)
    hoverTimer.current = setTimeout(() => {
      const cached = gapCache.current.get(key)
      setHoverCard({ kind, r, x, y, gap: cached || null })
      if (cached) return
      const put = (g) => setHoverCard(cur => (cur?.kind === kind && cur.r.st_cd === r.st_cd ? { ...cur, gap: g } : cur))
      upcTrackAPI.mj(r.st_cd, segments)
        .then(res => { const g = res.data?.data || {}; gapCache.current.set(key, g); put(g) })
        .catch(() => put({ error: true }))
    }, 150)
  }

  // clicking the Store column opens its date-change chart (like Total Stk → SLOC)
  const openStoreChart = async (stCd) => {
    try { const r = await upcTrackAPI.get(stCd); setDateChartView(r.data?.data) }
    catch (e) { toast.error(errMsg(e, 'Could not load store history')) }
  }

  // complete dataset (all stores, all fields incl. SLOC) as Excel from the backend
  const exportXlsx = async () => {
    try { const r = await upcTrackAPI.export(segments); dl(r.data, 'upc_store_tracking_full.xlsx') }
    catch (e) { toast.error(errMsg(e, 'Export failed')) }
  }
  // the report exactly as shown on screen: current filters, sort order & visible columns
  const exportView = () => {
    const cols = visibleCols.filter(c => c.key !== '_actions')
    const text = (c, r) => {
      const v = VIEW_CSV[c.key] ? VIEW_CSV[c.key](r) : (c.get ? c.get(r) : '')
      return `"${String(v ?? '').replace(/"/g, '""')}"`
    }
    const head = cols.map(c => `"${c.label}"`).join(',')
    const body = sorted.map(r => cols.map(c => text(c, r)).join(',')).join('\n')
    dl(new Blob(['﻿' + head + '\n' + body], { type: 'text/csv;charset=utf-8' }), 'upc_store_tracking_view.csv')
  }

  const downloadTemplate = async () => {
    try { const r = await upcTrackAPI.template(); dl(r.data, 'upc_store_tracking_template.xlsx') }
    catch (e) { toast.error('Template download failed') }
  }

  const BUCKET_TONE = { delayed:C.red, '0-7':C.amber, '8-30':C.blue, '30+':C.green, opened:C.gray, no_date:C.grayBd }

  // Pre-fill the edit form from the store's LAST saved values, so re-saving an
  // unchanged date is a no-op (backend records history only on a real change).
  const openEdit = (r) => setEdit({
    st_cd: r.st_cd,
    proposed_opening_dt: r.latest_proposed_dt || '',
    share_dt: r.latest_share_dt || '',
    remarks: cleanTxt(r.last_remarks),
    layout_generated: r.layout_generated,
    layout_rec_dt: r.layout_rec_dt || '',
    display_generated: r.display_generated,
    first_disp_dt: r.first_disp_dt || '',
    actual_open_dt: r.actual_open_dt || '',
    status: r.status || 'ACTIVE',
    status_priority: r.status_priority || '',
    latest_proposed_dt: r.latest_proposed_dt,
  })

  // Column registry drives the header (sortable) AND the cells.
  const iconBtn = (onClick, title, Icon, color, bd=C.cardBorder) => (
    <button onClick={onClick} title={title}
      style={{ border:`1px solid ${bd}`, background:C.cardBg, borderRadius:4, padding:textSize==='L'?4:2, cursor:'pointer', display:'inline-flex' }}>
      <Icon size={ts.fs + 2} color={color}/></button>
  )
  const COLS = [
    { key:'st_cd', label:'Store', get:r=>r.st_cd, cell:r=>(
        <span
          onMouseEnter={e=>showHover('chart', r, e)} onMouseLeave={()=>setHoverCard(null)}
          onClick={()=>{ hideHover(); openStoreChart(r.st_cd) }}
          style={{ fontWeight:700, color:C.blue, cursor:'pointer', textDecoration:'underline dotted' }}>{r.st_cd}</span>) },
    { key:'site_name', label:'Name', get:r=>r.site_name||'', cell:r=><span title={r.site_name||''}>{r.site_name||'—'}</span>, td:{ color:C.textSub } },
    { key:'rdc', label:'RDC/Hub', get:r=>r.rdc||'', cell:r=>`${r.rdc||'—'} / ${r.hub||'—'}`, td:{ color:C.textSub, whiteSpace:'nowrap' } },
    { key:'first_share_dt', label:'1st Shared', get:r=>r.first_share_dt||'', cell:r=>fmtD(r.first_share_dt), td:{ whiteSpace:'nowrap', color:C.textSub } },
    { key:'first_proposed_dt', label:'1st Date', get:r=>r.first_proposed_dt||'', cell:r=>fmtD(r.first_proposed_dt), td:{ whiteSpace:'nowrap' } },
    { key:'latest_proposed_dt', label:'Latest Bgt', get:r=>r.latest_proposed_dt||'', cell:r=>fmtD(r.latest_proposed_dt), td:{ whiteSpace:'nowrap', fontWeight:600 } },
    { key:'chg_given', label:'Chg/Given', align:'center', get:r=>r.date_change_count||0, cell:r=>(
        <span title={`Chg / Given = ${r.date_change_count||0} change(s) / ${r.date_given_count||0} time(s) a date was given (shared).\nGiven = every share; Chg = shares that actually changed the date (the 1st date is the baseline, not a change).`}>
        <b style={{ color:r.date_change_count>0?C.amber:C.textSub }}>{r.date_change_count||0}</b>
        <span style={{ color:C.textMuted }}>/{r.date_given_count||0}</span></span>) },
    { key:'total_delay_days', label:'Delay', align:'center', get:r=>r.total_delay_days??-1e9,
      cell:r=><span title={`Delay = Latest Bgt (${fmtD(r.latest_proposed_dt)}) − 1st Date (${fmtD(r.first_proposed_dt)}) = ${r.total_delay_days ?? '—'} days\n(total slippage since the date was first given)`}>{r.total_delay_days ?? '—'}</span> },
    { key:'d_gap', label:'D.GAP', align:'center', get:r=>r._dgap??-1e9,
      cell:r=>{ const v=r._dgap; return v==null ? <span title="D.GAP — no change yet (only the baseline date exists)">—</span>
        : <span title={`D.GAP = Latest Bgt (${fmtD(r.latest_proposed_dt)}) − previous given (${fmtD(r.prev_proposed_dt)}) = ${v>0?'+':''}${v} days\n(the most-recent shift; +later, −earlier)`}
            style={{ color:v>0?C.amber:v<0?C.blue:C.textSub, fontWeight:600 }}>{v>0?`+${v}`:v}</span> } },
    { key:'repl_days', label:'Repl Days', align:'center', get:r=>r._replShare??-1e9,
      cell:r=>{ const f=v=>v==null?'—':v; const sep=<span style={{color:C.textMuted}}>/</span>; return (
        <span title={`Repl Days = days from each milestone to the DISPATCH date ${fmtD(r._dispatchISO)} (= opening − ${leadDays}d):\n`
          + `1st shared (${fmtD(r.first_share_dt)}) → ${f(r._replShare)}\n`
          + `latest shared (${fmtD(r.latest_share_dt)}) → ${f(r._replLatestShare)}\n`
          + `layout (${fmtD(r.layout_rec_dt)}) → ${f(r._replLayout)}\n`
          + `display (${fmtD(r.first_disp_dt)}) → ${f(r._replDisplay)}`}>
          {f(r._replShare)}{sep}{f(r._replLatestShare)}{sep}{f(r._replLayout)}{sep}{f(r._replDisplay)}
        </span>) } },
    { key:'bal_days', label:'Bal Days', align:'center', get:r=>r._balOpen??-1e9, cell:r=>{
        if (r.actual_open_dt) return <Pill tone="ok" >opened</Pill>
        if (r._balOpen==null) return '—'
        const col = v => v==null?C.textMuted : v<0?C.red : v<=7?C.amber : C.text
        return (
          <span title={`Bal Days = dispatch / opening (days remaining from today):\n`
            + `dispatch (${fmtD(r._dispatchISO)} = opening − ${leadDays}d) → ${r._balDispatch==null?'—':r._balDispatch}\n`
            + `opening  (${fmtD(r.latest_proposed_dt)}) → ${r._balOpen}\n(negative = overdue)`}>
            <b style={{color:col(r._balDispatch)}}>{r._balDispatch==null?'—':r._balDispatch}</b>
            <span style={{color:C.textMuted}}>/</span>
            <b style={{color:col(r._balOpen)}}>{r._balOpen}</b>
          </span>) } },
    { key:'mbq_100', label:'MBQ 100%', align:'right', get:r=>r.mbq_100??-1e9, cell:r=> r.mbq_100==null ? '—' : (
        <span onMouseEnter={e=>showGapHover(r, e, 'mbq')} onMouseLeave={hideHover}
          onClick={()=>{ hideHover(); setGapModal({ r, tab:'all' }) }}
          style={{ cursor:'pointer', textDecoration:'underline dotted', color:C.text }}>{fmtN(r.mbq_100)}</span>) },
    { key:'total_stock', label:'Total Stk', align:'right', get:r=>r.total_stock??-1e9, cell:r=>(
        <span
          onMouseEnter={e=>showHover('stock', r, e)} onMouseMove={e=>showHover('stock', r, e)} onMouseLeave={()=>setHoverCard(null)}
          onClick={()=>{ if (r.total_stock==null) return; hideHover(); setStockView({ st_cd:r.st_cd, site_name:r.site_name, sloc:r.sloc, total:r.total_stock }) }}
          style={{ color:r.total_stock!=null?C.blue:C.textMuted, fontWeight:600, cursor:r.total_stock!=null?'pointer':'default',
                   textDecoration:r.total_stock!=null?'underline dotted':'none' }}>{fmtN(r.total_stock)}</span>) },
    { key:'fill_rate_pct', label:'FR%', align:'right', get:r=>r.fill_rate_pct??-1e9, cell:r=>
        r.fill_rate_pct==null ? '—'
        : <span style={{ color:r.fill_rate_pct>150?C.red:r.fill_rate_pct<80?C.amber:C.green, fontWeight:600 }}>{r.fill_rate_pct}%</span> },
    // MAJ_CAT-wise gap (see backend mj_gap): short / excess per category, summed
    { key:'short_q', label:'Short', align:'right', get:r=>r.short_q??-1e9, cell:r=> r.short_q==null ? '—' : (
        <span onMouseEnter={e=>showGapHover(r, e)} onMouseLeave={hideHover} onClick={()=>{ hideHover(); setGapModal({ r, tab:'short' }) }}
          style={{ color:r.short_q>0?C.red:C.textMuted, fontWeight:600, cursor:'pointer', textDecoration:r.short_q>0?'underline dotted':'none' }}>
          {fmtN(r.short_q)}</span>) },
    { key:'excess_q', label:'Excess', align:'right', get:r=>r.excess_q??-1e9, cell:r=> r.excess_q==null ? '—' : (
        <span onMouseEnter={e=>showGapHover(r, e)} onMouseLeave={hideHover} onClick={()=>{ hideHover(); setGapModal({ r, tab:'excess' }) }}
          style={{ color:r.excess_q>0?C.amber:C.textMuted, fontWeight:600, cursor:'pointer', textDecoration:r.excess_q>0?'underline dotted':'none' }}>
          {fmtN(r.excess_q)}</span>) },
    { key:'stock_bu', label:'Stk BU', align:'right', get:r=>r.stock_bu??-1e9, cell:r=>fmtN(r.stock_bu) },
    { key:'fr_bu_pct', label:'FR BU%', align:'right', get:r=>r.fr_bu_pct??-1e9, cell:r=>
        r.fr_bu_pct==null ? '—'
        : <span style={{ color:r.fr_bu_pct>=80?C.green:r.fr_bu_pct>=50?C.amber:C.red, fontWeight:700 }}>{r.fr_bu_pct}%</span> },
    { key:'layout_generated', label:'Layout', align:'center', get:r=>r.layout_generated?1:0, cell:r=>(
        <button title={acc.edit ? 'Edit layout (click)' : NO_EDIT} disabled={!acc.edit} onClick={()=>setLayoutEdit({ st_cd:r.st_cd,
            layout_generated:!!r.layout_generated, layout_rec_dt:r.layout_rec_dt||'' })}
          style={{ background:'none', border:'none', cursor:acc.edit?'pointer':'default', display:'inline-flex', alignItems:'center', gap:3 }}>
          {r.layout_generated ? <CheckCircle2 size={ts.fs + 3} color={C.green}/> : <X size={ts.fs + 3} color={C.textMuted}/>}
          {r.layout_rec_dt && <span style={{ fontSize:10, color:C.textMuted }}>{fmtD(r.layout_rec_dt)}</span>}
        </button>) },
    { key:'display_generated', label:'Display', align:'center', get:r=>r.display_generated?1:0, td:{ borderLeft:`1px solid ${C.cardBorder}` }, cell:r=>(
        <button title={acc.edit ? 'Edit display (click)' : NO_EDIT} disabled={!acc.edit} onClick={()=>setDisplayEdit({ st_cd:r.st_cd,
            display_generated:!!r.display_generated, first_disp_dt:r.first_disp_dt||'' })}
          style={{ background:'none', border:'none', cursor:acc.edit?'pointer':'default', display:'inline-flex', alignItems:'center', gap:3 }}>
          {r.display_generated ? <CheckCircle2 size={ts.fs + 3} color={C.green}/> : <X size={ts.fs + 3} color={C.textMuted}/>}
          {r.first_disp_dt && <span style={{ fontSize:10, color:C.textMuted }}>{fmtD(r.first_disp_dt)}</span>}
        </button>) },
    { key:'last_remarks', label:'Last Remark', get:r=>cleanTxt(r.last_remarks), cell:r=>{
        const t = cleanTxt(r.last_remarks)
        return (
          <div onClick={()=>acc.edit && setRemarkEdit({ st_cd:r.st_cd, value:t })}
            onMouseEnter={t ? (e=>showHover('remark', r, e)) : undefined}
            onMouseMove={t ? (e=>showHover('remark', r, e)) : undefined} onMouseLeave={()=>setHoverCard(null)}
            style={{ display:'flex', alignItems:'center', gap:5, cursor:acc.edit?'pointer':'default' }}>
            {acc.edit && <Pencil size={11} color={C.textMuted} style={{ flexShrink:0 }}/>}
            <span style={{ whiteSpace:'nowrap', overflow:'hidden', textOverflow:'ellipsis', color:t?C.textSub:C.textMuted }}>{t||'add…'}</span>
          </div>) } },
    { key:'remarks_change_count', label:'R.Chg', align:'center', get:r=>r.remarks_change_count||0, cell:r=> r.remarks_change_count>0 ? <Pill tone="info">{r.remarks_change_count}</Pill> : '0' },
    { key:'status_priority', label:'Priority', align:'center', get:r=> r.status_priority!=null&&r.status_priority!=='' ? Number(r.status_priority) : -1e9, cell:r=>{
        const cur = r.status_priority!=null ? String(r.status_priority) : ''
        return (
          <input type="number" min="0" step="1" inputMode="numeric" defaultValue={cur} disabled={!acc.edit}
            key={r.st_cd + '|' + cur} title={acc.edit ? 'Type priority (number) — saves on Enter / when you click away' : NO_EDIT}
            onClick={e=>e.stopPropagation()}
            onKeyDown={e=>{ if(e.key==='Enter') e.target.blur() }}
            onBlur={e=>{ const v=e.target.value.replace(/[^0-9]/g,''); if(v!==cur) savePriority(r.st_cd, v) }}
            style={{ width:ts.fs * 4.2, padding:'1px 4px', fontSize:ts.fs, textAlign:'center', borderRadius:6,
                     border:`1px solid ${C.inputBorder||C.inputBd}`, background:C.inputBg, color:C.text }} />
        ) } },
    { key:'status', label:'Status', align:'center', get:r=>r.status||'ACTIVE', cell:r=>{
        const cur = r.status || 'ACTIVE'
        const t = TONES[(STATUS_META[cur]||STATUS_META.ACTIVE).tone]
        return (
          <select value={cur} title={acc.edit ? 'Change status (recorded in history)' : NO_EDIT} disabled={!acc.edit}
            onClick={e=>e.stopPropagation()}
            onChange={e=>changeStatus(r.st_cd, e.target.value)}
            style={{ fontSize:ts.fs, fontWeight:700, borderRadius:20, padding:'1px 6px', cursor:acc.edit?'pointer':'default',
                     border:`1px solid ${t.bd}`, background:t.bg, color:t.fg, appearance:'none' }}>
            {STATUS_ORDER.map(s => <option key={s} value={s} style={{ background:C.cardBg, color:C.text }}>{STATUS_META[s].label}</option>)}
          </select>) } },
    { key:'_actions', label:'', sortable:false, td:{ whiteSpace:'nowrap' }, cell:r=>(
        <div style={{ display:'flex', gap:4 }}>
          <button aria-label="History" onClick={()=>{ hideHover(); openDetail(r.st_cd) }}
            onMouseEnter={e=>showHistoryHover(r, e)} onMouseLeave={hideHover}
            style={{ border:`1px solid ${C.cardBorder}`, background:C.cardBg, borderRadius:4, padding:textSize==='L'?4:2, cursor:'pointer', display:'inline-flex' }}>
            <Eye size={ts.fs + 2} color={C.textSub}/></button>
          {acc.edit && iconBtn(()=>openEdit(r), 'Edit', Pencil, C.blue)}
          {acc.del && iconBtn(()=>remove(r.st_cd), 'Remove', Trash2, C.red, C.redBd)}
        </div>) },
  ]

  const sorted = (() => {
    if (!sort.key) return filtered
    const col = COLS.find(c => c.key === sort.key)
    if (!col?.get) return filtered
    const arr = [...filtered].sort((a, b) => {
      const x = col.get(a), y = col.get(b)
      if (typeof x === 'number' && typeof y === 'number') return x - y
      return String(x).localeCompare(String(y))
    })
    return sort.dir === 'desc' ? arr.reverse() : arr
  })()

  // st_cd + actions always shown; everything else is hideable via the chooser.
  const ALWAYS = new Set(['st_cd', '_actions'])
  // The user's saved column sequence. A column added to the page later (not in
  // the saved order) keeps its default slot; the actions column stays last.
  const orderedCols = (() => {
    const data = COLS.filter(c => c.key !== '_actions')
    const known = colOrder.filter(k => data.some(c => c.key === k))
    if (!known.length) return COLS
    const out = known.map(k => data.find(c => c.key === k))
    data.forEach((c, i) => { if (!known.includes(c.key)) out.splice(Math.min(i, out.length), 0, c) })
    return [...out, ...COLS.filter(c => c.key === '_actions')]
  })()
  // move `key` by a step (±1) or next to another column `target` (header drag)
  const moveCol = (key, target) => {
    const keys = orderedCols.filter(c => c.key !== '_actions').map(c => c.key)
    const from = keys.indexOf(key)
    if (from < 0 || key === target) return
    let to
    if (typeof target === 'number') to = Math.max(0, Math.min(keys.length - 1, from + target))
    else { to = keys.indexOf(target); if (to < 0) return }
    keys.splice(from, 1)
    keys.splice(to, 0, key)              // dragging right lands after the target, left lands before it
    setColOrder(keys)
  }
  const visibleCols = orderedCols.filter(c => !hiddenCols.has(c.key))
  const hideableCols = orderedCols.filter(c => !ALWAYS.has(c.key) && c.label)

  return (
    <>
    <div style={{ padding:'10px 14px' }}>
      {/* Header — title · segment scope · dispatch lead · actions, all on one row */}
      <div style={{ display:'flex', alignItems:'center', gap:7, marginBottom:7, flexWrap:'wrap' }}>
        <Store size={18} color={C.primary} />
        <h1 title="Opening-date & remarks history · live MBQ / stock / SLOC / fill-rate"
            style={{ fontSize:15, fontWeight:800, color:C.text, margin:0, whiteSpace:'nowrap' }}>UPC Store Tracking</h1>
        <ScopeNote />
        <span style={{ width:1, height:18, background:C.cardBorder, margin:'0 3px' }} />
        <span title="MBQ / stock / SLOC / fill-rate are computed for these segments (none = APP + GM)"
              style={{ fontSize:11, fontWeight:700, color:C.textMuted }}>Segments</span>
        {SEG_OPTIONS.map(s => {
          const on = segments.includes(s)
          return (
            <button key={s} onClick={()=>setSegments(cur => cur.includes(s) ? cur.filter(x=>x!==s) : [...cur, s])}
              style={{ fontSize:10, fontWeight:700, padding:'1px 7px', borderRadius:20, cursor:'pointer',
                       border:`1px solid ${on?C.primary:C.cardBorder}`, background:on?C.primaryLt||C.blueBg:C.cardBg,
                       color:on?C.primary:C.textMuted }}>{s}</button>
          )
        })}
        <span style={{ width:1, height:18, background:C.cardBorder, margin:'0 3px' }} />
        <span title={`Last-dispatch date = opening − this many days (dispatch = opening − ${leadDays}d)`}
              style={{ fontSize:11, fontWeight:700, color:C.textMuted }}>Dispatch lead</span>
        <input type="number" min="0" step="1" value={leadDays} onChange={e=>setLead(e.target.value)}
               title="Last-dispatch date = proposed opening − this many days"
               style={{ ...inputStyle, width:48, padding:'2px 5px', fontSize:12, textAlign:'center' }} />
        <span style={{ fontSize:11, color:C.textMuted }}>days</span>
        <span style={{ flex:1 }} />
        <input ref={fileRef} type="file" accept=".xlsx,.xls" hidden onChange={onUpload} />
        {acc.upload && <>
          <Btn icon={FileDown} label="Template" tone="ghost" small onClick={downloadTemplate} title="Schedule upload template" />
          <Btn icon={Upload} label="Upload" tone="ghost" small onClick={() => fileRef.current?.click()} title="Upload the opening-date schedule" />
          <Btn icon={ListChecks} label="Bulk Update" tone="ghost" small onClick={() => setBulkOpen(true)}
               title="Layout, display & remarks for many stores from one sheet" />
        </>}
        {acc.create && <Btn icon={Plus} label="Add Store" tone="ghost" small onClick={() => setEdit({ ...BLANK, _isNew:true })} />}
        <Btn icon={ListChecks} label="Short / Excess report" tone="ghost" small onClick={() => setReport({})}
             title="Store × MAJ_CAT short (send more) and excess (stop in the pipeline) for the stores in view — by store, by MAJ_CAT, Excel" />
        <Btn icon={Scissors} label="Excess Control" tone="ghost" small onClick={() => setExcessScope('ALL')}
             title="What to stop so stores don't get more than MBQ: pending allocation → DO/STO → PRD at RDC (one store or all)" />
        {acc.export && <Btn icon={Download} label="Export All" tone="ghost" small onClick={exportXlsx} title="Complete data (Excel) — all stores & fields" />}
        <Btn icon={HelpCircle} label="Help" tone="ghost" small onClick={()=>setHelpOpen(true)} title="Column meanings & formulas" />
        <Btn icon={RefreshCw} label="" tone="ghost" small onClick={load} disabled={loading} title="Reload" />
      </div>

      {/* Summary strip — headline counts + store-master check in one slim row */}
      <div style={{ display:'flex', alignItems:'center', gap:6, flexWrap:'wrap', marginBottom:8,
        background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'5px 10px' }}>
        {[
          ['Tracked', chart?.total_stores ?? rows.length, C.text, null, 'All stores in the tracker'],
          ['Delayed', chart?.delayed_stores ?? 0, C.red, () => setOnlyDelayed(true), 'Active stores past their latest budgeted date — click to show only these'],
          ['Opened', chart?.opened_stores ?? 0, C.green, () => setStatusFilter('OPENED'), 'Click to show opened stores'],
          ['Date changes', (chart?.date_changes||[]).reduce((a,b)=>a+b.changes,0), C.amber, null, 'Proposed opening dates revised (all time)'],
        ].map(([label, value, col, onClick, tip]) => (
          <button key={label} onClick={onClick || undefined} title={tip}
            style={{ display:'inline-flex', alignItems:'baseline', gap:5, padding:'1px 8px', borderRadius:6, border:'none',
                     background:'transparent', cursor:onClick?'pointer':'default' }}>
            <span style={{ fontSize:10, fontWeight:700, color:C.textMuted, textTransform:'uppercase', letterSpacing:0.3 }}>{label}</span>
            <b style={{ fontSize:15, color:col }}>{fmtN(value)}</b>
          </button>
        ))}
        {compare && <>
          <span style={{ width:1, height:18, background:C.cardBorder, margin:'0 4px' }} />
          <span title={`Compares this tracker with the store master (ST_STATUS = UPC means an upcoming store): ${compare.upc_master_total} UPC in the master, ${compare.tracked_total} in this tracker. Stores whose statuses agree are not listed.`}
                style={{ fontSize:11, fontWeight:800, color:C.textSub }}>Store master</span>
          {['missing', 'not_upc', 'stale'].map(k => {
            const m = RECON[k], n = compare[`${k}_count`] || 0, t = TONES[n ? m.tone : 'idle']
            return (
              <button key={k} onClick={()=>n && setCompareModal(k)}
                title={`${m.title} — ${m.sub}.\n\n${m.what}\n\nWhat to do: ${m.todo}`}
                style={{ display:'inline-flex', alignItems:'center', gap:4, fontSize:11, fontWeight:700, padding:'2px 8px', borderRadius:20,
                  cursor:n?'pointer':'default', border:`1px solid ${t.bd}`, background:t.bg, color:t.fg, whiteSpace:'nowrap' }}>
                {n ? <AlertTriangle size={11}/> : <CheckCircle2 size={11}/>} {m.title} {n}
                {k === 'missing' && compare.missing_due_60 ? <span style={{ fontWeight:400 }}>· {compare.missing_due_60} ≤60d</span> : null}
              </button>)
          })}
        </>}
        <span style={{ flex:1 }} />
        <Btn icon={BarChart3} label={showCharts ? 'Hide charts' : 'Show charts'} tone="ghost" small
             onClick={()=>setShowCharts(v=>!v)} title="Status / month / balance-days / date-change charts (click a bar to filter)" />
      </div>

      {/* Charts — each: chart⇄table toggle, CSV, zoom, and clickable to filter */}
      {showCharts && (
      <div style={{ display:'flex', gap:12, flexWrap:'wrap', marginBottom:10 }}>
        <ChartCard title="Status distribution" csvName="upc_status"
          hint="Click a bar to filter by status"
          data={chart?.status_dist||[]}
          columns={[{key:'status',label:'Status',fmt:v=>STATUS_META[v]?.label||v},{key:'count',label:'Stores'}]}
          renderChart={()=>(
            <BarChart data={chart?.status_dist||[]} margin={{ top:6, right:10, left:-18, bottom:0 }}
              onClick={e=>{ const p=e?.activePayload?.[0]?.payload; if(p) setStatusFilter(p.status) }}>
              <CartesianGrid strokeDasharray="3 3" stroke={C.cardBorder} />
              <XAxis dataKey="status" tickFormatter={v=>STATUS_META[v]?.label||v} tick={{ fontSize:10, fill:C.textMuted }} />
              <YAxis allowDecimals={false} tick={{ fontSize:10, fill:C.textMuted }} />
              <Tooltip />
              <Bar dataKey="count" radius={[4,4,0,0]} cursor="pointer">
                <LabelList dataKey="count" position="top" style={{ fontSize:11, fontWeight:700, fill:C.text }} />
                {(chart?.status_dist||[]).map((b,i)=><Cell key={i} fill={TONES[(STATUS_META[b.status]||STATUS_META.ACTIVE).tone].fg} />)}
              </Bar>
            </BarChart>
          )} />

        <ChartCard title="Stores by opening month" csvName="upc_by_month"
          hint="Click a bar to filter by month"
          data={chart?.month_dist||[]}
          columns={[{key:'month',label:'Month',fmt:v=>monthLabel(v+'-01')},{key:'count',label:'Stores'}]}
          renderChart={()=>(
            <BarChart data={chart?.month_dist||[]} margin={{ top:6, right:10, left:-18, bottom:0 }}
              onClick={e=>{ const p=e?.activePayload?.[0]?.payload; if(p) setMonthFilter(p.month) }}>
              <CartesianGrid strokeDasharray="3 3" stroke={C.cardBorder} />
              <XAxis dataKey="month" tickFormatter={v=>monthLabel(v+'-01')} tick={{ fontSize:10, fill:C.textMuted }} />
              <YAxis allowDecimals={false} tick={{ fontSize:10, fill:C.textMuted }} />
              <Tooltip labelFormatter={v=>monthLabel(v+'-01')} />
              <Bar dataKey="count" fill={C.primary} radius={[4,4,0,0]} cursor="pointer">
                <LabelList dataKey="count" position="top" style={{ fontSize:11, fontWeight:700, fill:C.text }} />
              </Bar>
            </BarChart>
          )} />

        <ChartCard title="Balance days to opening" csvName="upc_bal_days"
          hint={balBucket ? `Filtering: ${balBucket} — click again to clear` : 'Click a bucket to filter the table'}
          data={chart?.bal_buckets||[]}
          columns={[{key:'bucket',label:'Bucket'},{key:'count',label:'Stores'}]}
          renderChart={()=>(
            <BarChart data={chart?.bal_buckets||[]} margin={{ top:6, right:10, left:-18, bottom:0 }}
              onClick={e=>{ const b=e?.activePayload?.[0]?.payload?.bucket; if(b){ setStatusFilter('ALL'); setBalBucket(cur=>cur===b?null:b) } }}>
              <CartesianGrid strokeDasharray="3 3" stroke={C.cardBorder} />
              <XAxis dataKey="bucket" tick={{ fontSize:10, fill:C.textMuted }} />
              <YAxis allowDecimals={false} tick={{ fontSize:10, fill:C.textMuted }} />
              <Tooltip />
              <Bar dataKey="count" radius={[4,4,0,0]} cursor="pointer">
                <LabelList dataKey="count" position="top" style={{ fontSize:11, fontWeight:700, fill:C.text }} />
                {(chart?.bal_buckets||[]).map((b,i)=><Cell key={i} fill={balBucket && balBucket!==b.bucket ? C.grayBd : (BUCKET_TONE[b.bucket]||C.gray)} />)}
              </Bar>
            </BarChart>
          )} />

        <ChartCard title="Date changes over time" csvName="upc_date_changes"
          hint={changeDrill ? `Filtering: ${changeDrill.set.size} store(s) changed ${fmtD(changeDrill.date)} — click again to clear` : 'Click a point → stores that changed on that date'}
          data={chart?.date_changes||[]}
          columns={[{key:'date',label:'Date',fmt:fmtD},{key:'changes',label:'Changes'}]}
          renderChart={()=>(
            <LineChart data={chart?.date_changes||[]} margin={{ top:6, right:10, left:-18, bottom:0 }}
              onClick={e=>{ const p=e?.activePayload?.[0]?.payload; if(p?.date){ setStatusFilter('ALL')
                setChangeDrill(cur => cur?.date===p.date ? null : { date:p.date, set:new Set(p.stores||[]) }) } }}>
              <CartesianGrid strokeDasharray="3 3" stroke={C.cardBorder} />
              <XAxis dataKey="date" tickFormatter={fmtD} tick={{ fontSize:10, fill:C.textMuted }} />
              <YAxis allowDecimals={false} tick={{ fontSize:10, fill:C.textMuted }} />
              <Tooltip labelFormatter={fmtD} />
              <Line type="monotone" dataKey="changes" stroke={C.primary} strokeWidth={2} dot={{ r:3, cursor:'pointer' }} activeDot={{ r:5, cursor:'pointer' }}>
                <LabelList dataKey="changes" position="top" style={{ fontSize:10, fontWeight:700, fill:C.textSub }} />
              </Line>
            </LineChart>
          )} />
      </div>)}

      {/* Filter bar */}
      <div style={{ display:'flex', gap:8, alignItems:'center', marginBottom:6, flexWrap:'wrap' }}>
        <div style={{ position:'relative', flex:1, minWidth:200, maxWidth:300 }}>
          <Search size={13} style={{ position:'absolute', left:8, top:6, color:C.textMuted }} />
          <input value={q} onChange={e=>setQ(e.target.value)} placeholder="Search store / RDC / hub…"
                 style={{ ...inputStyle, padding:'4px 8px', paddingLeft:26, fontSize:12 }} />
        </div>
        <select value={statusFilter} onChange={e=>setStatusFilter(e.target.value)}
                style={{ ...inputStyle, width:'auto', minWidth:120, padding:'3px 6px', fontSize:12 }}>
          <option value="ALL">All statuses ({statusChoice.all.toLocaleString('en-IN')})</option>
          {statusOptions.map(s => <option key={s} value={s}>{STATUS_META[s].label} ({(statusChoice.counts.get(s) || 0).toLocaleString('en-IN')})</option>)}
        </select>
        <select value={monthFilter} onChange={e=>setMonthFilter(e.target.value)}
                style={{ ...inputStyle, width:'auto', minWidth:110, padding:'3px 6px', fontSize:12 }}>
          <option value="ALL">All months ({monthChoice.all.toLocaleString('en-IN')})</option>
          {monthOptions.map(m => <option key={m.k} value={m.k}>{m.label} ({m.n.toLocaleString('en-IN')})</option>)}
        </select>
        <label style={{ fontSize:12, color:C.textSub, display:'flex', alignItems:'center', gap:6, cursor:'pointer' }}>
          <input type="checkbox" checked={onlyDelayed} onChange={e=>setOnlyDelayed(e.target.checked)} />
          Delayed only
        </label>
        {(statusFilter!=='ACTIVE'||monthFilter!=='ALL'||onlyDelayed||q||balBucket||changeDrill||colFilterCount>0) &&
          <Btn label="Reset" tone="ghost" small onClick={()=>{ setStatusFilter('ACTIVE'); setMonthFilter('ALL'); setOnlyDelayed(false); setQ(''); setBalBucket(null); setChangeDrill(null); setColq({}) }} />}
        {colFilterCount>0 &&
          <Btn icon={X} label={`Column filters (${colFilterCount})`} tone="ghost" small onClick={()=>setColq({})} title="Clear all column filters" />}
        <div style={{ position:'relative' }}>
          <Btn icon={Columns} label={`Columns${hiddenCols.size ? ` (${hiddenCols.size} hidden)` : ''}`} tone="ghost" small onClick={()=>setColMenu(v=>!v)}
               title="Show / hide and reorder columns — saved for your login" />
          {colMenu && (() => {
            const listed = orderedCols.filter(c => c.key !== '_actions' && c.label)
            const arrow = (on) => ({ background:'none', border:'none', padding:'0 3px', fontSize:11, lineHeight:1,
                                     cursor:on?'pointer':'default', color:on?C.textSub:C.cardBorder })
            return (<>
            <div onClick={()=>setColMenu(false)} style={{ position:'fixed', inset:0, zIndex:19 }} />
            <div style={{ position:'absolute', top:'110%', right:0, zIndex:20, background:C.cardBg, border:`1px solid ${C.cardBorder}`,
              borderRadius:8, padding:10, minWidth:230, boxShadow:'0 6px 20px rgba(0,0,0,0.15)', maxHeight:420, overflowY:'auto' }}>
              <div style={{ fontSize:11, fontWeight:700, color:C.textMuted }}>Show &amp; order columns</div>
              <div style={{ fontSize:10, color:C.textMuted, marginBottom:6 }}>
                Tick to show · ▲▼ to move (or drag a header in the table) · saved for {username || 'you'} on any PC</div>
              {listed.map((c, i) => (
                <div key={c.key} style={{ display:'flex', alignItems:'center', gap:6, fontSize:12, color:C.textSub, padding:'2px 0' }}>
                  <label style={{ display:'flex', alignItems:'center', gap:7, flex:1, cursor:ALWAYS.has(c.key)?'default':'pointer' }}>
                    <input type="checkbox" checked={!hiddenCols.has(c.key)} disabled={ALWAYS.has(c.key)}
                           onChange={()=>toggleCol(c.key)} />{c.label}
                  </label>
                  <button title="Move up (left)" disabled={i===0} onClick={()=>moveCol(c.key, -1)} style={arrow(i>0)}>▲</button>
                  <button title="Move down (right)" disabled={i===listed.length-1} onClick={()=>moveCol(c.key, 1)} style={arrow(i<listed.length-1)}>▼</button>
                </div>
              ))}
              <div style={{ display:'flex', gap:10, marginTop:6 }}>
                <button onClick={()=>setHiddenCols(new Set())} disabled={!hiddenCols.size}
                  style={{ fontSize:11, color:hiddenCols.size?C.blue:C.textMuted, background:'none', border:'none', cursor:'pointer', padding:0 }}>Show all</button>
                <button onClick={()=>setHiddenCols(new Set(hideableCols.map(c=>c.key)))}
                  style={{ fontSize:11, color:C.blue, background:'none', border:'none', cursor:'pointer', padding:0 }}>Hide all</button>
                <button onClick={()=>setColOrder([])} disabled={!colOrder.length}
                  style={{ fontSize:11, color:colOrder.length?C.blue:C.textMuted, background:'none', border:'none', cursor:'pointer', padding:0, marginLeft:'auto' }}>Reset order</button>
              </div>
            </div>
          </>) })()}
        </div>
        <Btn icon={ArrowLeftRight} label="Auto-fit" tone="ghost" small
             onClick={()=>autoFit(visibleCols.filter(c => c.key !== '_actions').map(c => c.key))}
             title="Fit every column to its content (or double-click a column's right edge). Drag the edge to resize." />
        {Object.keys(colW).length>0 &&
          <Btn icon={RotateCcw} label="Reset widths" tone="ghost" small onClick={()=>setColW({})} title="Back to the default column widths" />}
        <div title="Table text size — saved for your login" style={{ display:'inline-flex', border:`1px solid ${C.cardBorder}`, borderRadius:6, overflow:'hidden' }}>
          {Object.keys(TEXT_SIZES).map(k => (
            <button key={k} onClick={()=>{
                if (k === textSize) return
                // keep each saved width proportional to the text, so nothing gets clipped
                const f = TEXT_SIZES[k].fs / ts.fs
                setColW(cur => Object.fromEntries(Object.entries(cur).map(([c, w]) => [c, Math.round(w * f)])))
                setTextSize(k) }}
              style={{ padding:'3px 8px', border:'none', cursor:'pointer', fontWeight:700,
                       fontSize:{ S:10, M:12, L:14 }[k], lineHeight:'16px',
                       background:textSize===k ? (C.primaryLt||C.blueBg) : C.cardBg, color:textSize===k ? C.primary : C.textMuted }}>A</button>
          ))}
        </div>
        <span style={{ fontSize:12, color:C.textMuted, marginLeft:'auto' }}>{filtered.length} of {rows.length}</span>
        {acc.export && <Btn icon={FileDown} label="Export View" tone="ghost" small onClick={exportView}
             title="Download the current view (filters, sort & columns) as CSV" />}
      </div>

      {/* Table — sticky header, scrolls within its own box so headers stay frozen */}
      <div style={{ overflow:'auto', maxHeight:'calc(100vh - 175px)', background:C.cardBg,
                    border:`1px solid ${C.cardBorder}`, borderRadius:10 }}>
        {/* funnel: hidden until the header is hovered, so it takes no width; stays
            visible (inline) while that column is filtered */}
        <style>{`
          main .upc-tbl td { font-size: var(--upc-fs) !important; }
          main .upc-tbl th { font-size: var(--upc-hfs) !important; letter-spacing: 0 !important; }
          main .upc-tbl th.upc-tot { font-size: var(--upc-fs) !important; text-transform: none !important; }
          .upc-th .upc-fbtn { position:absolute; right:5px; top:50%; transform:translateY(-50%); opacity:0;
            background:${C.headerBg}; border:none; border-radius:3px; padding:1px 2px; cursor:pointer; display:inline-flex; }
          .upc-th.r .upc-fbtn { right:auto; left:5px; }
          .upc-th:hover .upc-fbtn { opacity:1; }
          .upc-th .upc-fbtn.on { position:static; transform:none; opacity:1; padding:0; flex-shrink:0; }
        `}</style>
        <table ref={tableRef} className="upc-tbl"
          style={{ width:'max-content', minWidth:'100%', borderCollapse:'collapse', fontSize:ts.fs,
                   '--upc-fs': `${ts.fs}px`, '--upc-hfs': `${ts.hfs}px` }}>
          <thead style={{ position:'sticky', top:0, zIndex:3 }}>
            <tr style={{ color:C.textSub }}>
              {visibleCols.map(c => {
                const active = sort.key === c.key
                const sortable = c.sortable !== false
                const isData = c.key !== '_actions'
                const fOn = filterActive(colq[c.key])
                const justify = c.align==='right' ? 'flex-end' : c.align==='center' ? 'center' : 'flex-start'
                return (
                  <th key={c.key} className={`upc-th${c.align === 'right' ? ' r' : ''}`}
                      // drag a header onto another to move the column there (saved per user)
                      draggable={isData}
                      onDragStart={isData ? e => { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', c.key)
                        setDragCol({ from: c.key, over: null }) } : undefined}
                      onDragOver={isData ? e => { if (!dragCol || dragCol.from === c.key) return; e.preventDefault()
                        if (dragCol.over !== c.key) setDragCol(d => ({ ...d, over: c.key })) } : undefined}
                      onDrop={isData ? e => { e.preventDefault(); if (dragCol) moveCol(dragCol.from, c.key); setDragCol(null) } : undefined}
                      onDragEnd={() => setDragCol(null)}
                      style={{ padding:ts.hpad, fontSize:ts.hfs, letterSpacing:0, fontWeight:700, whiteSpace:'nowrap',
                               textAlign:c.align||'left', userSelect:'none', cursor:isData ? 'grab' : 'default',
                               color:active?C.primary:C.textSub, opacity:dragCol?.from === c.key ? 0.45 : 1,
                               position:'relative', background:dragCol?.over === c.key ? (C.primaryLt||C.blueBg) : C.headerBg,
                               boxShadow:`inset 0 -1px 0 ${C.cardBorder}, inset -1px 0 0 ${C.cardBorder}`
                                 + (dragCol?.over === c.key
                                     ? `, inset ${visibleCols.findIndex(v => v.key === dragCol.from) < visibleCols.findIndex(v => v.key === c.key) ? -3 : 3}px 0 0 ${C.primary}`
                                     : ''),
                               borderLeft:c.td?.borderLeft }}>
                    <div data-colbox={c.key} style={{ ...boxStyle(c.key), display:'flex', alignItems:'center', gap:2, justifyContent:justify }}>
                      <span onClick={sortable ? () => toggleSort(c.key) : undefined}
                            title={sortable && c.label ? 'Click to sort · drag to move the column · funnel (on hover) to filter' : undefined}
                            style={{ cursor:sortable?'pointer':'default', overflow:'hidden', textOverflow:'ellipsis', minWidth:0 }}>
                        {c.label}{active ? (sort.dir==='asc' ? '▲' : '▼') : ''}
                      </span>
                      {isData && (
                        <button title={fOn ? 'Filtered — click to change' : 'Filter'} className={`upc-fbtn${fOn ? ' on' : ''}`}
                          onClick={e => { const rc = e.currentTarget.getBoundingClientRect()
                            setPopFilter(p => p?.key === c.key ? null : { key:c.key, x:rc.left, y:rc.bottom }) }}>
                          <Filter size={ts.hfs + 1} color={fOn ? C.primary : C.textMuted} fill={fOn ? C.primary : 'none'} />
                        </button>)}
                    </div>
                    {isData && (
                      <span onMouseDown={e=>startResize(c.key, e)} onDoubleClick={e=>{ e.stopPropagation(); autoFit([c.key]) }}
                        title="Drag to resize · double-click to auto-fit"
                        style={{ position:'absolute', top:0, right:-3, width:7, height:'100%', cursor:'col-resize', zIndex:3 }} />)}
                  </th>
                )
              })}
            </tr>
            {/* Totals of the rows on screen — pinned with the header */}
            <tr ref={totalsRowRef} title={`Totals of the ${totals.n} store(s) shown (filters applied). FR% = Σ stock ÷ Σ MBQ and FR BU% = Σ stock BU ÷ Σ MBQ, over stores with an MBQ${totals.noMbq ? ` (${totals.noMbq} without MBQ left out of the %)` : ''}.`}>
              {visibleCols.map(c => {
                const pct = (v, good) => v == null ? '—'
                  : <span style={{ color: good(v) }}>{v.toFixed(1)}%</span>
                const v = {
                  st_cd:        'TOTAL',
                  site_name:    `${totals.n} store${totals.n === 1 ? '' : 's'}`,
                  chg_given:    `${fmtN(totals.chg)}/${fmtN(totals.given)}`,
                  total_delay_days: totals.avgDelay == null ? '' : `avg ${totals.avgDelay}`,
                  bal_days:     totals.overdue ? <span style={{ color:C.red }}>{totals.overdue} overdue</span> : '',
                  mbq_100:      fmtN(totals.mbq),
                  total_stock:  fmtN(totals.stock),
                  fill_rate_pct: pct(totals.fr, x => x > 150 ? C.red : x < 80 ? C.amber : C.green),
                  short_q:      <span style={{ color:C.red }}>{fmtN(totals.short)}</span>,
                  excess_q:     <span style={{ color:C.amber }}>{fmtN(totals.excess)}</span>,
                  stock_bu:     fmtN(totals.bu),
                  fr_bu_pct:    pct(totals.frBu, x => x >= 80 ? C.green : x >= 50 ? C.amber : C.red),
                  layout_generated:  `${totals.layout}/${totals.n}`,
                  display_generated: `${totals.display}/${totals.n}`,
                  remarks_change_count: fmtN(totals.rchg),
                }[c.key] ?? ''
                return (
                  <th key={c.key} className="upc-tot" style={{ padding:ts.pad, fontSize:ts.fs, fontWeight:800, color:C.text, textAlign:c.align||'left',
                                           background:C.primaryLt||C.blueBg, boxShadow:`inset 0 -2px 0 ${C.primary}`,
                                           whiteSpace:'nowrap', textTransform:'none' }}>
                    <div data-colbox={c.key} style={{ ...boxStyle(c.key),
                      ...(c.align==='right' ? { marginLeft:'auto' } : c.align==='center' ? { margin:'0 auto' } : {}) }}>{v}</div>
                  </th>)
              })}
            </tr>
          </thead>
          <tbody>
            {sorted.map((r,i) => (
              <tr key={r.st_cd} style={{ borderTop:`1px solid ${C.cardBorder}`, background:i%2?C.rowAlt:'transparent' }}>
                {visibleCols.map(c => (
                  <td key={c.key} style={{ padding:ts.pad, fontSize:ts.fs, textAlign:c.align||'left', ...(c.td||{}) }}>
                    <div data-colbox={c.key} style={{ ...boxStyle(c.key),
                      ...(c.align==='right' ? { marginLeft:'auto' } : c.align==='center' ? { margin:'0 auto' } : {}) }}>
                      {c.cell(r)}
                    </div>
                  </td>
                ))}
              </tr>
            ))}
            {!sorted.length && (
              <tr><td colSpan={visibleCols.length} style={{ padding:30, textAlign:'center', color:C.textMuted }}>
                {loading ? 'Loading…'
                  : rows.length ? 'No stores match the current filters.'
                  : 'No stores tracked yet. Upload a sheet (ST_CD, proposed opening date, share date) or add a store.'}
              </td></tr>
            )}
          </tbody>
        </table>
      </div>

      {edit && <EditModal edit={edit} setEdit={setEdit} onSave={save} />}
      {detail && <DetailDrawer detail={detail} onClose={()=>setDetail(null)} />}
      {helpOpen && <HelpModal onClose={()=>setHelpOpen(false)} leadDays={leadDays} segments={segments} />}
      {compareModal && compare && (() => {
        const m = RECON[compareModal], list = compare[compareModal] || []
        const td = { padding:'5px 9px', color:C.textSub, borderTop:`1px solid ${C.cardBorder}` }
        const statusPill = s => <Pill tone={(STATUS_META[s]||STATUS_META.ACTIVE).tone}>{STATUS_META[s]?.label || s}</Pill>
        const cols = {
          missing: [['Store', r=><b style={{ color:C.text }}>{r.st_cd}</b>], ['Name', r=>r.site_name||'—'], ['RDC / Hub', r=>`${r.rdc||'—'} / ${r.hub||'—'}`],
            ['Master opening date', r=>r.date_invalid ? <span style={{ color:C.red }}>invalid date in master</span> : fmtD(r.op_dt)],
            ['Days to opening', r=>r.days_to_open==null ? '—'
              : <b style={{ color:r.days_to_open<0?C.red:r.days_to_open<=60?C.amber:C.textSub }}>{r.days_to_open<0 ? `${-r.days_to_open} days ago` : r.days_to_open}</b>]],
          not_upc: [['Store', r=><b style={{ color:C.text }}>{r.st_cd}</b>], ['Name', r=>r.site_name||'—'], ['RDC / Hub', r=>`${r.rdc||'—'} / ${r.hub||'—'}`],
            ['Status here', r=>statusPill(r.status)], ['Master status', r=><b>{r.master_status}</b>], ['Budgeted here', r=>fmtD(r.latest_dt)]],
          stale: [['Store', r=><b style={{ color:C.text }}>{r.st_cd}</b>], ['Name', r=>r.site_name||'—'], ['RDC / Hub', r=>`${r.rdc||'—'} / ${r.hub||'—'}`],
            ['Status here', r=>statusPill(r.status)], ['Master status', r=><b>{r.master_status}</b>],
            ['Opened on', r=>r.actual_open_dt ? fmtD(r.actual_open_dt) : '—']],
        }[compareModal]
        return (
          <Overlay onClose={()=>setCompareModal(null)}>
            <div style={{ width:680, maxWidth:'94vw', maxHeight:'85vh', overflow:'auto', background:C.cardBg,
              borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
              <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:6 }}>
                <div style={{ fontSize:15, fontWeight:800, color:C.text }}>{m.title} — {list.length} store{list.length===1?'':'s'}</div>
                <button onClick={()=>setCompareModal(null)} style={{ background:'none', border:'none', cursor:'pointer' }}><X size={18} color={C.textMuted}/></button>
              </div>
              <div style={{ fontSize:12, color:C.textSub, marginBottom:4 }}><b>What it means:</b> {m.what}</div>
              <div style={{ fontSize:12, color:C.textSub, marginBottom:12 }}><b>What to do:</b> {m.todo}</div>
              <table style={{ width:'100%', borderCollapse:'collapse', fontSize:12 }}>
                <thead><tr style={{ background:C.headerBg, color:C.textSub, textAlign:'left' }}>
                  {cols.map(([h])=><th key={h} style={{ padding:'6px 9px' }}>{h}</th>)}
                </tr></thead>
                <tbody>
                  {list.map((r,i)=>(
                    <tr key={i}>{cols.map(([h, f])=><td key={h} style={td}>{f(r)}</td>)}</tr>))}
                  {!list.length && <tr><td colSpan={cols.length} style={{ padding:16, textAlign:'center', color:C.textMuted }}>None — in step with the store master.</td></tr>}
                </tbody>
              </table>
            </div>
          </Overlay>)
      })()}
      {popFilter && (() => {
        const c = COLS.find(x => x.key === popFilter.key)
        if (!c) return null
        // options cascade: values present under every OTHER active filter
        // cascading (Table Standard 5.7): the rows the other filters leave, with how many each value has;
        // a value ticked here that the others took away stays (0) so it can be unticked
        const sortKey = new Map(), cnt = new Map()
        enriched.filter(r => matchRow(r) && passCols(r, c.key)).forEach(r => {
          const t = filterText(c.key, r)
          if (!sortKey.has(t)) sortKey.set(t, c.get ? c.get(r) : t)
          cnt.set(t, (cnt.get(t) || 0) + 1)
        })
        ;(colq[c.key]?.sel || []).forEach(t => { if (!sortKey.has(t)) { sortKey.set(t, t); cnt.set(t, 0) } })
        const narrowed = !!q.trim() || Object.entries(colq).some(([k, f]) => k !== c.key && filterActive(f))
        const values = [...sortKey.keys()].sort((a, b) => {
          const x = sortKey.get(a), y = sortKey.get(b)
          const byKey = typeof x === 'number' && typeof y === 'number' ? x - y
            : String(x).localeCompare(String(y), undefined, { numeric: true })
          return byKey || a.localeCompare(b, undefined, { numeric: true })
        })
        return <ColumnFilterPopover label={c.label} numeric={c.align === 'right'} values={values} counts={cnt} narrowed={narrowed} value={colq[c.key]} pos={popFilter}
          onChange={f => setColq(cur => { const n = { ...cur }; if (f) n[c.key] = f; else delete n[c.key]; return n })}
          onClose={() => setPopFilter(null)} />
      })()}
      {bulkOpen && <BulkUpdateModal onClose={()=>setBulkOpen(false)} onApplied={load} />}
      {hoverCard?.kind==='history' && (() => {
        const w = 420, hh = 'min(400px, calc(100vh - 16px))'
        const r = hoverCard.r, hs = hoverCard.hist
        const last = (a, n) => [...(a || [])].reverse().slice(0, n)
        const head = (t) => <div style={{ fontSize:10, fontWeight:800, color:C.textMuted, margin:'8px 0 3px', letterSpacing:0.3 }}>{t}</div>
        const st = STATUS_META[r.status||'ACTIVE'] || STATUS_META.ACTIVE
        return (
          <div ref={hoverRef} style={{ position:'fixed', width:w, maxHeight:hh, overflow:'hidden', zIndex:2000, pointerEvents:'none',
            background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'9px 11px', boxShadow:'0 8px 24px rgba(0,0,0,0.2)' }}>
            <div style={{ display:'flex', alignItems:'center', gap:6 }}>
              <History size={13} color={C.primary} />
              <b style={{ fontSize:12.5, color:C.text }}>{r.st_cd}</b>
              <span style={{ fontSize:11.5, color:C.textMuted, overflow:'hidden', textOverflow:'ellipsis', whiteSpace:'nowrap', flex:1 }}>{r.site_name||''}</span>
              <Pill tone={st.tone}>{st.label}</Pill>
            </div>
            <div style={{ fontSize:11, color:C.textMuted, marginTop:2 }}>
              {r.date_given_count||0} date(s) given · {r.date_change_count||0} changed · {r.remarks_change_count||0} remark change(s)
              {r.first_proposed_dt && <> · 1st {fmtD(r.first_proposed_dt)} → now {fmtD(r.latest_proposed_dt)}</>}
            </div>
            {!hs ? <div style={{ fontSize:12, color:C.textMuted, padding:'14px 0' }}>Loading history…</div>
            : hs.error ? <div style={{ fontSize:12, color:C.red, padding:'14px 0' }}>Could not load history.</div>
            : <>
              {head(`OPENING DATES (latest first${(hs.date_history||[]).length>6?`, 6 of ${hs.date_history.length}`:''})`)}
              {last(hs.date_history, 6).map((h,i)=>(
                <div key={i} style={{ display:'flex', gap:6, fontSize:11.5, padding:'1px 0' }}>
                  <Clock size={11} color={h.changed?C.amber:C.textMuted} style={{ marginTop:2, flexShrink:0 }} />
                  <span><b style={{ color:C.text }}>{fmtD(h.proposed_opening_dt)}</b>
                    {h.changed && h.prev_proposed_dt ? <span style={{ color:C.textMuted }}> (was {fmtD(h.prev_proposed_dt)})</span> : <span style={{ color:C.textMuted }}> (first date)</span>}
                    <span style={{ color:C.textMuted }}> · shared {fmtD(h.share_dt)}</span></span>
                </div>))}
              {!(hs.date_history||[]).length && <div style={{ fontSize:11.5, color:C.textMuted }}>No date history.</div>}
              {head('REMARKS')}
              {last(hs.remark_history, 3).map((h,i)=>(
                <div key={i} style={{ fontSize:11.5, padding:'1px 0' }}>
                  <div style={{ color:C.text, overflow:'hidden', display:'-webkit-box', WebkitLineClamp:2, WebkitBoxOrient:'vertical' }}>{h.remarks}</div>
                  <div style={{ fontSize:10.5, color:C.textMuted }}>{h.changed_by||'—'} · {fmtDT(h.changed_at)}</div>
                </div>))}
              {!(hs.remark_history||[]).length && <div style={{ fontSize:11.5, color:C.textMuted }}>No remarks yet.</div>}
              {head('STATUS')}
              {last(hs.status_history, 3).map((h,i)=>(
                <div key={i} style={{ display:'flex', alignItems:'center', gap:5, fontSize:11, padding:'1px 0' }}>
                  <Pill tone={(STATUS_META[h.prev_status]||STATUS_META.ACTIVE).tone}>{STATUS_META[h.prev_status]?.label||h.prev_status||'—'}</Pill>
                  <span style={{ color:C.textMuted }}>→</span>
                  <Pill tone={(STATUS_META[h.status]||STATUS_META.ACTIVE).tone}>{STATUS_META[h.status]?.label||h.status}</Pill>
                  <span style={{ color:C.textMuted, marginLeft:'auto' }}>{h.changed_by||'—'} · {fmtDT(h.changed_at)}</span>
                </div>))}
              {!(hs.status_history||[]).length && <div style={{ fontSize:11.5, color:C.textMuted }}>No status changes.</div>}
            </>}
            <div style={{ fontSize:10, color:C.textMuted, marginTop:8, borderTop:`1px solid ${C.cardBorder}`, paddingTop:4 }}>
              Click the eye for the full history.
            </div>
          </div>
        )
      })()}
      {hoverCard?.kind==='gap' && (() => {
        const r = hoverCard.r, g = hoverCard.gap, TOP = 12
        const list = (rows, key, col) => (
          <div style={{ flex:1, minWidth:0 }}>
            <div style={{ display:'grid', gridTemplateColumns:'1fr auto auto auto', columnGap:8, fontSize:10, fontWeight:800,
                          color:C.textMuted, padding:'0 0 2px', borderBottom:`1px solid ${C.cardBorder}` }}>
              <span>MAJ_CAT</span><span style={{ textAlign:'right' }}>MBQ</span><span style={{ textAlign:'right' }}>Stk</span>
              <span style={{ textAlign:'right' }}>{key === 'short_q' ? 'Short' : 'Excess'}</span>
            </div>
            {rows.slice(0, TOP).map(m => (
              <div key={m.maj_cat} style={{ display:'grid', gridTemplateColumns:'1fr auto auto auto', columnGap:8, fontSize:11, padding:'1px 0' }}>
                <span style={{ color:C.textSub, overflow:'hidden', textOverflow:'ellipsis', whiteSpace:'nowrap' }}>{m.maj_cat}</span>
                <span style={{ textAlign:'right', color:m.mbq ? C.textSub : C.red }}>{fmtN(m.mbq)}</span>
                <span style={{ textAlign:'right', color:C.textSub }}>{fmtN(m.stock)}</span>
                <b style={{ textAlign:'right', color:col }}>{fmtN(m[key])}</b>
              </div>))}
            {!rows.length && <div style={{ fontSize:11, color:C.textMuted, padding:'4px 0' }}>None.</div>}
            {rows.length > TOP && <div style={{ fontSize:10, color:C.textMuted, marginTop:2 }}>+{rows.length - TOP} more categories</div>}
          </div>)
        const noMbq = g?.excess ? g.excess.filter(m => !m.mbq).length : 0
        return (
          <div ref={hoverRef} style={{ position:'fixed', width:620, maxHeight:'calc(100vh - 16px)', overflow:'hidden', zIndex:2000,
            pointerEvents:'none', background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'8px 11px',
            boxShadow:'0 8px 24px rgba(0,0,0,0.2)' }}>
            <div style={{ fontSize:10, fontWeight:800, color:C.textMuted, letterSpacing:0.3 }}>
              MAJ_CAT-WISE GAP · {r.st_cd} {r.site_name ? `· ${r.site_name}` : ''} · {segments.join(' + ') || 'APP + GM'}</div>
            <div style={{ fontSize:11.5, color:C.text, margin:'3px 0 7px' }}>
              MBQ <b>{fmtN(r.mbq_100)}</b> · Stock <b>{fmtN(r.total_stock)}</b> →
              {' '}Short <b style={{ color:C.red }}>{fmtN(r.short_q)}</b> ({r.short_mj||0} MJ)
              {' '}· Excess <b style={{ color:C.amber }}>{fmtN(r.excess_q)}</b> ({r.excess_mj||0} MJ)
              {' '}· Stk BU <b>{fmtN(r.stock_bu)}</b> · FR BU <b>{r.fr_bu_pct ?? '—'}%</b>
            </div>
            {!g ? <div style={{ fontSize:12, color:C.textMuted, padding:'10px 0' }}>Loading categories…</div>
            : g.error ? <div style={{ fontSize:12, color:C.red, padding:'10px 0' }}>Could not load the category detail.</div>
            : <div style={{ display:'flex', gap:16 }}>
                {list(g.short || [], 'short_q', C.red)}
                {list(g.excess || [], 'excess_q', C.amber)}
              </div>}
            {noMbq > 0 && <div style={{ fontSize:10.5, color:C.textMuted, marginTop:6 }}>
              <span style={{ color:C.red }}>MBQ 0</span> in red = stock in a category with no MBQ (no display set) — all of it counts as excess
              ({noMbq} such categories).</div>}
          </div>)
      })()}
      {hoverCard?.kind==='mbq' && (() => {
        const r = hoverCard.r, g = hoverCard.gap, TOP = 12
        const rows = (g?.all || []).filter(m => m.mbq).slice(0, TOP)
        const withMbq = (g?.all || []).filter(m => m.mbq).length
        return (
          <div ref={hoverRef} style={{ position:'fixed', width:420, maxHeight:'calc(100vh - 16px)', overflow:'hidden', zIndex:2000,
            pointerEvents:'none', background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'8px 11px',
            boxShadow:'0 8px 24px rgba(0,0,0,0.2)' }}>
            <div style={{ fontSize:10, fontWeight:800, color:C.textMuted, letterSpacing:0.3 }}>
              MBQ · {r.st_cd} {r.site_name ? `· ${r.site_name}` : ''} · {segments.join(' + ') || 'APP + GM'}</div>
            <div style={{ fontSize:11.5, color:C.text, margin:'3px 0 7px' }}>
              MBQ 100% <b>{fmtN(r.mbq_100)}</b> · MBQ 110% <b>{fmtN(r.mbq_110 == null ? null : Math.round(r.mbq_110))}</b> · Display <b>{fmtN(r.disp_q)}</b>
              {' '}· Stock <b>{fmtN(r.total_stock)}</b> · FR <b>{r.fill_rate_pct ?? '—'}%</b> · FR BU <b>{r.fr_bu_pct ?? '—'}%</b>
            </div>
            {!g ? <div style={{ fontSize:12, color:C.textMuted, padding:'10px 0' }}>Loading categories…</div>
            : g.error ? <div style={{ fontSize:12, color:C.red, padding:'10px 0' }}>Could not load the category detail.</div>
            : <>
              <div style={{ display:'grid', gridTemplateColumns:'1fr auto auto auto', columnGap:10, fontSize:10, fontWeight:800,
                            color:C.textMuted, paddingBottom:2, borderBottom:`1px solid ${C.cardBorder}` }}>
                <span>MAJ_CAT (biggest MBQ)</span><span style={{ textAlign:'right' }}>MBQ</span>
                <span style={{ textAlign:'right' }}>Stock</span><span style={{ textAlign:'right' }}>FR</span>
              </div>
              {rows.map(m => (
                <div key={m.maj_cat} style={{ display:'grid', gridTemplateColumns:'1fr auto auto auto', columnGap:10, fontSize:11, padding:'1px 0' }}>
                  <span style={{ color:C.textSub, overflow:'hidden', textOverflow:'ellipsis', whiteSpace:'nowrap' }}>{m.maj_cat}</span>
                  <b style={{ textAlign:'right', color:C.text }}>{fmtN(Math.round(m.mbq))}</b>
                  <span style={{ textAlign:'right', color:C.textSub }}>{fmtN(Math.round(m.stock))}</span>
                  <span style={{ textAlign:'right', color:m.fr_pct > 150 ? C.red : m.fr_pct < 80 ? C.amber : C.green }}>{m.fr_pct ?? '—'}%</span>
                </div>))}
              <div style={{ fontSize:10, color:C.textMuted, marginTop:4 }}>
                {withMbq} MAJ_CATs with MBQ{withMbq > TOP ? ` · top ${TOP} shown` : ''} — click for all of them</div>
            </>}
          </div>)
      })()}
      {hoverCard && !['history', 'gap', 'mbq'].includes(hoverCard.kind) && (() => {
        const sloc = Object.entries(hoverCard.r.sloc||{}).filter(([,v])=>v!=null&&v!==0)
        const twoCol = sloc.length > 8                        // long SLOC lists → two columns, half the height
        const w = hoverCard.kind==='chart' ? 420 : hoverCard.kind==='stock' ? (twoCol ? 440 : 260) : 300
        return (
          <div ref={hoverRef} style={{ position:'fixed', width:w, maxHeight:'calc(100vh - 16px)', overflow:'hidden',
            zIndex:2000, pointerEvents:'none',
            background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'8px 10px',
            boxShadow:'0 8px 24px rgba(0,0,0,0.2)' }}>
            {hoverCard.kind==='chart' ? (
              <>
                <div style={{ fontSize:10, fontWeight:700, color:C.textMuted, marginBottom:2 }}>
                  DATE CHANGES · {hoverCard.r.st_cd} · {hoverCard.r.date_given_count||0} given · {hoverCard.r.date_change_count||0} changed
                </div>
                <StoreDateChart history={hoverCard.r.date_history} height={150} />
                <div style={{ marginTop:6, maxHeight:130, overflow:'hidden', borderTop:`1px solid ${C.cardBorder}`, paddingTop:4 }}>
                  {(hoverCard.r.date_history||[]).map((h,i)=>(
                    <div key={i} style={{ display:'flex', justifyContent:'space-between', gap:10, fontSize:11, padding:'1px 0' }}>
                      <b style={{ color:C.text }}>{fmtD(h.proposed_opening_dt)}</b>
                      <span style={{ color:C.textMuted }}>shared {fmtD(h.share_dt)}</span>
                    </div>
                  ))}
                  {!(hoverCard.r.date_history||[]).length && <div style={{ fontSize:11, color:C.textMuted }}>No date history.</div>}
                </div>
              </>
            ) : hoverCard.kind==='remark' ? (
              <>
                <div style={{ fontSize:10, fontWeight:700, color:C.textMuted, marginBottom:3 }}>REMARK · {hoverCard.r.st_cd}</div>
                <div style={{ fontSize:12.5, color:C.text, whiteSpace:'pre-wrap', wordBreak:'break-word' }}>{cleanTxt(hoverCard.r.last_remarks) || '—'}</div>
              </>
            ) : (
              <>
                <div style={{ fontSize:10, fontWeight:700, color:C.textMuted, marginBottom:4 }}>
                  SLOC-WISE · {hoverCard.r.st_cd} · total {fmtN(hoverCard.r.total_stock)}
                </div>
                {sloc.length ? (
                  <div style={{ display:'grid', gridTemplateColumns: twoCol ? '1fr 1fr' : '1fr', columnGap:16 }}>
                    {sloc.map(([k,v])=>(
                      <div key={k} style={{ display:'flex', justifyContent:'space-between', gap:8, fontSize:11.5,
                                            padding:'2px 2px', borderBottom:`1px solid ${C.cardBorder}` }}>
                        <span style={{ color:C.textSub, overflow:'hidden', textOverflow:'ellipsis', whiteSpace:'nowrap' }}>{k.replace('STK_','')}</span>
                        <b style={{ color:C.text }}>{fmtN(v)}</b>
                      </div>
                    ))}
                  </div>
                ) : <div style={{ fontSize:12, color:C.textMuted }}>No live stock.</div>}
              </>
            )}
          </div>
        )
      })()}
      {remarkEdit && (
        <Overlay onClose={()=>setRemarkEdit(null)}>
          <div style={{ width:420, maxWidth:'94vw', background:C.cardBg, borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
            <div style={{ fontSize:15, fontWeight:800, color:C.text, marginBottom:4 }}>Remark · {remarkEdit.st_cd}</div>
            <div style={{ fontSize:11, color:C.textMuted, marginBottom:8 }}>Recorded in history only if it differs from the last remark.</div>
            <textarea autoFocus style={{ ...inputStyle, minHeight:80, resize:'vertical' }} value={remarkEdit.value}
              onChange={e=>setRemarkEdit(s=>({ ...s, value:e.target.value }))} />
            <div style={{ display:'flex', justifyContent:'flex-end', gap:8, marginTop:12 }}>
              <Btn label="Cancel" tone="ghost" onClick={()=>setRemarkEdit(null)} />
              <Btn icon={CheckCircle2} label="Save Remark" tone="primary" onClick={saveRemark} />
            </div>
          </div>
        </Overlay>
      )}
      {layoutEdit && (
        <Overlay onClose={()=>setLayoutEdit(null)}>
          <div style={{ width:420, maxWidth:'94vw', background:C.cardBg, borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
            <div style={{ fontSize:15, fontWeight:800, color:C.text, marginBottom:10 }}>Layout · {layoutEdit.st_cd}</div>
            <label style={{ display:'flex', alignItems:'center', gap:8, fontSize:13, color:C.textSub, marginBottom:12 }}>
              <input type="checkbox" checked={!!layoutEdit.layout_generated}
                onChange={e=>setLayoutEdit(s=>({ ...s, layout_generated:e.target.checked,
                  layout_rec_dt: e.target.checked && !s.layout_rec_dt ? todayIst() : s.layout_rec_dt }))} />
              Layout generated
            </label>
            <Field label="Layout received date">
              <input type="date" style={inputStyle} value={layoutEdit.layout_rec_dt||''}
                onChange={e=>setLayoutEdit(s=>({ ...s, layout_rec_dt:e.target.value }))} />
            </Field>
            <div style={{ display:'flex', justifyContent:'flex-end', gap:8, marginTop:6 }}>
              <Btn label="Cancel" tone="ghost" onClick={()=>setLayoutEdit(null)} />
              <Btn icon={CheckCircle2} label="Save Layout" tone="primary" onClick={saveLayout} />
            </div>
          </div>
        </Overlay>
      )}
      {displayEdit && (
        <Overlay onClose={()=>setDisplayEdit(null)}>
          <div style={{ width:420, maxWidth:'94vw', background:C.cardBg, borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
            <div style={{ fontSize:15, fontWeight:800, color:C.text, marginBottom:10 }}>Display · {displayEdit.st_cd}</div>
            <label style={{ display:'flex', alignItems:'center', gap:8, fontSize:13, color:C.textSub, marginBottom:12 }}>
              <input type="checkbox" checked={!!displayEdit.display_generated}
                onChange={e=>setDisplayEdit(s=>({ ...s, display_generated:e.target.checked,
                  first_disp_dt: e.target.checked && !s.first_disp_dt ? todayIst() : s.first_disp_dt }))} />
              Display shared
            </label>
            <Field label="1st display shared date">
              <input type="date" style={inputStyle} value={displayEdit.first_disp_dt||''}
                onChange={e=>setDisplayEdit(s=>({ ...s, first_disp_dt:e.target.value }))} />
            </Field>
            <div style={{ display:'flex', justifyContent:'flex-end', gap:8, marginTop:6 }}>
              <Btn label="Cancel" tone="ghost" onClick={()=>setDisplayEdit(null)} />
              <Btn icon={CheckCircle2} label="Save Display" tone="primary" onClick={saveDisplay} />
            </div>
          </div>
        </Overlay>
      )}
      {openedPrompt && (
        <Overlay onClose={()=>setOpenedPrompt(null)}>
          <div style={{ width:380, maxWidth:'94vw', background:C.cardBg, borderRadius:12, padding:18, border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
            <div style={{ fontSize:15, fontWeight:800, color:C.text, marginBottom:4 }}>Open store · {openedPrompt.st_cd}</div>
            <div style={{ fontSize:12, color:C.textMuted, marginBottom:10 }}>Marking this store OPENED — please confirm the actual opening date.</div>
            <Field label="Actual open date">
              <input type="date" autoFocus style={inputStyle} value={openedPrompt.actual_open_dt||''}
                onChange={e=>setOpenedPrompt(s=>({ ...s, actual_open_dt:e.target.value }))} />
            </Field>
            <div style={{ display:'flex', justifyContent:'flex-end', gap:8, marginTop:6 }}>
              <Btn label="Cancel" tone="ghost" onClick={()=>setOpenedPrompt(null)} />
              <Btn icon={CheckCircle2} label="Mark Opened" tone="green"
                onClick={()=>changeStatus(openedPrompt.st_cd, 'OPENED', openedPrompt.actual_open_dt)} />
            </div>
          </div>
        </Overlay>
      )}
      {stockView && (
        <DetailModal onClose={()=>setStockView(null)} width={480}
          title={`SLOC-wise stock · ${stockView.st_cd}${stockView.site_name ? ` · ${stockView.site_name}` : ''}`}
          sub={<>Total <b>{fmtN(stockView.total)}</b> · live from the grid for segments {segments.join(' + ') || 'APP + GM'}</>}>
          <GridTable id="sloc" cols={[{ key:'sloc', label:'SLOC' }, { key:'qty', label:'Qty', align:'right', sum:true, fmt: v => <b>{fmtN(v)}</b> }]}
            rows={Object.entries(stockView.sloc||{}).filter(([,v])=>v!=null && v!==0).map(([k, v]) => ({ sloc: k.replace('STK_',''), qty: v }))}
            exportName={`UPC_${stockView.st_cd}_SLOC_stock`} empty="No live stock for this store." />
        </DetailModal>
      )}
      {dateChartView && (
        <DetailModal onClose={()=>setDateChartView(null)} width={680}
          title={`Date-change history · ${dateChartView.st_cd}${dateChartView.site_name ? ` · ${dateChartView.site_name}` : ''}`}
          sub={`1st ${fmtD(dateChartView.first_proposed_dt)} → latest ${fmtD(dateChartView.latest_proposed_dt)} · ${dateChartView.date_given_count||0} given · ${dateChartView.date_change_count||0} changed`}>
          {full => (<>
            <StoreDateChart history={dateChartView.date_history} height={full ? Math.max(260, window.innerHeight - 380) : 240} />
            <div style={{ marginTop:10 }}>
              {(dateChartView.date_history||[]).map((h,i)=>(
                <div key={i} style={{ display:'flex', gap:8, padding:'5px 0', borderBottom:`1px solid ${C.cardBorder}`, fontSize:12 }}>
                  <Clock size={12} color={h.changed?C.amber:C.textMuted} style={{ marginTop:2 }} />
                  <div style={{ flex:1 }}>
                    <b style={{ color:C.text }}>{fmtD(h.proposed_opening_dt)}</b>
                    {h.changed && h.prev_proposed_dt && <span style={{ color:C.textMuted }}> (was {fmtD(h.prev_proposed_dt)})</span>}
                    <span style={{ color:C.textMuted }}> · shared {fmtD(h.share_dt)} · {h.changed_by||'—'} · {fmtDT(h.changed_at)}</span>
                  </div>
                </div>
              ))}
            </div>
          </>)}
        </DetailModal>
      )}
      {report && <GapReportModal initial={report} segments={segments} viewStores={sorted.map(x => x.st_cd)}
                                 onClose={() => setReport(null)}
                                 onStore={(st, tab) => { const x = enriched.find(e => e.st_cd === st); if (x) setGapModal({ r: x, tab }) }} />}
      {gapModal && <GapModal r={gapModal.r} initialTab={gapModal.tab} initialFilters={gapModal.filters} segments={segments} cache={gapCache} onClose={()=>setGapModal(null)}
                             onPlan={st => { setGapModal(null); setExcessScope(st) }} />}
      {excessScope && <ExcessControlModal scope={excessScope} segments={segments} onClose={()=>setExcessScope(null)}
                         stores={[...rows].sort((a, b) => a.st_cd.localeCompare(b.st_cd))} />}
    </div>
    </>
  )
}

// ── Add / Edit modal ──────────────────────────────────────────────────────────
function EditModal({ edit, setEdit, onSave }) {
  const set = (k,v) => setEdit(e => ({ ...e, [k]:v }))
  return (
    <Overlay onClose={()=>setEdit(null)}>
      <div style={{ width:440, maxWidth:'94vw', background:C.cardBg, borderRadius:12, padding:18,
        border:`1px solid ${C.cardBorder}`, maxHeight:'90vh', overflowY:'auto' }} onClick={e=>e.stopPropagation()}>
        <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:12 }}>
          <div style={{ fontSize:15, fontWeight:800, color:C.text }}>
            {edit._isNew ? 'Add Store' : `Edit ${edit.st_cd}`}
          </div>
          <button onClick={()=>setEdit(null)} style={{ background:'none', border:'none', cursor:'pointer' }}><X size={18} color={C.textMuted}/></button>
        </div>
        {edit._isNew && (
          <Field label="ST_CD *">
            <input style={inputStyle} value={edit.st_cd} onChange={e=>set('st_cd', e.target.value)} placeholder="e.g. HK32" />
          </Field>
        )}
        <div style={{ display:'flex', gap:10 }}>
          <div style={{ flex:1 }}><Field label="Proposed opening date">
            <input type="date" style={inputStyle} value={edit.proposed_opening_dt||''} onChange={e=>set('proposed_opening_dt', e.target.value)} />
          </Field></div>
          <div style={{ flex:1 }}><Field label="Share date">
            <input type="date" style={inputStyle} value={edit.share_dt||''} onChange={e=>set('share_dt', e.target.value)} />
          </Field></div>
        </div>
        {!edit._isNew && edit.latest_proposed_dt && (
          <div style={{ fontSize:11, color:C.textMuted, marginTop:-4, marginBottom:8 }}>
            Current latest: {fmtD(edit.latest_proposed_dt)} — a new value appends a change event.
          </div>
        )}
        <Field label="Remarks">
          <textarea style={{ ...inputStyle, minHeight:60, resize:'vertical' }} value={edit.remarks||''}
            onChange={e=>set('remarks', e.target.value)} placeholder="A new remark is recorded in history only if it differs from the last." />
        </Field>
        <div style={{ display:'flex', gap:10 }}>
          <div style={{ flex:1 }}><Field label="Layout received date">
            <input type="date" style={inputStyle} value={edit.layout_rec_dt||''} onChange={e=>set('layout_rec_dt', e.target.value)} />
          </Field></div>
          <div style={{ flex:1 }}><Field label="1st display shared">
            <input type="date" style={inputStyle} value={edit.first_disp_dt||''} onChange={e=>set('first_disp_dt', e.target.value)} />
          </Field></div>
        </div>
        <div style={{ display:'flex', gap:10 }}>
          <div style={{ flex:1 }}><Field label="Status">
            <select style={inputStyle} value={edit.status||'ACTIVE'} onChange={e=>set('status', e.target.value)}>
              {STATUS_ORDER.map(s => <option key={s} value={s}>{STATUS_META[s].label}</option>)}
            </select>
          </Field></div>
          <div style={{ flex:1 }}><Field label="Actual open date">
            <input type="date" style={inputStyle} value={edit.actual_open_dt||''} onChange={e=>set('actual_open_dt', e.target.value)} />
          </Field></div>
        </div>
        <Field label="Priority (number)">
          <input type="number" min="0" step="1" inputMode="numeric" style={inputStyle}
                 value={edit.status_priority||''}
                 onChange={e=>set('status_priority', e.target.value.replace(/[^0-9]/g,''))}
                 placeholder="e.g. 1, 2, 3 …" />
        </Field>
        <label style={{ display:'flex', alignItems:'center', gap:8, fontSize:13, color:C.textSub, margin:'4px 0 2px' }}>
          <input type="checkbox" checked={!!edit.layout_generated} onChange={e=>set('layout_generated', e.target.checked)} />
          Layout generated
        </label>
        <label style={{ display:'flex', alignItems:'center', gap:8, fontSize:13, color:C.textSub, margin:'6px 0 2px' }}>
          <input type="checkbox" checked={!!edit.display_generated} onChange={e=>set('display_generated', e.target.checked)} />
          Display shared
        </label>
        <div style={{ fontSize:11, color:C.textMuted, margin:'0 0 14px 24px' }}>
          Tick <b>Layout generated</b> once the display/planogram layout is prepared (drives the Layout column +
          received date), and <b>Display shared</b> once the store display is first shared (drives the Display
          column + 1st-display date).
        </div>
        <div style={{ display:'flex', justifyContent:'flex-end', gap:8 }}>
          <Btn label="Cancel" tone="ghost" onClick={()=>setEdit(null)} />
          <Btn icon={CheckCircle2} label="Save" tone="primary" onClick={onSave} />
        </div>
      </div>
    </Overlay>
  )
}

// ── Detail drawer (history + SLOC) ─────────────────────────────────────────────
function DetailDrawer({ detail, onClose }) {
  const sloc = Object.entries(detail.sloc||{}).filter(([,v]) => v!=null && v!==0)
  return (
    <Overlay onClose={onClose} align="flex-end">
      <div style={{ width:520, maxWidth:'96vw', height:'100%', background:C.cardBg, padding:18,
        borderLeft:`1px solid ${C.cardBorder}`, overflowY:'auto' }} onClick={e=>e.stopPropagation()}>
        <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:6 }}>
          <div>
            <div style={{ fontSize:16, fontWeight:800, color:C.text }}>{detail.st_cd} · {detail.site_name||'—'}</div>
            <div style={{ fontSize:12, color:C.textMuted }}>{detail.rdc||'—'} / {detail.hub||'—'} · {detail.st_status||''}</div>
          </div>
          <button onClick={onClose} style={{ background:'none', border:'none', cursor:'pointer' }}><X size={18} color={C.textMuted}/></button>
        </div>

        <div style={{ display:'flex', gap:8, flexWrap:'wrap', margin:'10px 0 16px' }}>
          <Tile label="MBQ 100%" value={fmtN(detail.mbq_100)} />
          <Tile label="Total Stock" value={fmtN(detail.total_stock)} />
          <Tile label="Fill Rate" value={detail.fill_rate_pct!=null?`${detail.fill_rate_pct}%`:'—'} />
        </div>

        <SectionTitle icon={CalendarClock} text={`Date history — ${detail.date_given_count||0} given · ${detail.date_change_count||0} changed`} />
        <div style={{ marginBottom:12 }}><StoreDateChart history={detail.date_history} height={170} /></div>
        <div style={{ marginBottom:16 }}>
          {(detail.date_history||[]).map((h,i) => (
            <div key={i} style={{ display:'flex', gap:10, padding:'6px 0', borderBottom:`1px solid ${C.cardBorder}` }}>
              <Clock size={13} color={h.changed?C.amber:C.textMuted} style={{ marginTop:2 }} />
              <div style={{ flex:1 }}>
                <div style={{ fontSize:13, color:C.text }}>
                  <b>{fmtD(h.proposed_opening_dt)}</b>
                  {h.changed && h.prev_proposed_dt && <span style={{ color:C.textMuted }}> (was {fmtD(h.prev_proposed_dt)})</span>}
                  {h.changed && <span style={{ marginLeft:6 }}><Pill tone="warn">changed</Pill></span>}
                </div>
                <div style={{ fontSize:11, color:C.textMuted }}>
                  shared {fmtD(h.share_dt)} · {h.source} · {h.changed_by||'—'} · {fmtDT(h.changed_at)}
                </div>
              </div>
            </div>
          ))}
          {!(detail.date_history||[]).length && <Empty />}
        </div>

        <SectionTitle icon={History} text={`Remark history — ${detail.remarks_change_count||0} change(s)`} />
        <div style={{ marginBottom:16 }}>
          {(detail.remark_history||[]).map((h,i) => (
            <div key={i} style={{ padding:'6px 0', borderBottom:`1px solid ${C.cardBorder}` }}>
              <div style={{ fontSize:13, color:C.text }}>{h.remarks}</div>
              <div style={{ fontSize:11, color:C.textMuted }}>{h.source} · {h.changed_by||'—'} · {fmtDT(h.changed_at)}</div>
            </div>
          ))}
          {!(detail.remark_history||[]).length && <Empty />}
        </div>

        <SectionTitle icon={History} text={`Status history — ${(detail.status_history||[]).length} change(s)`} />
        <div style={{ marginBottom:16 }}>
          {(detail.status_history||[]).map((h,i) => (
            <div key={i} style={{ display:'flex', alignItems:'center', gap:8, padding:'6px 0', borderBottom:`1px solid ${C.cardBorder}` }}>
              <Pill tone={(STATUS_META[h.prev_status]||STATUS_META.ACTIVE).tone}>{STATUS_META[h.prev_status]?.label||h.prev_status||'—'}</Pill>
              <span style={{ color:C.textMuted }}>→</span>
              <Pill tone={(STATUS_META[h.status]||STATUS_META.ACTIVE).tone}>{STATUS_META[h.status]?.label||h.status}</Pill>
              <span style={{ fontSize:11, color:C.textMuted, marginLeft:'auto' }}>{h.changed_by||'—'} · {fmtDT(h.changed_at)}</span>
            </div>
          ))}
          {!(detail.status_history||[]).length && <Empty text="No status changes yet." />}
        </div>

        <SectionTitle icon={Store} text={`SLOC-wise stock${detail.metric_dt?` (as of ${fmtD(detail.metric_dt)})`:''}`} />
        <div style={{ display:'flex', flexWrap:'wrap', gap:6 }}>
          {sloc.map(([k,v]) => (
            <div key={k} style={{ background:C.statBg||C.grayBg, borderRadius:6, padding:'5px 9px', fontSize:12 }}>
              <span style={{ color:C.textMuted }}>{k.replace('STK_','')}</span>{' '}
              <b style={{ color:C.text }}>{fmtN(v)}</b>
            </div>
          ))}
          {!sloc.length && <Empty text="No live stock for this store." />}
        </div>
      </div>
    </Overlay>
  )
}

const SectionTitle = ({ icon:Icon, text }) => (
  <div style={{ display:'flex', alignItems:'center', gap:6, fontSize:12, fontWeight:700, color:C.textSub, margin:'4px 0 6px' }}>
    <Icon size={14} color={C.primary} />{text}
  </div>
)
const Empty = ({ text='No history yet.' }) => <div style={{ fontSize:12, color:C.textMuted, padding:'6px 0' }}>{text}</div>

// ── Bulk update: layout / display / remarks from one sheet ─────────────────────
function BulkUpdateModal({ onClose, onApplied }) {
  const fileRef = useRef()
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState(null)   // { ok, message, data, file }

  const template = async () => {
    try { const r = await upcTrackAPI.bulkTemplate(); dl(r.data, `upc_bulk_update_${todayIst()}.xlsx`) }
    catch { /* the API layer already shows the error */ }
  }
  const upload = async (e) => {
    const f = e.target.files?.[0]; if (!f) return
    const fd = new FormData(); fd.append('file', f)
    setBusy(true); setRes(null)
    try {
      const r = await upcTrackAPI.bulkUpload(fd)
      const ok = !!r.data?.success
      setRes({ ok, message: r.data?.message, data: r.data?.data, file: f.name })
      if (ok) { toast.success(r.data?.message || 'Bulk update saved'); onApplied?.() }
    } catch (er) {
      setRes({ ok: false, message: errMsg(er, 'Upload failed'), data: null, file: f.name })
    } finally { setBusy(false); if (fileRef.current) fileRef.current.value = '' }
  }
  const step = (n, title, body) => (
    <div style={{ display:'flex', gap:10, marginBottom:12 }}>
      <div style={{ width:22, height:22, borderRadius:11, background:C.primary, color:'#fff', fontSize:12, fontWeight:800,
        display:'flex', alignItems:'center', justifyContent:'center', flexShrink:0 }}>{n}</div>
      <div style={{ flex:1 }}><div style={{ fontSize:13, fontWeight:700, color:C.text, marginBottom:4 }}>{title}</div>{body}</div>
    </div>
  )
  const d = res?.data
  return (
    <Overlay onClose={busy ? undefined : onClose}>
      <div style={{ width:560, maxWidth:'95vw', maxHeight:'90vh', overflowY:'auto', background:C.cardBg, borderRadius:12, padding:18,
        border:`1px solid ${C.cardBorder}` }} onClick={e=>e.stopPropagation()}>
        <div style={{ display:'flex', justifyContent:'space-between', alignItems:'center', marginBottom:4 }}>
          <div style={{ fontSize:16, fontWeight:800, color:C.text }}>Bulk update — Layout · Display · Remarks</div>
          <button onClick={onClose} disabled={busy} style={{ background:'none', border:'none', cursor:'pointer' }}><X size={18} color={C.textMuted}/></button>
        </div>
        <div style={{ fontSize:12, color:C.textMuted, marginBottom:14 }}>
          Update many stores at once instead of clicking each Layout / Display / Last Remark cell.
        </div>
        {step(1, 'Download the sheet', <>
          <div style={{ fontSize:12, color:C.textSub, marginBottom:6 }}>Pre-filled with every tracked store's current values.</div>
          <Btn icon={FileDown} label="Download bulk sheet" tone="ghost" small onClick={template} />
        </>)}
        {step(2, 'Edit only what changed', (
          <ul style={{ margin:0, paddingLeft:16, fontSize:12, color:C.textSub, lineHeight:1.55 }}>
            <li><b>LAYOUT_GENERATED</b> / <b>DISPLAY_SHARED</b>: Y or N. Y with no date fills today's date if the store has none.</li>
            <li><b>LAYOUT_REC_DATE</b> / <b>FIRST_DISPLAY_DATE</b>: a date here counts as Y.</li>
            <li><b>REMARKS</b>: recorded in remark history only when the text changes.</li>
            <li>Blank cells leave the value as is. Delete rows you don't need.</li>
          </ul>))}
        {step(3, 'Upload', <>
          <div style={{ fontSize:12, color:C.textSub, marginBottom:6 }}>
            The whole sheet is checked first — if any row has an error, <b>nothing</b> is saved and the rows are listed below.
          </div>
          <input ref={fileRef} type="file" accept=".xlsx" hidden onChange={upload} />
          <Btn icon={Upload} label={busy ? 'Uploading…' : 'Choose file & upload'} tone="primary" small disabled={busy}
               onClick={()=>fileRef.current?.click()} />
        </>)}
        {res && (
          <div style={{ marginTop:6, border:`1px solid ${res.ok?C.greenBd:C.redBd}`, background:res.ok?C.greenBg:C.redBg,
            borderRadius:8, padding:'10px 12px' }}>
            <div style={{ display:'flex', alignItems:'center', gap:6, fontSize:12.5, fontWeight:700, color:res.ok?C.green:C.red }}>
              {res.ok ? <CheckCircle2 size={14}/> : <AlertTriangle size={14}/>} {res.message}
            </div>
            <div style={{ fontSize:11, color:C.textMuted, marginTop:2 }}>{res.file}{d ? ` · ${d.rows} row(s) read${d.skipped ? `, ${d.skipped} blank skipped` : ''}` : ''}</div>
            {d?.applied && (
              <div style={{ display:'flex', gap:8, flexWrap:'wrap', marginTop:8 }}>
                {[['Stores updated', d.stores], ['Layout', d.layout_updated], ['Display', d.display_updated],
                  ['Remarks', d.remarks_changed], ['Unchanged', d.unchanged]].map(([l, v]) => (
                  <div key={l} style={{ background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:6, padding:'4px 10px' }}>
                    <div style={{ fontSize:10, color:C.textMuted, fontWeight:700 }}>{l}</div>
                    <div style={{ fontSize:15, fontWeight:800, color:C.text }}>{v}</div>
                  </div>))}
              </div>)}
            {!!d?.errors?.length && (
              <div style={{ marginTop:8, maxHeight:180, overflowY:'auto', background:C.cardBg, border:`1px solid ${C.cardBorder}`,
                borderRadius:6, padding:'6px 9px', fontSize:11.5, color:C.text }}>
                {d.errors.map((er, i) => <div key={i} style={{ padding:'1px 0' }}>• {er}</div>)}
                {d.error_count > d.errors.length && <div style={{ color:C.textMuted }}>… and {d.error_count - d.errors.length} more</div>}
              </div>)}
          </div>
        )}
      </div>
    </Overlay>
  )
}

// ── Detail modal: any clicked value opens here; full-screen toggle; Esc closes.
// `children` may be a function (full) => node, for content that grows when full.
function DetailModal({ title, sub, onClose, width = 760, actions, children }) {
  const [full, setFull] = useState(false)
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return (
    <Overlay onClose={onClose}>
      <div onClick={e=>e.stopPropagation()}
        style={{ width: full ? '100vw' : width, maxWidth: full ? '100vw' : '96vw',
                 height: full ? '100vh' : 'auto', maxHeight: full ? '100vh' : '90vh',
                 borderRadius: full ? 0 : 12, display:'flex', flexDirection:'column', boxSizing:'border-box',
                 background:C.cardBg, border:`1px solid ${C.cardBorder}`, padding:16 }}>
        <div style={{ display:'flex', alignItems:'center', gap:6, marginBottom:8 }}>
          <div style={{ flex:1, minWidth:0 }}>
            <div style={{ fontSize:15, fontWeight:800, color:C.text }}>{title}</div>
            {sub && <div style={{ fontSize:12, color:C.textMuted }}>{sub}</div>}
          </div>
          {actions}
          <MiniBtn icon={full ? Minimize2 : Maximize2} title={full ? 'Exit full screen' : 'Full screen'} onClick={()=>setFull(f=>!f)} />
          <MiniBtn icon={X} title="Close (Esc)" onClick={onClose} />
        </div>
        <div style={{ flex:1, minHeight:0, overflow:'auto' }}>{typeof children === 'function' ? children(full) : children}</div>
      </div>
    </Overlay>
  )
}

// ── Popup tables = the shared ARS table (GhTable, docs/obsidian/Table Standard.md): search,
// cascading column filters with chips, natural sort, Columns (show / hide / find / move),
// resize + Autofit, frozen first column, TOTAL row, Display (rows, text, numbers in k,
// headers, long text, zebra, lines, height), full screen, Export ▾ (with the Export tick),
// Reset. Each table's layout is kept in this browser under upcTracking.table.<id>.
const UPC_TABLE_PREFS = 'upcTracking.table.'
const nfmt = (v) => fmtN(v == null ? null : Math.round(v))
const plainNum = (f) => f === nfmt || f === fmtN

// a cell with a hover card (what the column's hover(row) draws), kept inside the window
function HoverCell({ card, children }) {
  const [at, setAt] = useState(null)
  const ref = useRef()
  useLayoutEffect(() => {
    const el = ref.current
    if (!el || !at) return
    const { width: w, height: h } = el.getBoundingClientRect()
    let left = at.x + 14, top = at.y + 14
    if (left + w > window.innerWidth - 8) left = at.x - 14 - w
    if (top + h > window.innerHeight - 8) top = at.y - 14 - h
    el.style.left = `${Math.max(8, left)}px`; el.style.top = `${Math.max(8, Math.min(top, window.innerHeight - 8 - h))}px`
  })
  const put = (e) => setAt({ x: e.clientX, y: e.clientY })
  return (
    <span style={{ textDecoration:'underline dotted', cursor:'help' }} onMouseEnter={put} onMouseMove={put} onMouseLeave={() => setAt(null)}>
      {children}
      {at && createPortal(
        <div ref={ref} style={{ position:'fixed', left:at.x + 14, top:at.y + 14, zIndex:2000, pointerEvents:'none', maxWidth:'min(860px, calc(100vw - 16px))',
          maxHeight:'calc(100vh - 16px)', overflow:'hidden', background:C.cardBg, border:`1px solid ${C.cardBorder}`, borderRadius:8,
          padding:'8px 11px', boxShadow:'0 8px 24px rgba(0,0,0,0.2)', fontSize:11.5, color:C.text, textTransform:'none',
          fontWeight:400, textAlign:'left', whiteSpace:'normal' }}>{card()}</div>,
        document.body)}
    </span>
  )
}

// GridTable: the page's popup tables on GhTable.
// cols: [{ key, label, tip?, fmt?(v,r), text?(v,r) (search / filter / CSV text), align?, sum?, hover?(r), w? }]
// A plain number column (no fmt, or fmt = nfmt / fmtN) follows Display › Numbers; a column with
// its own fmt keeps its look. filters / search: optional, held by the caller (shared by tabs).
function GridTable({ id, cols, rows, onRow, empty = 'Nothing to show.', exportName = 'table', note, defaultHidden = [],
                     filters, onFilters, search, onSearch, defaultSort, maxHeight = '60vh' }) {
  const columns = useMemo(() => cols.map(c => {
    const own = c.fmt && !plainNum(c.fmt)
    const body = (r) => (own ? c.fmt(r[c.key], r) : c.align === 'right' ? <Fig v={r[c.key]} /> : (r[c.key] ?? ''))
    return {
      key: c.key, label: c.label, tip: c.tip, w: c.w, align: c.align === 'right' ? 'right' : undefined,
      value: c.text ? (r => c.text(r[c.key], r)) : (r => r[c.key]),
      ...(c.text ? { sortValue: r => r[c.key] } : {}),
      // a 0 / blank cell has no hover (Table Standard: plain text, no card, no dotted underline)
      ...(own || c.hover ? { render: r => (c.hover && !(r[c.key] == null || r[c.key] === '' || r[c.key] === 0)
        ? <HoverCell card={() => c.hover(r)}>{body(r)}</HoverCell> : body(r)) } : {}),
    }
  }), [cols])
  const summed = cols.some(c => c.sum)
  const totals = useCallback((shown) => Object.fromEntries(cols.map((c, i) => [c.key,
    i === 0 ? `Total (${shown.length.toLocaleString('en-IN')})`
      : c.sum ? <Fig v={shown.reduce((a, r) => a + (Number(r[c.key]) || 0), 0)} /> : ''])), [cols])
  return (
    <GhTable id={id} prefsPrefix={UPC_TABLE_PREFS} exportPage={UPC_PAGE} rows={rows} columns={columns}
      onRowClick={onRow} emptyText={empty} csvName={exportName} totals={summed ? totals : undefined}
      toolbar={note} defaultHidden={defaultHidden} defaultSort={defaultSort} maxHeight={maxHeight}
      filters={filters} onFilters={onFilters} search={search} onSearch={onSearch} stickyFirst />
  )
}

// ── MAJ_CAT popup (MBQ / Short / Excess clicked) and the Short / Excess report ──────────
// SEG / DIV / SUB_DIV / SSN are boxes above the table (not columns): they filter the rows,
// each lists what the other boxes, the table's column filters and its search leave, with counts.
const GAP_HIER = [['seg', 'SEG'], ['div', 'DIV'], ['sub_div', 'SUB_DIV'], ['ssn', 'SSN']]
const GAP_SORT = { all: 'mbq', excess: 'excess_q', short: 'short_q' }
const MSA_REVIEW_VIEW = 'PAGE_MSA_ALLOC_REVIEW'
const STOCK_TABLE = { exportPage: UPC_PAGE, prefsPrefix: UPC_TABLE_PREFS, stickyFirst: true }
const pctOf = (v, t) => (t ? `${Math.round(v / t * 1000) / 10}%` : '')
const hv = (v) => (v == null || v === '' ? '(blank)' : String(v))
const passHier = (m, hier) => GAP_HIER.every(([k]) => !hier?.[k] || hv(m[k]) === hier[k])
const hierText = (m) => [m.seg, m.div, m.sub_div].filter(Boolean).join(' › ') + (m.ssn ? ` · SSN ${m.ssn}` : '')
// the table's own column filters and search (held by the caller), checked on a row
const passTable = (m, filters, q, cols) =>
  Object.entries(filters || {}).every(([k, f]) => !filterActive(f) || passColumn(f, m[k]))
  && (!q || !q.trim() || matchGlobal(q, cols.map(c => m[c.key])))

// MSA vs Alloc Review of a MAJ_CAT — with a store: only that store listed (only=1) and its options
// open; Back returns to `back` (the popup / report it was opened from)
const msaReviewHref = (mc, st, back) =>
  `/reports/msa-alloc?mc=${encodeURIComponent(mc)}${st ? `&st=${encodeURIComponent(st)}&only=1` : ''}&back=${encodeURIComponent(back)}`

function HierBoxes({ rows, hier, setHier, pass = () => true }) {
  const box = { ...inputStyle, width:'auto', minWidth:96, maxWidth:190, padding:'3px 6px', fontSize:12 }
  return (<>
    {GAP_HIER.map(([k, l]) => {
      const pool = rows.filter(m => pass(m) && GAP_HIER.every(([o]) => o === k || !hier[o] || hv(m[o]) === hier[o]))
      const counts = countChoices(pool, m => hv(m[k]))
      if (hier[k] && !counts.has(hier[k])) counts.set(hier[k], 0)
      const values = [...counts.keys()].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))
      return (
        <select key={k} value={hier[k] || ''} onChange={e => setHier(h => ({ ...h, [k]: e.target.value }))} style={box}
                title={`${l}: only the MAJ_CATs of this ${l} — counts follow the other boxes, the column filters and the search`}>
          <option value="">{l}: all ({pool.length.toLocaleString('en-IN')})</option>
          {values.map(v => <option key={v} value={v}>{v} ({(counts.get(v) || 0).toLocaleString('en-IN')})</option>)}
        </select>)
    })}
    {GAP_HIER.some(([k]) => hier[k]) &&
      <Btn icon={X} label="Clear" tone="ghost" small title="Clear SEG / DIV / SUB_DIV / SSN" onClick={() => setHier({})} />}
  </>)
}

// where a MAJ_CAT's stock is: its grid SLOCs (STK_TTL = their sum) grouped by what they are
// (Data Validation › Store Sloc Validation categories), stop steps first
function stockWhere(m, kinds) {
  const of = kinds?.of || {}
  const list = kinds?.list || []
  const ent = Object.entries(m.sloc || {}).sort((a, b) => b[1] - a[1])
  const known = new Set(list.map(k => k.code))
  const groups = list.map(k => ({ ...k, items: ent.filter(([s]) => of[s] === k.code) }))
  const rest = ent.filter(([s]) => !known.has(of[s]))
  if (rest.length) groups.push({ code: 'OTHER', label: 'Other', step: null, items: rest })
  return groups.filter(g => g.items.length).map(g => ({ ...g, qty: g.items.reduce((a, [, v]) => a + v, 0) }))
}
const stepText = (step) => (step ? `step ${step} — can stop` : 'left the RDC')

// hover / window: a MAJ_CAT's stock by SLOC category, and (popup) by SLOC within each
function stockDetail(m, kinds, st) {
  const groups = m.sloc ? stockWhere(m, kinds)
    : (kinds?.list || []).filter(k => m[`k_${k.code}`]).map(k => ({ ...k, qty: m[`k_${k.code}`], items: [] }))
  const tot = m.stock || 0
  const rows = [], mark = {}
  groups.forEach(g => {
    mark[rows.length] = 'bg-slate-50 font-semibold'
    rows.push([g.label, stepText(g.step), nfmt(g.qty), pctOf(g.qty, tot)])
    g.items.forEach(([s, v]) => rows.push([<span key={s} className="pl-3 text-gray-600">{s}</span>, '', nfmt(v), pctOf(v, tot)]))
  })
  const flat = m.sloc ? groups.flatMap(g => g.items.map(([s, v]) => ({ where: g.label, step: stepText(g.step), sloc: s, qty: v })))
    : groups.map(g => ({ where: g.label, step: stepText(g.step), sloc: '', qty: g.qty }))
  return {
    title: `Where the stock is · ${m.maj_cat} · ${st}`,
    sub: `Stock ${nfmt(tot)} = the grid's SLOC columns, grouped as in Data Validation › Store Sloc Validation`,
    head: ['Where / SLOC', 'Stop', 'Qty', '% of stock'], rows, mark, right: new Set([2, 3]),
    total: ['Total', '', nfmt(tot), tot ? '100%' : ''], empty: 'No stock in any SLOC.',
    table: {
      id: 'gap-stock-sloc', csvName: `UPC_${st}_${m.maj_cat}_stock_by_SLOC`, emptyText: 'No stock in any SLOC.',
      columns: [{ key: 'where', label: 'Where' }, { key: 'step', label: 'Stop' }, { key: 'sloc', label: 'SLOC' },
        { key: 'qty', label: 'Qty', align: 'right' },
        { key: 'pct', label: '% of stock', align: 'right', value: r => (tot ? Math.round(r.qty / tot * 1000) / 10 : null),
          render: r => pctOf(r.qty, tot) }],
      rows: flat,
      totals: (shown) => ({ where: `Total (${shown.length})`, qty: <Fig v={shown.reduce((a, x) => a + x.qty, 0)} /> }),
    },
  }
}

// figure cells shared by the popup and the report
const figCell = (color, bold) => (v) => (v ? <span style={{ color, fontWeight: bold ? 800 : 500 }}><Fig v={v} /></span>
  : <span style={{ color: C.textMuted }}>0</span>)
const frCell = (v) => (v == null ? '—' : <span style={{ color: v > 150 ? C.red : v < 80 ? C.amber : C.green }}>{v}%</span>)

function GapModal({ r, segments, cache, onClose, onPlan, initialTab = 'excess', initialFilters }) {
  const navigate = useNavigate()
  const canMsa = useAuthStore(s => s.can)(MSA_REVIEW_VIEW, 'VIEW')
  const key = `${r.st_cd}|${segments.join(',')}`
  const [g, setG] = useState(cache.current.get(key) || null)
  const [tab, setTab] = useState(initialTab)
  // held here, not in the table, so they stay when the tab changes
  const [hier, setHier] = useState(() => Object.fromEntries(GAP_HIER.map(([k]) => [k, initialFilters?.[k] || ''])))
  const [filters, setFilters] = useState({})
  const [q, setQ] = useState('')
  useEffect(() => {
    if (g) return
    upcTrackAPI.mj(r.st_cd, segments)
      .then(res => { const d = res.data?.data || {}; cache.current.set(key, d); setG(d) })
      .catch(() => setG({ error: true }))
  }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const kinds = g?.sloc_kinds
  // each MAJ_CAT also gets its stock per SLOC category (columns hidden until shown)
  const data = useMemo(() => {
    const add = (list) => (list || []).map(m => {
      const o = { ...m }
      stockWhere(m, kinds).forEach(x => { o[`k_${x.code}`] = x.qty })
      return o
    })
    return { all: add(g?.all), excess: add(g?.excess), short: add(g?.short) }
  }, [g, kinds])

  // back from MSA vs Alloc Review lands here again: this store, tab, segments and SEG … SSN picks
  const backHref = () => {
    const p = new URLSearchParams({ gap: r.st_cd, gtab: tab })
    if (segments.join(',') !== 'APP,GM') p.set('segs', segments.join(','))
    GAP_HIER.forEach(([k]) => { if (hier[k]) p.set(k, hier[k]) })
    return `/reports/upc-tracking?${p.toString()}`
  }
  const openMsa = (e, mc) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return       // new tab / window: let the link do it
    e.preventDefault(); e.stopPropagation()
    navigate(msaReviewHref(mc, r.st_cd, backHref()))
  }
  const strong = (k) => GAP_SORT[tab] === k
  const catCols = (kinds?.list || []).map(k => ({
    key: `k_${k.code}`, label: k.label, align: 'right', sum: true, fmt: nfmt,
    tip: `Stock in the ${k.label} SLOCs (${stepText(k.step)}) — Data Validation › Store Sloc Validation`,
  }))
  const cols = [
    { key:'maj_cat', label:'MAJ_CAT', fmt: (v, m) => (canMsa ? (
      <a href={msaReviewHref(v, r.st_cd, backHref())} onClick={e => openMsa(e, v)}
         title={`${hierText(m)}\nMSA vs Alloc Review › ${v}, only store ${r.st_cd}: MSA stock, need, what was sent and why not. Ctrl-click opens a new tab.`}
         style={{ color:C.primary, textDecoration:'none', display:'inline-flex', alignItems:'center', gap:3, fontWeight:600 }}>
        {v}<Scale size={10} /></a>) : <span title={hierText(m)}>{v}</span>) },
    { key:'mbq', label:'MBQ', align:'right', sum:true,
      fmt: v => (v ? <b style={{ fontWeight: strong('mbq') ? 800 : 600 }}><Fig v={v} /></b> : <span style={{ color:C.red }}>0</span>) },
    { key:'stock', label:'Stock', align:'right', sum:true, tip:'Hover: where the stock is, SLOC-wise · click: as a table',
      fmt: (v, m) => (
        <DetailHover detail={stockDetail(m, kinds, r.st_cd)} tableProps={STOCK_TABLE}
                     className="border-b border-dotted border-gray-400 hover:text-indigo-600"><Fig v={v} /></DetailHover>) },
    { key:'short_q', label:'Short', align:'right', sum:true, fmt: figCell(C.red, strong('short_q')) },
    { key:'excess_q', label:'Excess', align:'right', sum:true, fmt: figCell(C.amber, strong('excess_q')) },
    { key:'stock_bu', label:'Stk BU', align:'right', sum:true, fmt:nfmt, tip:'Stock up to MBQ (MIN of stock and MBQ)' },
    { key:'fr_pct', label:'FR %', align:'right', tip:'Stock ÷ MBQ', fmt: frCell },
    ...catCols,
  ]
  const pass = (m) => passTable(m, filters, q, cols)
  const rows = (data[tab] || []).filter(m => passHier(m, hier))
  const tabCount = (k) => (g ? (data[k] || []).filter(m => passHier(m, hier) && pass(m)).length : '…')

  return (
    <DetailModal onClose={onClose} width={900}
      title={`${tab === 'all' ? 'MBQ by MAJ_CAT' : 'MAJ_CAT-wise gap'} · ${r.st_cd}${r.site_name ? ` · ${r.site_name}` : ''}`}
      sub={<>MBQ <b>{fmtN(r.mbq_100)}</b> · Stock <b>{fmtN(r.total_stock)}</b> · Short <b style={{ color:C.red }}>{fmtN(r.short_q)}</b>
        {' '}· Excess <b style={{ color:C.amber }}>{fmtN(r.excess_q)}</b> · Stk BU <b>{fmtN(r.stock_bu)}</b> · FR BU <b>{r.fr_bu_pct ?? '—'}%</b>
        {' '}· segments {segments.join(' + ') || 'APP + GM'}</>}
      actions={<Btn icon={Scissors} label="Excess control plan" tone="ghost" small onClick={() => onPlan(r.st_cd)}
                    title="What to stop for this store: pending allocation → DO/STO → PRD at RDC" />}>
      <div style={{ display:'flex', gap:6, alignItems:'center', marginBottom:6, flexWrap:'wrap' }}>
        {[['all', 'All MAJ_CAT'], ['excess', 'Excess'], ['short', 'Short']].map(([k, l]) => (
          <Btn key={k} label={`${l} (${tabCount(k)})`} tone={tab === k ? 'primary' : 'ghost'} small onClick={() => setTab(k)} />))}
        <span style={{ width:10 }} />
        {g && !g.error && <HierBoxes rows={data[tab] || []} hier={hier} setHier={setHier} pass={pass} />}
        <span style={{ fontSize:11, color:C.textMuted, marginLeft:'auto' }}>
          {tab === 'excess' ? 'MBQ 0 in red = no display set, so all of its stock counts as excess'
            : tab === 'short' ? 'MBQ − stock, per MAJ_CAT' : 'Every MAJ_CAT in the selected segments, biggest MBQ first'}
          {canMsa ? ` · MAJ_CAT opens MSA vs Alloc Review for ${r.st_cd} only` : ''} · hover Stock: where it is</span>
      </div>
      {!g ? <div style={{ padding:20, color:C.textMuted }}>Loading…</div>
        : g.error ? <div style={{ padding:20, color:C.red }}>Could not load the category detail.</div>
        : <GridTable key={tab} id="gap-mj-v2" cols={cols} rows={rows} exportName={`UPC_${r.st_cd}_${tab}_by_MAJ_CAT`}
                     defaultHidden={catCols.map(c => c.key)} defaultSort={{ key: GAP_SORT[tab], dir: 'desc' }}
                     filters={filters} onFilters={setFilters} search={q} onSearch={setQ} maxHeight="58vh"
                     empty={tab === 'all' ? 'No MAJ_CAT in the selected segments.' : `No MAJ_CAT ${tab === 'short' ? 'short' : 'in excess'}.`} />}
    </DetailModal>
  )
}

// ── Short / Excess report: store × MAJ_CAT, what to send and what to stop ──────────────
const REP_TABS = [['all', 'All'], ['short', 'Short — send'], ['excess', 'Excess — stop']]
const REP_VIEWS = [['rows', 'Store × MAJ_CAT'], ['stores', 'By store'], ['mj', 'By MAJ_CAT']]
const REP_SORT = { all: null, short: 'short_q', excess: 'can_stop' }
const ACT_TONE = { 'Send more': C.red, 'Stop in pipeline': C.amber, 'Excess left RDC': C.textSub, 'Balanced': C.green }
const REP_SUMS = ['mbq', 'stock', 'short_q', 'excess_q', 'stock_bu', 'can_stop', 'left_rdc']

// the report's rows summed by store or by MAJ_CAT (the filters and tab already applied)
function repGroup(list, keyOf, head) {
  const m = new Map()
  list.forEach(x => {
    const k = keyOf(x)
    let a = m.get(k)
    if (!a) { a = { ...head(x), n: 0, short_n: 0, excess_n: 0, ...Object.fromEntries(REP_SUMS.map(f => [f, 0])) }; m.set(k, a) }
    a.n += 1
    REP_SUMS.forEach(f => { a[f] += x[f] || 0 })
    a.short_n += x.short_q > 0
    a.excess_n += x.excess_q > 0
  })
  return [...m.values()].map(a => ({ ...a, fr_bu_pct: a.mbq ? Math.round(a.stock_bu / a.mbq * 1000) / 10 : null }))
}

function GapReportModal({ segments, viewStores, initial, onClose, onStore }) {
  const canExport = useCanExport()
  const navigate = useNavigate()
  const canMsa = useAuthStore(s => s.can)(MSA_REVIEW_VIEW, 'VIEW')
  const [scope, setScope] = useState(initial?.scope === 'open' ? 'open' : 'view')   // view = the stores in the page's view
  const [tab, setTab] = useState(initial?.tab || 'all')
  const [view, setView] = useState(initial?.view || 'rows')
  const [hier, setHier] = useState(() => Object.fromEntries(GAP_HIER.map(([k]) => [k, initial?.hier?.[k] || ''])))
  const [filters, setFilters] = useState({})
  const [q, setQ] = useState('')
  const [rep, setRep] = useState(null)
  const [busy, setBusy] = useState(false)
  const storesKey = scope === 'view' ? viewStores.join(',') : null
  const params = { segments: segments.join(','), ...(storesKey != null ? { stores: storesKey } : {}) }
  useEffect(() => {
    let live = true
    setRep(null)
    upcTrackAPI.gapReport(params)
      .then(res => { if (live) setRep(res.data?.data || {}) })
      .catch(e => { if (live) setRep({ error: errMsg(e, 'Could not build the report') }) })
    return () => { live = false }
  }, [storesKey, segments.join(',')]) // eslint-disable-line react-hooks/exhaustive-deps
  const cats = rep?.sloc_kinds || []
  const kinds = { list: cats }
  const xlsx = async () => {
    setBusy(true)
    try { const res = await upcTrackAPI.gapReportXlsx(params); dl(res.data, `UPC_Short_Excess_${todayIst()}.xlsx`) }
    catch (e) { toast.error(errMsg(e, 'Excel failed')) }
    finally { setBusy(false) }
  }
  const backHref = () => {
    const p = new URLSearchParams({ rep: '1', rtab: tab, rview: view, rscope: scope })
    if (segments.join(',') !== 'APP,GM') p.set('segs', segments.join(','))
    GAP_HIER.forEach(([k]) => { if (hier[k]) p.set(k, hier[k]) })
    return `/reports/upc-tracking?${p.toString()}`
  }
  const openMsa = (e, href) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button) return
    e.preventDefault(); e.stopPropagation()
    navigate(href)
  }
  const mcLink = (mc, st, m) => (canMsa ? (
    <a href={msaReviewHref(mc, st, backHref())} onClick={e => openMsa(e, msaReviewHref(mc, st, backHref()))}
       title={`${hierText(m)}\nMSA vs Alloc Review › ${mc}${st ? `, only store ${st}` : ''}. Ctrl-click opens a new tab.`}
       style={{ color:C.primary, textDecoration:'none', display:'inline-flex', alignItems:'center', gap:3, fontWeight:600 }}>
      {mc}<Scale size={10} /></a>) : <span title={hierText(m)}>{mc}</span>)
  const stLink = (st) => (
    <span onClick={e => { e.stopPropagation(); onStore(st, tab === 'all' ? 'all' : tab) }} title={`Open ${st}'s MAJ_CAT popup`}
          style={{ color:C.primary, cursor:'pointer', fontWeight:600 }}>{st}</span>)
  const big = (k) => REP_SORT[tab] === k
  const tipCan = 'MIN(excess, stock still in the pipeline: pending allocation, DO / STO, PRD at RDC, PTL) — the most stopping can take back; Excess Control picks the gen arts'
  const tipLeft = 'Excess − can stop: already in transit, at the hub or at the store'
  const catCols = cats.map(k => ({ key: `k_${k.code}`, label: k.label, align: 'right', sum: true, fmt: nfmt,
                                   tip: `Stock in the ${k.label} SLOCs (${stepText(k.step)})` }))
  const rowCols = [
    // store code + name only (user, 2026-11-06: no RDC / status / opening date here)
    { key:'st_cd', label:'ST_CD', fmt: stLink }, { key:'site_name', label:'Store name' },
    { key:'maj_cat', label:'MAJ_CAT', fmt: (v, x) => mcLink(v, x.st_cd, x) },
    { key:'mbq', label:'MBQ', align:'right', sum:true, fmt:nfmt },
    { key:'stock', label:'Stock', align:'right', sum:true, tip:'Hover: where the stock is, by SLOC category',
      fmt: (v, x) => (
        <DetailHover detail={stockDetail(x, kinds, x.st_cd)} tableProps={STOCK_TABLE}
                     className="border-b border-dotted border-gray-400 hover:text-indigo-600"><Fig v={v} /></DetailHover>) },
    { key:'short_q', label:'Short', align:'right', sum:true, fmt: figCell(C.red, big('short_q')) },
    { key:'excess_q', label:'Excess', align:'right', sum:true, fmt: figCell(C.amber, false) },
    { key:'action', label:'Action', fmt: v => <span style={{ color: ACT_TONE[v] || C.textSub, fontWeight:600 }}>{v}</span>,
      tip:'Send more = short · Stop in pipeline = excess with stock still before the store · Excess left RDC = excess, nothing left to stop · Balanced' },
    { key:'can_stop', label:'Can stop (up to)', align:'right', sum:true, fmt: figCell(C.amber, big('can_stop')), tip: tipCan },
    { key:'left_rdc', label:'Excess left RDC', align:'right', sum:true, fmt:nfmt, tip: tipLeft },
    { key:'stock_bu', label:'Stk BU', align:'right', sum:true, fmt:nfmt },
    { key:'fr_pct', label:'FR %', align:'right', fmt: frCell },
    { key:'pipeline', label:'Stock in pipeline', align:'right', sum:true, fmt:nfmt,
      tip:'Stock in pending allocation, DO / STO, PRD at RDC and PTL' },
    ...catCols,
  ]
  const groupCols = (first) => [
    ...first,
    { key:'n', label: view === 'stores' ? 'MAJ_CATs' : 'Stores', align:'right' },
    { key:'mbq', label:'MBQ', align:'right', sum:true, fmt:nfmt },
    { key:'stock', label:'Stock', align:'right', sum:true, fmt:nfmt },
    { key:'short_q', label:'Short', align:'right', sum:true, fmt: figCell(C.red, big('short_q')) },
    { key:'short_n', label: view === 'stores' ? 'MAJ_CATs short' : 'Stores short', align:'right' },
    { key:'excess_q', label:'Excess', align:'right', sum:true, fmt: figCell(C.amber, false) },
    { key:'excess_n', label: view === 'stores' ? 'MAJ_CATs in excess' : 'Stores in excess', align:'right' },
    { key:'can_stop', label:'Can stop (up to)', align:'right', sum:true, fmt: figCell(C.amber, big('can_stop')), tip: tipCan },
    { key:'left_rdc', label:'Excess left RDC', align:'right', sum:true, fmt:nfmt, tip: tipLeft },
    { key:'stock_bu', label:'Stk BU', align:'right', sum:true, fmt:nfmt },
    { key:'fr_bu_pct', label:'FR BU %', align:'right', fmt: frCell },
  ]
  const storeCols = groupCols([{ key:'st_cd', label:'ST_CD', fmt: stLink }, { key:'site_name', label:'Store name' }])
  const mjCols = groupCols([{ key:'maj_cat', label:'MAJ_CAT', fmt: (v, x) => mcLink(v, '', x) }])

  const inTab = useMemo(() => (rep?.rows || []).filter(x => tab === 'all' || (tab === 'short' ? x.short_q > 0 : x.excess_q > 0)),
    [rep, tab])
  const pass = (x) => (view === 'rows' ? passTable(x, filters, q, rowCols) : true)
  const rows = inTab.filter(x => passHier(x, hier))
  const shown = rows.filter(pass)
  const tabCount = (k) => (rep?.rows ? rep.rows.filter(x => (k === 'all' || (k === 'short' ? x.short_q > 0 : x.excess_q > 0))
    && passHier(x, hier) && pass(x)).length : '…')
  const sum = (f) => shown.reduce((a, x) => a + (x[f] || 0), 0)
  const kpi = (label, v, color, tip) => (
    <div title={tip} style={{ border:`1px solid ${C.cardBorder}`, borderRadius:8, padding:'5px 10px', minWidth:110, background:C.cardBg }}>
      <div style={{ fontSize:10, fontWeight:700, color:C.textMuted, textTransform:'uppercase' }}>{label}</div>
      <div style={{ fontSize:16, fontWeight:800, color: color || C.text }}>{typeof v === 'number' ? fmtN(Math.round(v)) : v}</div>
    </div>)
  const box = { ...inputStyle, width:'auto', padding:'3px 6px', fontSize:12 }

  return (
    <DetailModal onClose={onClose} width={1200}
      title="Short / Excess report · store × MAJ_CAT"
      sub={<>What each store still needs (<b style={{ color:C.red }}>short</b> = MBQ − stock → send more) and what it has too much of
        (<b style={{ color:C.amber }}>excess</b> = stock − MBQ → stop what is still in the pipeline) · MJ grid, segments {segments.join(' + ')}
        {rep?.generated_at ? ` · ${rep.generated_at} IST` : ''}</>}
      actions={canExport ? <Btn icon={FileDown} label={busy ? 'Excel…' : 'Excel'} tone="ghost" small disabled={busy || !rep?.rows}
        onClick={xlsx} title="Workbook for these stores: Store × MAJ_CAT, Short — send, Excess — stop, By store, By MAJ_CAT, About (all MAJ_CATs; the boxes and tabs here don't limit it)" /> : null}>
      <div style={{ display:'flex', gap:6, alignItems:'center', marginBottom:6, flexWrap:'wrap' }}>
        <select value={scope} onChange={e => setScope(e.target.value)} style={box} title="Which stores the report covers">
          <option value="view">Stores in the page's view ({viewStores.length})</option>
          <option value="open">Every Active / Hold store</option>
        </select>
        {REP_TABS.map(([k, l]) => <Btn key={k} label={`${l} (${tabCount(k)})`} tone={tab === k ? 'primary' : 'ghost'} small onClick={() => setTab(k)} />)}
        <span style={{ width:8 }} />
        {REP_VIEWS.map(([k, l]) => <Btn key={k} label={l} tone={view === k ? 'primary' : 'ghost'} small onClick={() => setView(k)} />)}
      </div>
      <div style={{ display:'flex', gap:6, alignItems:'center', marginBottom:8, flexWrap:'wrap' }}>
        {rep?.rows && <HierBoxes rows={inTab} hier={hier} setHier={setHier} pass={pass} />}
      </div>
      {!rep ? <div style={{ padding:20, color:C.textMuted }}>Building the report…</div>
        : rep.error ? <div style={{ padding:20, color:C.red }}>{rep.error}</div>
        : <>
          <div style={{ display:'flex', gap:8, flexWrap:'wrap', marginBottom:8 }}>
            {kpi('Stores', new Set(shown.map(x => x.st_cd)).size)}
            {kpi('Store × MAJ_CAT', shown.length)}
            {kpi('Short — send', sum('short_q'), C.red, 'Σ MBQ − stock where short')}
            {kpi('Excess', sum('excess_q'), C.amber, 'Σ stock − MBQ where in excess')}
            {kpi('Can stop (up to)', sum('can_stop'), C.amber, tipCan)}
            {kpi('Excess left RDC', sum('left_rdc'), C.textSub, tipLeft)}
          </div>
          {view === 'rows'
            ? <GridTable key={`rows|${tab}`} id="gap-report-rows" cols={rowCols} rows={rows}
                         exportName={`UPC_short_excess_${tab}`} maxHeight="52vh"
                         defaultHidden={['pipeline', ...catCols.map(c => c.key)]}
                         defaultSort={REP_SORT[tab] ? { key: REP_SORT[tab], dir: 'desc' } : undefined}
                         filters={filters} onFilters={setFilters} search={q} onSearch={setQ}
                         empty="No store × MAJ_CAT here." />
            : view === 'stores'
              ? <GridTable key={`stores|${tab}`} id="gap-report-stores" cols={storeCols} maxHeight="52vh"
                           rows={repGroup(rows, x => x.st_cd, x => ({ st_cd: x.st_cd, site_name: x.site_name }))}
                           onRow={x => onStore(x.st_cd, tab)} exportName={`UPC_short_excess_${tab}_by_store`}
                           defaultSort={{ key: REP_SORT[tab] || 'short_q', dir: 'desc' }} empty="No store here." />
              : <GridTable key={`mj|${tab}`} id="gap-report-mj" cols={mjCols} maxHeight="52vh"
                           rows={repGroup(rows, x => x.maj_cat, x => ({ maj_cat: x.maj_cat, seg: x.seg, div: x.div, sub_div: x.sub_div, ssn: x.ssn }))}
                           exportName={`UPC_short_excess_${tab}_by_MAJ_CAT`}
                           defaultSort={{ key: REP_SORT[tab] || 'short_q', dir: 'desc' }} empty="No MAJ_CAT here." />}
          <div style={{ fontSize:11, color:C.textMuted, marginTop:6 }}>
            Click a store for its MAJ_CAT popup (and its Excess control plan); a MAJ_CAT opens MSA vs Alloc Review for that store only.
            <b> Can stop (up to)</b> is per MAJ_CAT; Excess Control stops whole gen arts and keeps grid cells at their limit, so it may stop less.
          </div>
        </>}
    </DetailModal>
  )
}

// the Excess Control action files: step 1 = Adhoc Close upload (its template's columns); 2–4 + held = lists
const ACTION_FILES = [
  { key: 'pend', label: '1 · Adhoc Close file', name: 'AdhocClose', unit: 'keys', count: t => t.pend_keys || 0,
    what: 'Ready upload for Pending Allocation → Adhoc Close: SRC_RDC, ST_CD, ARTICLE_NUMBER, SESSION_ID, QTY, REASON — every size of each option, one row per session that has it pending' },
  { key: 'sto', label: '2 · DO / STO to cancel', name: 'DO_STO_cancel', unit: 'lines', count: t => t.sto_lines || 0,
    what: 'Article lines by RDC → store → option, every size of each option; plus options and an RDC × store summary' },
  { key: 'prd', label: '3 · PRD at RDC to cancel', name: 'PRD_cancel', unit: 'lines', count: t => t.prd_lines || 0,
    what: 'Article lines by RDC → SLOC → store → option, every size of each option' },
  { key: 'ptl', label: '4 · PTL to cancel', name: 'PTL_cancel', unit: 'lines', count: t => t.ptl_lines || 0,
    what: 'Article lines by RDC → PTL SLOC → store → option, every size of each option' },
  { key: 'held', label: 'Held back by checks', name: 'Held_by_checks', unit: 'options', count: t => t.held_units || 0,
    what: 'The options kept whole, the check and cell that kept them and why in plain words; plus by cell and by check' },
]

// ── Excess control: what to stop, store by store (one store or all) ───────────
function ExcessControlModal({ scope: initial, segments, stores, onClose }) {
  const canExport = useCanExport()                               // the two file downloads
  const [scope, setScope] = useState(initial || 'ALL')
  const [plan, setPlan] = useState(null)
  const [busy, setBusy] = useState(false)
  const [tab, setTab] = useState(initial && initial !== 'ALL' ? 'mj' : 'stores')
  const [checks, setChecks] = useState(null)        // null = server default: the grids active for cap
  const [heldView, setHeldView] = useState('check')  // held tab: check → cell → lines
  const [heldPick, setHeldPick] = useState({})       // { check, cell } chosen on the way down
  // cell limit: 'cap' = Grid Builder cap (MBQ × matrix growth %), 'mbq' = plain cell MBQ;
  // cover: cancel a whole gen art when more than this share of it is within the headroom (0 = off)
  const [rules, setRules] = useState({ cell_limit: 'cap', cover: 0.5 })
  const params = (s = scope, ck = checks, ru = rules) => ({ ...(s !== 'ALL' ? { st_cd: s, limit: 5000 } : {}), segments: segments.join(','),
    ...(ck ? { checks: ck.join(',') || 'NONE' } : {}), ...ru })
  const reqId = useRef(0)                            // only the newest request may update the plan
  const load = async (s = scope, ck = checks, ru = rules) => {
    const id = ++reqId.current
    setBusy(true)
    try { const r = await upcTrackAPI.excessPlan(params(s, ck, ru)); if (id === reqId.current) setPlan(r.data?.data || null) }
    catch { if (id === reqId.current) setPlan(null) }
    finally { if (id === reqId.current) setBusy(false) }
  }
  useEffect(() => { load() }, []) // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (s) => { setScope(s); setTab(s === 'ALL' ? 'stores' : 'mj'); setHeldPick({}); setHeldView('check'); load(s) }
  const toggleCheck = (name) => {
    const cur = checks || (plan?.checks_available || []).filter(c => c.on).map(c => c.name)
    const next = cur.includes(name) ? cur.filter(x => x !== name) : [...cur, name]
    setChecks(next); load(scope, next)
  }
  const setRule = (k, v) => { const ru = { ...rules, [k]: v }; setRules(ru); load(scope, checks, ru) }
  const file = async (fn, name) => { try { const r = await fn(params()); dl(r.data, name) } catch { /* toasted */ } }
  const [filesOpen, setFilesOpen] = useState(false)
  // one ready file per action (user, 2026-11-24): step 1 = the Adhoc Close upload; 2–4 + held = lists to act on
  const actionFile = (key) => (key === 'pend'
    ? file(upcTrackAPI.excessAdhocFile, `AdhocClose_UPC_excess_${scope}.xlsx`)
    : file((p) => upcTrackAPI.excessStepFile({ ...p, step: key }), `UPC_${ACTION_FILES.find(f => f.key === key).name}_${scope}.xlsx`))
  const t = plan?.totals || {}
  const n = nfmt
  const prdInGrid = (plan?.prd_slocs || []).length > 0
  const bdc = v => v ? <Pill tone="warn">sent</Pill> : 'No'
  const N = (key, label, extra = {}) => ({ key, label, align:'right', sum:true, fmt:n, ...extra })
  const bold = (key, label) => N(key, label, { fmt: v => <b><Fig v={v} /></b> })
  // hover cards — every one a table (Table Standard 7.3): what the stock is made of, what the checks held back
  const mjBuilt = (plan?.grids || []).find(g => g.name === 'MJ')?.built
  // SLOC categories come from Data Validation → Store Sloc Validation (stop steps 1–4, the rest has left the RDC)
  const cats = plan?.categories || []
  const stopCats = cats.filter(c => c.step), leftCats = cats.filter(c => !c.step)
  const slocsOf = (c) => c.slocs.map(x => x.sloc).join(', ') || '—'
  const where = (r) => `${r.st_cd}${r.site_name ? ` · ${r.site_name}` : ''}${r.maj_cat ? ` · ${r.maj_cat}` : ''}`
  const card = (w, children) => <div style={{ minWidth:w, maxWidth:840 }}>{children}</div>
  const stockHover = (r) => card(360, <HoverTable title={`Stock · ${where(r)} — MJ grid Total Stk`}
    head={['Where the stock is', 'SLOCs', 'Pcs', 'Can stop?']} align={['left', 'left', 'right', 'left']}
    rows={[...stopCats.map(c => [`${c.step} · ${c.label}`, slocsOf(c), n(r[c.key]), `yes — step ${c.step}`]),
           ...leftCats.map(c => [c.label, slocsOf(c), n(r[c.key]), 'no — left the RDC'])]}
    foot={[['= Stock', '', n(r.stk), ''], ['− MBQ', '', `−${n(r.mbq)}`, ''], ['= Excess to stop', '', n(r.to_stop), '']]}
    note={mjBuilt ? `As in the MJ grid now (full build ${fmtDT(mjBuilt)}; pending kept current by ARS). SLOC categories: Store Sloc Validation.` : null} />)
  const heldRows = (r) => (plan?.held || []).filter(h => h.st_cd === r.st_cd && (!r.maj_cat || h.maj_cat === r.maj_cat))
  const cellRows = (r) => (plan?.held_cells || []).filter(h => h.st_cd === r.st_cd && (!r.maj_cat || h.maj_cat === r.maj_cat))
  const shortCheck = (c) => String(c || '').replace(/^MJ_/, '')
  const cellWhy = (h) => h.headroom_start > 0
    ? `${n(h.headroom_start)} could come out — all used by other cuts`
    : `already ${h.cell_stock < h.cell_limit ? 'below' : 'at'} its limit — nothing can come out`
  const limitOf = (h) => plan?.limit_basis === 'cap' && h.growth_pct && h.growth_pct !== 100 && h.cell_mbq != null
    ? `${n(h.cell_limit)} (MBQ ${n(h.cell_mbq)} × ${n(h.growth_pct)}%)` : n(h.cell_limit)
  const byCheck = (cs) => {
    const m = {}
    for (const c of cs) {
      const a = m[c.check] || (m[c.check] = { check: c.check, share: 0, units: 0, cells: 0 })
      a.share += c.held_share || 0; a.units += c.units || 0; a.cells += 1
    }
    return Object.values(m).sort((a, b) => b.share - a.share)
  }
  // "Held by checks" (the figure): which options were kept, and why — in plain words
  const heldHover = (r) => {
    const hs = heldRows(r).sort((a, b) => b.held - a.held)
    const bc = byCheck(cellRows(r))
    return card(460, <>
      <HoverTable title={`Held back by checks · ${where(r)} — ${n(r.held)} pcs kept`}
        head={['Check', 'Pcs held', 'Options kept', 'Cells at their limit']} align={['left', 'right', 'right', 'right']}
        rows={bc.map(b => [shortCheck(b.check), n(b.share), n(b.units), n(b.cells)])}
        foot={bc.length > 1 ? ['Total', n(bc.reduce((a, b) => a + b.share, 0)), n(bc.reduce((a, b) => a + b.units, 0)),
                                n(bc.reduce((a, b) => a + b.cells, 0))] : null}
        note="These options would have been cancelled, but cancelling them takes a grid cell below its limit — so each is kept whole (every size, every step)." />
      {hs.length > 0 && <HoverTable className="mt-2" title={`Options kept (${n(hs.length)}, biggest first)`}
        head={['Option (gen art / colour)', 'In steps', 'Pcs', 'Kept by', 'Cell', 'Can come out', 'Option needs']}
        align={['left', 'left', 'right', 'left', 'left', 'right', 'right']}
        rows={hs.slice(0, 8).map(h => [`${h.gen_art} / ${h.clr || '—'}`, h.step, n(h.held), shortCheck(h.by), h.cell, n(h.headroom), n(h.need)])}
        note={hs.length > 8 ? `+${n(hs.length - 8)} more — "Held back by checks" tab or the Held file`
          : 'Can come out = cell stock − its limit; the option needs more than that.'} />}
      {!hs.length && r.held > 0 && <HoverTable className="mt-2" rows={[['Options', 'in the "Held back by checks" tab (first 1,000 on screen)']]} />}
    </>)
  }
  // "Held by" (the checks named): which grid cells are at their limit, and why nothing more can come out
  const heldByHover = (r) => {
    const cs = cellRows(r).sort((a, b) => b.held_share - a.held_share)
    return card(480, <HoverTable title={`Held by · ${where(r)} — the grid cells at their limit`}
      head={['Check', 'Cell', 'Cell stock', 'Limit', 'Pcs held', 'Options', 'Why']}
      align={['left', 'left', 'right', 'right', 'right', 'right', 'left']}
      rows={cs.slice(0, 10).map(c => [shortCheck(c.check), c.cell, n(c.cell_stock), limitOf(c), n(c.held_share), n(c.units), cellWhy(c)])}
      note={`${cs.length > 10 ? `+${n(cs.length - 10)} more cells — "Held back by checks" tab › By cell. ` : ''}Limit = ${plan?.limit_basis === 'cap'
        ? 'cell MBQ × growth % (Grid Builder cap)' : 'cell MBQ'}. A cut that would take the cell below it is held.`} />)
  }
  const cantHover = (r) => card(320, <HoverTable title={`Can't stop · ${where(r)} — ${n(r.beyond)} pcs`}
    head={['Stock that has left the RDC', 'SLOCs', 'Pcs']} align={['left', 'left', 'right']}
    rows={leftCats.map(c => [c.label, slocsOf(c), n(r[c.key])])}
    note="Excess no stop step could take: the stock has left the RDC, or every option left is bigger than the excess still to stop (options stop whole, so taking one would cut below MBQ)." />)
  const cant = N('beyond', "Can't stop", { fmt: v => <span style={{ color:v ? C.red : C.textMuted }}><Fig v={v} /></span>, hover: r => cantHover(r) })
  const held = N('held', 'Held by checks', { fmt: v => v ? <span style={{ color:C.amber }}><Fig v={v} /></span> : '0', hover: heldHover })
  // one stock column per SLOC category, labelled from Store Sloc Validation
  const catCols = cats.map(c => N(c.key, c.step ? `${c.label} (stock)` : c.label,
    { hover: r => card(300, <HoverTable title={`${c.label} · ${where(r)}`}
        rows={[['Pcs', n(r[c.key])], ['Can stop?', c.step ? `yes — stop step ${c.step}` : 'no — left the RDC'],
               ['SLOCs', c.slocs.map(x => `${x.sloc}${x.source === 'saved' ? '' : ' (auto)'}`).join(', ') || 'none in the grid']]} />) }))
  const slocCol = { key:'sloc', label:'SLOC' }
  // an option is cancelled complete: every size in every stop step (user, 2026-11-24)
  const optCols = [{ key:'gen_art', label:'Gen art', fmt: v => <b>{v}</b> }, { key:'clr', label:'Colour' },
    N('option_qty', 'Option qty (all steps)', { sum:false }), N('articles', 'Sizes', { sum:false }),
    { key:'option_steps', label:'Option cancelled in' }, N('step_qty', 'Option qty at this step', { sum:false })]
  const COLS = {
    stores: [{ key:'st_cd', label:'Store', fmt: v => <b style={{ color:C.blue }}>{v}</b> }, { key:'site_name', label:'Name' },
      { key:'rdc', label:'RDC' }, { key:'opening_dt', label:'Opens', fmt:fmtD, text:fmtD },
      N('mbq', 'MBQ'), N('stk', 'Stock', { hover: stockHover }), ...catCols,
      bold('to_stop', 'Excess to stop'), N('cut_pend', '1 Pending'), N('cut_sto', '2 DO / STO'),
      N('cut_prd', '3 RDC PRD'), N('cut_ptl', '4 PTL'), bold('final', 'Final qty to reduce'), held, cant],
    mj: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, N('mbq', 'MBQ'),
      N('stk', 'Stock', { hover: stockHover }), ...catCols,
      bold('to_stop', 'Excess to stop'),
      N('cut_pend', '1 Pending'), N('cut_sto', '2 DO / STO'), N('cut_prd', '3 RDC PRD'), N('cut_ptl', '4 PTL'),
      bold('final', 'Final qty to reduce'), held,
      { key:'held_by', label:'Held by', fmt: v => v ? <span style={{ color:C.amber }}>{v}</span> : '', hover: heldByHover }, cant],
    held: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, { key:'step', label:'Option in steps' },
      { key:'gen_art', label:'Gen art', fmt: v => <b>{v}</b> }, { key:'clr', label:'Colour' }, N('articles', 'Sizes', { sum:false }),
      N('held', 'Held (whole option)', { fmt: v => <b style={{ color:C.amber }}><Fig v={v} /></b> }),
      { key:'by', label:'Check' }, { key:'cell', label:'Cell' },
      N('cell_stock', 'Cell stock', { sum:false }), N('cell_mbq', 'Cell MBQ', { sum:false }), N('growth_pct', 'Growth %', { sum:false }),
      N('cell_limit', 'Cell limit', { sum:false }),
      N('headroom', 'Could come out', { sum:false }), N('need', 'Option needs', { sum:false }),
      N('within_pct', 'Within limit %', { sum:false, fmt: v => `$<Fig v={v} />%` })],
    // deeper: the cells that held lines back, and per check
    held_cells: [{ key:'check', label:'Check' }, { key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' },
      { key:'cell', label:'Cell', fmt: v => <b>{v}</b> },
      N('cell_mbq', 'Cell MBQ', { sum:false }), N('cont_pct', 'Share of MAJ_CAT %', { sum:false }),
      N('growth_pct', 'Matrix growth %', { sum:false }), N('cell_cap', 'Cap (MBQ × growth)', { sum:false }),
      N('cell_limit', 'Limit used', { sum:false }), N('cell_stock', 'Cell stock', { sum:false }),
      bold('can_reduce', 'Can reduce (over limit)'), N('used', 'Plan cuts through it'),
      N('headroom_left', 'Left vs limit', { fmt: v => <span style={{ color: v < 0 ? C.red : C.text }}><Fig v={v} /></span> }),
      N('held_share', 'Held (share of tile)', { fmt: v => <b style={{ color:C.amber }}><Fig v={v} /></b> }),
      N('blocked', 'Blocked (gross)'), N('units', 'Options blocked'), { key:'steps', label:'Steps' },
      { key:'why', label:'Why', fmt: (v, r) => <span style={{ color:C.textMuted }}>{cellWhy(r)}</span>, text: (v, r) => cellWhy(r) }],
    held_checks: [{ key:'check', label:'Check', fmt: v => <b>{v}</b> },
      N('held_share', 'Held (share of tile)', { fmt: v => <b style={{ color:C.amber }}><Fig v={v} /></b> }),
      N('blocked', 'Blocked (gross)'), N('units', 'Options blocked'), N('cells', 'Cells at limit'),
      N('already_short', 'Already at / below limit'), N('maj_cats', 'Store × MAJ_CATs')],
    pend: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, ...optCols, { key:'src_rdc', label:'RDC' },
      { key:'article', label:'Article' }, { key:'sessions', label:'Sessions (RDC:session)' }, bold('qty', 'Pending qty'), N('pend_lines', 'Lines'), { key:'rule', label:'>50% rule', fmt: v => v ? <span style={{ color:C.amber }}>{v}</span> : '' },
      { key:'bdc', label:'BDC', align:'center', fmt:bdc, text: v => v ? 'Sent' : 'No' },
      { key:'last_approved', label:'Approved', fmt:fmtDT, text: v => fmtDT(v) }],
    sto: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, ...optCols, { key:'rdc', label:'RDC' }, slocCol,
      { key:'article', label:'Article' }, N('on_order', 'On DO / STO'), bold('cancel_qty', 'Cancel qty'), { key:'rule', label:'>50% rule', fmt: v => v ? <span style={{ color:C.amber }}>{v}</span> : '' }],
    prd: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, ...optCols, { key:'rdc', label:'RDC' }, slocCol,
      { key:'article', label:'Article' }, N('on_order', 'PRD at RDC'), bold('cancel_qty', 'Cancel qty'), { key:'rule', label:'>50% rule', fmt: v => v ? <span style={{ color:C.amber }}>{v}</span> : '' }],
    ptl: [{ key:'st_cd', label:'Store' }, { key:'site_name', label:'Name' }, { key:'maj_cat', label:'MAJ_CAT' }, ...optCols, { key:'rdc', label:'RDC' }, slocCol,
      { key:'article', label:'Article' }, N('on_order', 'On PTL'), bold('cancel_qty', 'Cancel qty'), { key:'rule', label:'>50% rule', fmt: v => v ? <span style={{ color:C.amber }}>{v}</span> : '' }],
  }
  const TABS = [['stores', 'By store', plan?.stores?.length], ['mj', 'By MAJ_CAT', plan?.mj?.length],
    ['pend', '1 · Pending to close', plan?.pend_total_lines], ['sto', '2 · DO / STO to cancel', plan?.sto_total_lines],
    ['prd', '3 · PRD at RDC to cancel', plan?.prd_total_lines], ['ptl', '4 · PTL to cancel', plan?.ptl_total_lines],
    ['held', 'Held back by checks', plan?.held_total_lines]]
  // held tab: by check → by cell → lines (click to go a level deeper)
  const heldChecks = useMemo(() => {
    const m = {}
    for (const h of plan?.held_cells || []) {
      const a = m[h.check] || (m[h.check] = { check: h.check, cells: 0, already_short: 0, mjs: new Set(), units: 0, blocked: 0, held_share: 0 })
      a.cells += 1; a.already_short += h.headroom_start > 0 ? 0 : 1; a.mjs.add(`${h.st_cd}|${h.maj_cat}`)
      a.units += h.units; a.blocked += h.blocked; a.held_share += h.held_share
    }
    return Object.values(m).map(({ mjs, ...a }) => ({ ...a, maj_cats: mjs.size })).sort((a, b) => b.held_share - a.held_share)
  }, [plan])
  const heldData = heldView === 'check' ? heldChecks
    : heldView === 'cell' ? (plan?.held_cells || []).filter(h => !heldPick.check || h.check === heldPick.check)
    : (plan?.held || []).filter(h => !heldPick.cell || (h.by === heldPick.cell.check && h.cell === heldPick.cell.cell
        && h.st_cd === heldPick.cell.st_cd && h.maj_cat === heldPick.cell.maj_cat))
  const all = tab === 'held' ? heldData : (plan?.[tab] || [])
  const shownOf = tab !== 'held' ? plan?.[`${tab}_total_lines`]
    : heldView === 'cell' && !heldPick.check ? plan?.held_cells_total_lines
    : heldView === 'lines' && !heldPick.cell ? plan?.held_total_lines : undefined
  const heldOnRow = heldView === 'check' ? (r => { setHeldPick({ check: r.check }); setHeldView('cell') })
    : heldView === 'cell' ? (r => {
        setHeldPick(p => ({ ...p, cell: r })); setHeldView('lines')
        // all-stores view loads only the first lines — open the store's own plan to see every line of the cell
        if (scope === 'ALL' && (plan?.held_total_lines || 0) > (plan?.held || []).length) { setScope(r.st_cd); load(r.st_cd) }
      }) : undefined
  const heldCut = tab === 'held' && heldView === 'lines' && heldPick.cell && (plan?.held_total_lines || 0) > (plan?.held || []).length
  const builds = (plan?.grids || []).map(g => g.built).filter(Boolean).sort()
  const tile = (label, v, col, sub) => (
    <div style={{ padding:'4px 10px', borderRight:`1px solid ${C.cardBorder}` }}>
      <div style={{ fontSize:10, fontWeight:700, color:C.textMuted, textTransform:'uppercase', letterSpacing:0.3 }}>{label}</div>
      <div style={{ fontSize:16, fontWeight:800, color:col || C.text }}>{n(v)}</div>
      {sub && <div style={{ fontSize:10, color:C.textMuted }}>{sub}</div>}
    </div>)
  return (
    <DetailModal onClose={onClose} width={1180}
      title={`Excess control · ${scope === 'ALL' ? 'all active UPC stores' : scope}`}
      sub={<>Stop in this order: <b>1 pending allocation</b> → <b>2 DO / STO</b> → <b>3 PRD at RDC</b> → <b>4 PTL</b>, always a
        <b> complete option</b> (gen art × colour: every size, in every step it is in) — never single sizes, never part of an option. Hub PRD,
        hub intra, in transit (0099) and store stock have left the RDC and can't be stopped. A cut is held back when it would take a
        cell of a ticked check below its limit ({rules.cell_limit === 'cap' ? 'Grid Builder cap: MBQ × growth %' : 'cell MBQ'}){(plan?.checks || []).some(c => c.name === 'OPTION') && plan?.listing_session?.session_id
          && <> (OPTION: OPT_MBQ × I_ROD of listing session {plan.listing_session.session_id})</>}. Stock is from the
        Grid Builder grids only — no live stock table{builds.length > 0 && <> (last full build {fmtDT(builds[0])}{builds.length > 1 && builds[builds.length - 1] !== builds[0]
          ? ` – ${fmtDT(builds[builds.length - 1])}` : ''}; ARS keeps pending allocation current in the grids between builds)</>}.
        Segments {segments.join(' + ') || 'APP + GM'}.
        This report changes nothing by itself.</>}
      actions={<>
        <select value={scope} onChange={e => pick(e.target.value)} disabled={busy}
                style={{ ...inputStyle, width:'auto', padding:'3px 6px', fontSize:12 }}>
          <option value="ALL">All active UPC stores</option>
          {stores.map(s => <option key={s.st_cd} value={s.st_cd}>{s.st_cd}{s.site_name ? ` · ${s.site_name}` : ''}</option>)}
        </select>
        <Btn icon={RefreshCw} label="" tone="ghost" small disabled={busy} onClick={() => load()} title="Re-run" />
        {canExport && <>
          <div style={{ position:'relative' }}>
            <Btn icon={FileDown} label="Action files ▾" tone="ghost" small disabled={!plan} onClick={() => setFilesOpen(o => !o)}
                 title="A ready file for each action: Adhoc Close upload (step 1), DO / STO, PRD and PTL to cancel, and the options held back" />
            {filesOpen && plan && (<>
              <div onClick={() => setFilesOpen(false)} style={{ position:'fixed', inset:0, zIndex:1100 }} />
              <div style={{ position:'absolute', right:0, top:'100%', marginTop:4, zIndex:1101, width:330, background:C.cardBg,
                            border:`1px solid ${C.cardBorder}`, borderRadius:8, boxShadow:'0 8px 24px rgba(0,0,0,0.18)', padding:4 }}>
                {ACTION_FILES.map(f => {
                  const cnt = f.count(t), off = !cnt
                  return (
                    <button key={f.key} disabled={off} onClick={() => { setFilesOpen(false); actionFile(f.key) }}
                            style={{ display:'block', width:'100%', textAlign:'left', padding:'6px 8px', border:'none', borderRadius:6,
                                     background:'transparent', cursor: off ? 'default' : 'pointer', opacity: off ? 0.45 : 1, color:C.text }}>
                      <div style={{ fontSize:12, fontWeight:700 }}>{f.label} <span style={{ color:C.textMuted, fontWeight:400 }}>({fmtN(cnt)} {f.unit})</span></div>
                      <div style={{ fontSize:10.5, color:C.textMuted }}>{f.what}</div>
                    </button>)
                })}
              </div></>)}
          </div>
          <Btn icon={Download} label="Excel" tone="ghost" small disabled={!plan}
               onClick={() => file(upcTrackAPI.excessPlanXlsx, `UPC_Excess_Control_${scope}.xlsx`)}
               title="Every sheet: summary, by store, by MAJ_CAT and the four action lists in full" />
        </>}
      </>}>
      {!plan ? <div style={{ padding:24, color:C.textMuted }}>{busy ? 'Working out the plan…' : 'No plan.'}</div> : (
        <div style={{ opacity: busy ? 0.5 : 1 }}>
          <div style={{ display:'flex', gap:5, alignItems:'center', flexWrap:'wrap', marginBottom:6, fontSize:11 }}>
            <span style={{ fontWeight:700, color:C.textMuted }}>Hold a cut back when it takes a cell below its limit in:</span>
            {(plan.checks_available || []).map(c => (
              <button key={c.name} onClick={() => toggleCheck(c.name)} disabled={busy}
                      title={c.name === 'OPTION' ? 'Option (gen art × colour) against OPT_MBQ × I_ROD of the last listing session'
                        : `${c.group} grid${c.cap ? ` · active for cap ${c.cap_pct}%` : ''}`}
                      style={{ fontSize:10, fontWeight:700, padding:'1px 8px', borderRadius:20, cursor:'pointer',
                               border:`1px solid ${c.on ? C.primary : C.cardBorder}`, background: c.on ? '#eef2ff' : C.cardBg,
                               color: c.on ? C.primary : C.textMuted }}>
                {c.on ? '✓ ' : ''}{c.name}{c.cap ? ` · cap ${c.cap_pct}%` : ''}</button>))}
            <span style={{ color:C.textMuted }}>Default: the grids active for cap.</span>
          </div>
          <div style={{ display:'flex', gap:5, alignItems:'center', flexWrap:'wrap', marginBottom:6, fontSize:11 }}>
            <span style={{ fontWeight:700, color:C.textMuted }}>Cell limit:</span>
            {[['cap', `Grid Builder cap — MBQ × ${plan.matrix?.enabled ? 'growth matrix %' : 'grid cap %'}`], ['mbq', 'Cell MBQ']].map(([k, l]) => (
              <button key={k} onClick={() => setRule('cell_limit', k)} disabled={busy}
                      title={k === 'cap' ? `The ceiling allocation uses: cell MBQ × growth %. ${plan.matrix?.enabled
                        ? `Growth matrix ON — by the cell's share of the MAJ_CAT MBQ: ${(plan.matrix.bands || []).map(b => `${b.lo}–${b.hi ?? '+'}% → ${b.growth}%`).join(', ')}`
                        : 'Growth matrix off — the grid\'s sec_cap_pct.'}` : 'A cell may be cut down to its MBQ.'}
                      style={{ fontSize:10, fontWeight:700, padding:'1px 8px', borderRadius:20, cursor:'pointer',
                               border:`1px solid ${rules.cell_limit === k ? C.primary : C.cardBorder}`,
                               background: rules.cell_limit === k ? '#eef2ff' : C.cardBg, color: rules.cell_limit === k ? C.primary : C.textMuted }}>
                {rules.cell_limit === k ? '✓ ' : ''}{l}</button>))}
            <span style={{ width:1, height:14, background:C.cardBorder, margin:'0 4px' }} />
            <button onClick={() => setRule('cover', rules.cover ? 0 : 0.5)} disabled={busy}
                    title="When an option needs more than a cell can give, cancel it whole anyway if more than half of it is within the cell's headroom; otherwise hold it whole"
                    style={{ fontSize:10, fontWeight:700, padding:'1px 8px', borderRadius:20, cursor:'pointer',
                             border:`1px solid ${rules.cover ? C.primary : C.cardBorder}`, background: rules.cover ? '#eef2ff' : C.cardBg,
                             color: rules.cover ? C.primary : C.textMuted }}>
              {rules.cover ? '✓ ' : ''}Cancel whole option when &gt; 50% of it is within the limit</button>
            {rules.cover > 0 && t.cover_units > 0 && <span style={{ color:C.textMuted }}>
              {n(t.cover_units)} options · {n(t.cover_qty)} pcs cancelled this way</span>}
          </div>
          <div style={{ display:'flex', flexWrap:'wrap', border:`1px solid ${C.cardBorder}`, borderRadius:8, marginBottom:4, background:C.cardBg }}>
            {tile('Stock', t.stk, null, `MBQ ${n(t.mbq)} · grid Total Stk`)}
            {tile('Excess to stop', t.to_stop, C.amber, `= Excess column · ${t.stores_with_excess || 0} of ${t.stores || 0} stores`)}
            {tile('Final qty to reduce', t.final, C.green, 'steps 1 + 2 + 3 + 4')}
            {tile('1 · Pending', t.cut_pend, C.primary, `${t.pend_units || 0} options · ${t.pend_keys || 0} keys · ${t.pend_bdc_keys || 0} BDC sent`
              + (t.pend_not_open ? ` · ${n(t.pend_not_open)} not open` : ''))}
            {tile('2 · DO / STO', t.cut_sto, C.primary, `${t.sto_units || 0} options · ${t.sto_lines || 0} lines`)}
            {tile('3 · PRD at RDC', t.cut_prd, C.primary, prdInGrid ? `${t.prd_lines || 0} article lines` : 'SLOC inactive · in no grid')}
            {tile('4 · PTL', t.cut_ptl, C.primary, `${t.ptl_units || 0} options · ${t.ptl_lines || 0} lines`)}
            <div onClick={() => setTab('held')} style={{ cursor:'pointer' }} title="Show the held-back lines">
              {tile('Held by checks', t.held, C.amber, Object.entries(t.blocked_by || {}).map(([k, v]) => `${k.replace('MJ_', '')} ${n(v)}`).join(' + ')
                || 'nothing held')}</div>
            {tile("Can't stop", t.beyond, C.red, 'left the RDC: hub / transit / store')}
          </div>
          <div style={{ fontSize:11, marginBottom:6 }}>
            <b>Excess {n(t.to_stop)}</b> = <b style={{ color:C.green }}>final qty to reduce {n(t.final)}</b> (1 pending {n(t.cut_pend)}
            {' '}+ 2 DO / STO {n(t.cut_sto)} + 3 RDC PRD {n(t.cut_prd)} + 4 PTL {n(t.cut_ptl)}) + held by checks
            {' '}<b style={{ color:C.amber }}>{n(t.held)}</b> + can't stop <b style={{ color:C.red }}>{n(t.beyond)}</b>.</div>
          <div style={{ display:'flex', gap:6, alignItems:'center', marginBottom:6, flexWrap:'wrap' }}>
            {TABS.map(([k, l, c]) => <Btn key={k} label={`${l} (${c ?? 0})`} tone={tab === k ? 'primary' : 'ghost'} small onClick={() => setTab(k)} />)}
          </div>
          {shownOf > all.length && <div style={{ fontSize:11, color:C.textMuted, marginBottom:4 }}>
            Showing the first {all.length} of {fmtN(shownOf)} lines — the Excel and the Action files have all of them.</div>}
          {tab === 'stores' && <div style={{ fontSize:11, color:C.textMuted, marginBottom:4 }}>Click a store for its own plan.</div>}
          {tab !== 'held' && <div style={{ fontSize:11, color:C.textMuted, marginBottom:4 }}>
            Left the RDC (<b>can't stop</b>): {leftCats.map(c => `${c.label} ${n(t[c.key])}`).join(' · ')}. SLOC categories
            are set in <b>Data Validation → Store Sloc Validation</b>. Hover <b>Stock</b>, a category column,
            <b> Held by checks</b> or <b>Can't stop</b> for the detail.</div>}
          {tab === 'prd' && !prdInGrid && <div style={{ fontSize:11, color:C.amber, marginBottom:4 }}>
            No SLOC in the grid has the category PRD at RDC (DH24_PRD_QTY / DW01_PRD_QTY are Inactive in Store Sloc Validation),
            so there is nothing to plan here. Activate them and rebuild the grids to use this step.</div>}
          {tab === 'held' && <>
            <div style={{ display:'flex', gap:6, alignItems:'center', marginBottom:4, flexWrap:'wrap', fontSize:11 }}>
              {[['check', `By check (${heldChecks.length})`], ['cell', `By cell (${fmtN(plan.held_cells_total_lines || 0)})`],
                ['lines', `Options held (${fmtN(plan.held_total_lines || 0)})`]].map(([k, l]) =>
                <Btn key={k} label={l} small tone={heldView === k ? 'primary' : 'ghost'} onClick={() => setHeldView(k)} />)}
              {heldPick.check && heldView !== 'check' && <Pill tone="info">{heldPick.check}
                <span style={{ cursor:'pointer', marginLeft:4 }} onClick={() => setHeldPick({})}>✕</span></Pill>}
              {heldPick.cell && heldView === 'lines' && <Pill tone="info">{heldPick.cell.st_cd} · {heldPick.cell.maj_cat} · {heldPick.cell.cell}
                <span style={{ cursor:'pointer', marginLeft:4 }} onClick={() => setHeldPick(p => ({ check: p.check }))}>✕</span></Pill>}
              <span style={{ color:C.textMuted }}>{heldView === 'lines' ? '' : 'Click a row to go a level deeper.'}</span>
            </div>
            {heldCut && <div style={{ fontSize:11, color:C.amber, marginBottom:4 }}>
              Only the first {fmtN((plan?.held || []).length)} of {fmtN(plan.held_total_lines)} held lines are loaded, so this cell may
              have more — the Excel file has every line.</div>}
            <div style={{ fontSize:11, color:C.textMuted, marginBottom:4 }}>
              An option (gen art × colour) is <b>held</b> (kept whole: all sizes, every step) when cancelling it would take a <b>cell</b> of a ticked check
              (e.g. FIT=REG_FIT, RNG_SEG=SP) below its <b>limit</b> — {rules.cell_limit === 'cap'
                ? 'the Grid Builder cap, cell MBQ × growth % (matrix by the cell\'s share of the MAJ_CAT MBQ)' : 'the cell MBQ'}.
              <b> Can reduce</b> = cell stock − limit is all that may come out of that cell; a cell already at or below its limit
              lets nothing out{rules.cover ? ' — except an option more than half within the headroom, which is cancelled whole' : ''}.
              <b> Held (share of tile)</b> adds up to the
              <b> Held by checks</b> tile ({n(t.held)}): it is how much less could be stopped because of the checks.
              <b> Blocked (gross)</b> is bigger — every blocked option counted in full, though another option of the same
              MAJ_CAT was often cancelled in its place.</div>
          </>}
          <GridTable key={tab === 'held' ? `held-${heldView}` : tab} id={tab === 'held' ? `excess-held-${heldView}` : `excess-${tab}`}
                     note={canExport && ACTION_FILES.some(f => f.key === tab) ? (() => {
                       const f = ACTION_FILES.find(x => x.key === tab)
                       return <Btn icon={FileDown} label={f.label} tone="ghost" small disabled={!f.count(t)} onClick={() => actionFile(tab)} title={f.what} />
                     })() : null}
                     cols={tab === 'held' ? COLS[{ check: 'held_checks', cell: 'held_cells', lines: 'held' }[heldView]] : COLS[tab]}
                     rows={all} onRow={tab === 'stores' ? (r => pick(r.st_cd)) : tab === 'held' ? heldOnRow : undefined}
                     defaultHidden={tab === 'mj' || tab === 'stores' ? ['hub_int', 'transit', 'store', 'other', ...(prdInGrid ? [] : ['rdc_prd'])] : []}
                     exportName={`UPC_excess_${scope}_${tab === 'held' ? `held_${heldView}` : tab}`}
                     empty={tab === 'stores' || tab === 'mj' ? 'No excess to stop.' : tab === 'held' ? 'Nothing held back.' : 'Nothing to cancel at this step.'} />
        </div>)}
    </DetailModal>
  )
}

function Overlay({ children, onClose, align='center' }) {
  return (
    <div onClick={onClose} style={{ position:'fixed', inset:0, background:'rgba(0,0,0,0.4)', zIndex:1000,
      display:'flex', alignItems: align==='flex-end'?'stretch':'center', justifyContent: align==='flex-end'?'flex-end':'center' }}>
      {children}
    </div>
  )
}
