/**
 * Reports › Grid Hierarchy — ARS_GRID_HIERARCHY per MAJ_CAT, edited with history.
 *
 *   MAJ_CAT matrix   one row per MAJ_CAT: every flag / label, the grids they
 *                    switch on, times changed. Default: MAJ_CATs in MSA with
 *                    stock (MSA_FNL_Q > 0). Edit mode (ACT_GRID_HIER_EDIT):
 *                    click a cell to change it, save with remarks.
 *                    A change can have From / To dates: it starts on From and
 *                    the old value comes back the day after To (by itself).
 *                    Bulk upload: template → fill → read (checked) → save.
 *                    "Cap grids only" (default on) shows just the grids that
 *                    cap allocation; off, every column shows, grouped under a
 *                    band: cap (Primary) / cap (sec-cap on) / rank only / other.
 *   Dated changes    waiting / running / ended periods; cancel or end now.
 *   Approvals / My requests / Who approves   a save is a request; who approves comes from Settings ›
 *                    Approvals (approval set + engine — GridHierarchyApprovals.jsx); a MAJ_CAT is written as
 *                    soon as nothing more is needed for it; an admin's or the top-level approver's own save
 *                    is written at once.
 *   Change history   every saved change (from → to, who, when, remarks, how,
 *                    period, file) and times changed per MAJ_CAT × column.
 * Tables (components/reports/GhTable): show / hide and move columns (picker or
 * drag a header), drag a header edge to resize, Autofit. Layout is kept per browser.
 * The Columns / Where used / Checks / Grids tabs were taken off 2026-10-28 at
 * the user's request (to be reconsidered) — they are in commit 57a8f63; the
 * API still returns that data.
 */
import { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import {
  Network, RefreshCw, Loader2, Download, X,
  Table2, History, Pencil, Save, Lock, Maximize2, Minimize2, AlertTriangle,
  CalendarClock, Upload, FileSpreadsheet, LayoutGrid, ExternalLink, ChevronRight,
  Inbox, ListChecks, Layers, Clock,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { confirmDialog, promptDialog } from '@/components/ui/ConfirmDialog'
import { gridHierarchyReportAPI } from '../services/api'
import useAuthStore from '@/store/authStore'
import ScopeNote from '@/components/rls/ScopeNote'
import { GhTable, Kpi, fmt, Fig, Num, saveBlob } from '@/components/reports/GhTable'
import { reasonInfo } from './msaAllocReviewReasons'
import { RequestsTab, RequestWindow, WhoApprovesTab, RoutePreview } from './GridHierarchyApprovals'

const GH_PAGE = 'PAGE_GRID_HIERARCHY_REPORT'   // its VIEW code; actions in backend access_registry.py
// Every CSV / Excel download on the page needs Export (Settings → Roles › Reports › Grid Hierarchy) — GhTable checks it
const TABS = [
  { k: 'matrix', label: 'MAJ_CAT matrix', icon: Table2 },
  { k: 'bygrid', label: 'By grid', icon: LayoutGrid },
  { k: 'periods', label: 'Dated changes', icon: CalendarClock },
  { k: 'history', label: 'Change history', icon: History },
  { k: 'approve', label: 'Approvals', icon: Inbox },
  { k: 'mine', label: 'My requests', icon: ListChecks },
  { k: 'levels', label: 'Who approves', icon: Layers },
]

const norm = (v) => (v == null || String(v).trim() === '' ? null : String(v).trim().toUpperCase())
const shown0 = (v) => (v == null || v === '' ? 'blank' : v)
// dates: YYYY-MM-DD on the wire, dd-mm-yyyy on screen
const dmy = (s) => (s ? `${s.slice(8, 10)}-${s.slice(5, 7)}-${s.slice(0, 4)}` : '')
const todayIso = () => new Date(Date.now() + 330 * 60000).toISOString().slice(0, 10)   // IST date
const nextDay = (s) => { const d = new Date(s + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + 1); return d.toISOString().slice(0, 10) }
const STATUS_STYLE = {
  PENDING: 'bg-sky-50 text-sky-700 border-sky-200',
  ACTIVE: 'bg-amber-50 text-amber-800 border-amber-300',
  DONE: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  REVERTED: 'bg-gray-50 text-gray-600 border-gray-200',
  SKIPPED: 'bg-red-50 text-red-700 border-red-200',
  CANCELLED: 'bg-gray-50 text-gray-400 border-gray-200',
}
const STATUS_LABEL = {
  PENDING: 'Waiting', ACTIVE: 'Running', DONE: 'Applied (no end)', REVERTED: 'Old value back',
  SKIPPED: 'Not put back', CANCELLED: 'Cancelled',
}
const HOW = {
  REPORT: 'Edited', UPLOAD: 'Uploaded', MERGE_FOLLOW: 'Followed parent',
  PERIOD_START: 'Period started', PERIOD_END: 'Back to old value',
}
const periodText = (p) => `${shown0(p.old)} → ${p.value} from ${dmy(p.from)}${p.to ? ` to ${dmy(p.to)}, back to ${p.status === 'ACTIVE' ? shown0(p.old) : 'the value of that day'} on ${dmy(nextDay(p.to))}` : ' (no end)'} · ${STATUS_LABEL[p.status]} · by ${p.by}${p.remarks ? ` · "${p.remarks}"` : ''}`

// By grid: what a grid does to the MSA of a MAJ_CAT (grid_hierarchy_need.py)
const NEED_STATE = {
  HOLDS: { label: 'Holds back', cls: 'bg-red-50 text-red-700 border-red-200', icon: 'text-red-600' },
  MAY_LIMIT: { label: 'May limit', cls: 'bg-amber-50 text-amber-800 border-amber-300', icon: 'text-amber-600' },
  MISMATCH: { label: 'Stock not where need is', cls: 'bg-yellow-50 text-yellow-800 border-yellow-200', icon: 'text-yellow-600' },
  NO_PLAN: { label: 'No plan', cls: 'bg-orange-50 text-orange-700 border-orange-200', icon: 'text-orange-500' },
  NO_NEED: { label: 'No need', cls: 'bg-slate-50 text-slate-600 border-slate-200' },
  OK: { label: 'OK', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' },
  NO_MSA: { label: 'No MSA', cls: 'bg-slate-50 text-slate-500 border-slate-200' },
  OFF: { label: 'Flag 0', cls: 'bg-gray-50 text-gray-500 border-gray-200' },
}
const WARN_STATES = new Set(['HOLDS', 'MAY_LIMIT', 'MISMATCH', 'NO_PLAN'])
const ROLE_TIP = {
  Gate: 'Primary grid: ALLOC_FLAG needs every applied Primary grid’s value to still need stock (gate), and it caps allocation.',
  Cap: 'Secondary grid with sec-cap on: caps what a value can take (MBQ × cap % − stock); MBQ 0 is a hard block.',
  Rank: 'Secondary grid, sec-cap off: only ranks options (SEC_CT%) — it does not hold stock back.',
  None: 'Group None: no effect on allocation.',
}

// MAJ_CAT matrix + By grid: what a grid column does in allocation (matrix:
// columns[].GROUP / CAPS from grid_hierarchy_report.py, the same reading as the
// CAPS / RANK columns; By grid: grids[].ROLE from grid_hierarchy_need.py)
const GRID_BANDS = [
  { key: 'GATE', label: 'CAP · PRIMARY (GATE)', head: 'bg-rose-100 text-rose-800', th: 'bg-rose-50', line: 'border-l-rose-300',
    tip: 'Primary grid: 1 = the grid gates ALLOC_FLAG (PRI_CT%) and caps allocation' },
  { key: 'CAP', label: 'CAP · SECONDARY (SEC-CAP ON)', head: 'bg-amber-100 text-amber-800', th: 'bg-amber-50', line: 'border-l-amber-300',
    tip: 'Secondary grid with sec-cap on: 1 = counted in SEC_CT% (rank) and caps what a value can take (MBQ × cap % − stock)' },
  { key: 'RANK', label: 'RANK / PRIORITY ONLY', head: 'bg-sky-100 text-sky-800', th: 'bg-sky-50', line: 'border-l-sky-300',
    tip: 'Secondary grid, sec-cap off: 1 = counted in SEC_CT% (option rank) only — it does not hold stock back' },
  { key: 'OTHER', label: 'NO CAP OR RANK', head: 'bg-gray-200 text-gray-600', th: 'bg-gray-100', line: 'border-l-gray-300',
    tip: 'Labels (Y/N), grids in group None and columns with no Active grid — they neither cap nor rank' },
]
const CAP_BANDS = new Set(['GATE', 'CAP'])
const ROLE_BAND = { Gate: 'GATE', Cap: 'CAP', Rank: 'RANK', None: 'OTHER' }
const CAP_ONLY_TIP = 'Only the grids that cap allocation: Primary (gate + cap) and Secondary with sec-cap on.\n'
  + 'Uncheck to see every grid, grouped: cap · Primary, cap · sec-cap on, rank / priority only, no cap or rank.'
const bandOf = (c) => (c.CAPS ? (c.GROUP === 'Primary' ? 'GATE' : 'CAP')
  : c.KIND === 'GRID' && c.GROUP === 'Secondary' ? 'RANK' : 'OTHER')

// MSA vs Alloc Review of a MAJ_CAT (opened on a grid's tab when given), with a
// way back to exactly here (row highlighted)
const msaReviewHref = (mc, grid) => {
  const here = new URLSearchParams(window.location.search)
  here.set('hl', mc)
  const back = `${window.location.pathname}?${here.toString()}`
  return `/reports/msa-alloc?mc=${encodeURIComponent(mc)}${grid ? `&tab=${encodeURIComponent(grid)}` : ''}&back=${encodeURIComponent(back)}`
}

function McLink({ mc, onOpen, extra }) {
  return (
    <span className="inline-flex items-center gap-1">
      <button onClick={e => { e.stopPropagation(); onOpen(mc) }} title={`Open ${mc} in MSA vs Alloc Review (with a link back here)`}
        className="font-semibold text-gray-800 hover:text-indigo-700 hover:underline">{mc}</button>
      <ExternalLink size={10} className="text-gray-300" />
      {extra}
    </span>
  )
}

// 1 / 0 / Y / N cell
function FlagCell({ v, label, pending, hist, follows, editable, onClick, periods, warn, onWarn, waiting, onWaiting }) {
  const s = v == null || String(v).trim() === '' ? null : String(v).trim()
  const cls = s == null ? 'text-gray-300'
    : label
      ? (s === 'Y' ? 'bg-teal-100 text-teal-800' : s === 'N' ? 'bg-gray-100 text-gray-500' : 'bg-red-100 text-red-700')
      : (s === '1' ? 'bg-indigo-100 text-indigo-800' : s === '0' ? 'bg-gray-100 text-gray-400' : 'bg-red-100 text-red-700')
  const tip = [
    pending ? `Not saved yet: ${shown0(pending.old)} → ${shown0(pending.value)}` : null,
    follows ? `Follows ${follows} — not edited by hand` : null,
    hist ? `Changed ${hist.n}× · last ${hist.at} by ${hist.by}: ${hist.action === 'INSERT' ? '(no row)' : shown0(hist.frm)} → ${shown0(hist.to)}${hist.remarks ? ` · "${hist.remarks}"` : ''}` : null,
    ...(periods || []).map(p => `Dated #${p.id}: ${periodText(p)}`),
    waiting ? `Waiting for approval in REQ-${waiting} — not changed until it is approved` : null,
    editable && !pending && !waiting ? 'Click to change' : null,
  ].filter(Boolean).join('\n')
  const running = periods?.some(p => p.status === 'ACTIVE')
  return (
    <span title={tip || undefined} onClick={editable ? (waiting ? onWaiting : onClick) : undefined}
      className={`relative inline-flex items-center gap-0.5 ${editable ? 'cursor-pointer' : ''}`}>
      {pending ? (
        <span className="inline-flex items-center gap-0.5 px-1 rounded bg-amber-100 ring-1 ring-amber-400 text-[11px] font-semibold text-amber-800">
          <span className="line-through opacity-60">{shown0(pending.old)}</span>→{shown0(pending.value)}
        </span>
      ) : (
        <span className={`inline-block min-w-[20px] text-center px-1 rounded text-[11px] font-semibold ${cls} ${editable ? 'hover:ring-1 hover:ring-indigo-400' : ''}`}>{s ?? '·'}</span>
      )}
      {follows && <Lock size={9} className="text-gray-300" />}
      {periods?.length > 0 && <CalendarClock size={10} className={running ? 'text-amber-600' : 'text-sky-600'} />}
      {waiting && <Clock size={10} className="text-amber-600" />}
      {warn && (
        <button onClick={e => { e.stopPropagation(); onWarn?.() }}
          title={`${NEED_STATE[warn.STATE]?.label}: ${warn.READING}\nClick for the values (By grid)`}
          className="leading-none">
          <AlertTriangle size={10} className={NEED_STATE[warn.STATE]?.icon || 'text-amber-500'} />
        </button>
      )}
      {hist && <span className="absolute -top-0.5 -right-1.5 w-1.5 h-1.5 rounded-full bg-violet-500" />}
    </span>
  )
}

// ── save dialog: the changes, remarks (required), conflicts ───────────────
// From is required; then a To date or Continue (no end date) — one of the two.
// canContinue = Edit (Continue, no end date); canTo = Add (a change with From and To dates)
// resend = a returned request being corrected: its dates and remarks to start from, a reply to the approver
function SaveDialog({ list, colInfo, onClose, onSave, saving, conflicts, errors, canContinue = true, canTo = true, resend = null }) {
  const [remarks, setRemarks] = useState(resend?.REMARKS || '')
  const [reply, setReply] = useState('')
  const [route, setRoute] = useState(null)          // { direct, error } — who approves (RoutePreview)
  const today = todayIso()
  const [from, setFrom] = useState(resend?.VALID_FROM && resend.VALID_FROM > today ? resend.VALID_FROM : today)
  const [to, setTo] = useState(resend?.VALID_TO && resend.VALID_TO >= today ? resend.VALID_TO : '')
  const [cont, setCont] = useState(resend ? !!resend.HAS_CONTINUE && !resend.VALID_TO && canContinue : canContinue && !canTo)
  const follows = [...new Set(list.map(c => colInfo[c.column]?.FOLLOWED_BY).filter(Boolean))]
  const later = from > today
  const badDates = !from || from < today || (!cont && to && to < from)
  const missing = !cont && !to
  const when = badDates || missing ? '' : later
    ? `Nothing changes now. On ${dmy(from)} the new value${list.length > 1 ? 's are' : ' is'} set${cont ? ' and stays until someone changes it' : `, and on ${dmy(nextDay(to))} the value of ${dmy(from)} comes back`}.`
    : cont
      ? 'Changed now and stays until someone changes it.'
      : `Changed now; on ${dmy(nextDay(to))} the old value comes back by itself (unless someone changes the cell before that).`
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-2xl max-h-[85vh] flex flex-col">
        <div className="flex items-center px-4 py-3 border-b border-gray-100">
          <span className="font-semibold text-gray-800 text-sm">{resend ? `Resend REQ-${resend.REQ_ID} — ` : 'Save '}{list.length} change{list.length > 1 ? 's' : ''} on {new Set(list.map(c => c.maj_cat)).size} MAJ_CAT(s)</span>
          <button onClick={onClose} className="ml-auto"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-3">
          {conflicts?.length > 0 && (
            <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700">
              <div className="font-semibold mb-1">Someone else changed these values after you loaded the page — nothing was saved. Refresh and redo them.</div>
              <table className="w-full">
                <thead><tr className="text-left"><th>MAJ_CAT</th><th>COLUMN</th><th>YOU SAW</th><th>NOW</th></tr></thead>
                <tbody>{conflicts.map(c => (
                  <tr key={c.MAJ_CAT + c.COLUMN}><td>{c.MAJ_CAT}</td><td>{c.COLUMN}</td><td>{shown0(c.YOU_SAW)}</td><td className="font-semibold">{shown0(c.NOW)}</td></tr>
                ))}</tbody>
              </table>
            </div>
          )}
          <table className="w-full">
            <thead className="bg-slate-50 text-gray-600">
              <tr><th className="text-left px-2 py-1">MAJ_CAT</th><th className="text-left px-2 py-1">COLUMN</th><th className="text-left px-2 py-1">FROM</th><th className="text-left px-2 py-1">TO</th></tr>
            </thead>
            <tbody>
              {list.map(c => (
                <tr key={c.maj_cat + c.column} className="border-b border-gray-100">
                  <td className="px-2 py-0.5 font-medium">{c.maj_cat}</td>
                  <td className="px-2 py-0.5">{c.column}</td>
                  <td className="px-2 py-0.5 text-gray-500">{c.newRow ? '(no row)' : shown0(c.old)}</td>
                  <td className="px-2 py-0.5 font-semibold text-amber-700">{shown0(c.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {follows.length > 0 && (
            <div className="text-gray-500">{follows.join(', ')} will follow automatically (through Merge Rules) and are logged too.</div>
          )}
          {errors?.length > 0 && (
            <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700">
              <div className="font-semibold mb-1">Not saved — fix these first:</div>
              {errors.map((e, i) => <div key={i}>{e.where || `${e.MAJ_CAT} · ${e.COLUMN}`}: {e.error}</div>)}
            </div>
          )}
          <div className="p-2 rounded border border-gray-200 bg-slate-50">
            <div className="font-semibold text-gray-700 mb-1 flex items-center gap-1"><CalendarClock size={13} /> When</div>
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-1">From <span className="text-red-500">*</span>
                <input type="date" value={from} min={today} required onChange={e => setFrom(e.target.value || today)}
                  className="border border-gray-300 rounded px-1 py-0.5" />
              </label>
              <label className={`flex items-center gap-1 ${cont ? 'text-gray-400' : ''}`}>To {!cont && <span className="text-red-500">*</span>}
                {cont
                  ? <span className="border border-gray-200 rounded px-2 py-0.5 bg-gray-100 italic">continues</span>
                  : <input type="date" value={to} min={from || today} required onChange={e => setTo(e.target.value)}
                      className={`border rounded px-1 py-0.5 ${missing ? 'border-red-300' : 'border-gray-300'}`} />}
              </label>
              <label className={`flex items-center gap-1 ${canContinue && canTo ? 'cursor-pointer' : 'text-gray-400'}`}
                title={!canContinue ? 'Your role cannot make a change with no end date (Settings → Roles: Continue)'
                  : !canTo ? 'Your role can make changes with no end date only (Settings → Roles: From–To dates)' : undefined}>
                <input type="checkbox" checked={cont} disabled={!(canContinue && canTo)} onChange={e => setCont(e.target.checked)} />
                Continue (no end date)
                {!canContinue && <span className="inline-flex items-center gap-0.5 text-[11px]"><Lock size={10} /> not in your role — set a To date</span>}
              </label>
            </div>
            <div className={`mt-1 ${badDates || missing ? 'text-red-600' : 'text-gray-600'}`}>
              {badDates ? 'From must be today or later, and To not before From.'
                : missing ? (canContinue ? 'Set a To date, or tick Continue (no end date).' : 'Set a To date.')
                  : route && !route.direct && !route.error
                    ? `Once approved: ${when.charAt(0).toLowerCase()}${when.slice(1)} (a From date passed while it waits starts on the day it is approved)`
                    : when}
            </div>
          </div>
          <div>
            <label className="font-semibold text-gray-700">Remarks <span className="text-red-500">*</span></label>
            <textarea value={remarks} onChange={e => setRemarks(e.target.value)} rows={3} maxLength={1000} autoFocus
              placeholder="Why are these values changed? (kept in the history with your name and the time)"
              className="mt-1 w-full border border-gray-300 rounded p-2 focus:outline-none focus:border-indigo-400" />
          </div>
          {resend && (
            <div>
              <label className="font-semibold text-gray-700">Reply to the approver <span className="text-red-500">*</span></label>
              {resend.RETURNED_BY && <div className="text-orange-800">Returned by {resend.RETURNED_BY}{resend.RETURN_COMMENT ? `: “${resend.RETURN_COMMENT}”` : ''}</div>}
              <textarea value={reply} onChange={e => setReply(e.target.value)} rows={2} maxLength={900}
                placeholder="What you changed (kept in the trail and sent to the approvers)"
                className="mt-1 w-full border border-gray-300 rounded p-2 focus:outline-none focus:border-indigo-400" />
            </div>
          )}
          <div>
            <div className="font-semibold text-gray-700 mb-1">Approval</div>
            <RoutePreview changes={list.map(c => ({ maj_cat: c.maj_cat, column: c.column, value: c.value, old: c.old, valid_from: from, no_end: cont }))}
              onState={setRoute} />
          </div>
          <div className="text-gray-400">Listing reads the table at run time — a change counts from the next listing run on or after its date (once approved).</div>
        </div>
        <div className="flex justify-end gap-2 px-4 py-3 border-t border-gray-100">
          <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
          <button onClick={() => onSave(remarks, from, cont ? null : to, cont, reply)}
            disabled={saving || remarks.trim().length < 3 || badDates || missing || !route || !!route.error || (resend && reply.trim().length < 3)}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />} {resend ? `Resend REQ-${resend.REQ_ID}` : route?.direct ? 'Save with remarks' : 'Submit for approval'}
          </button>
        </div>
      </div>
    </div>
  )
}

// ── MAJ_CAT matrix tab ────────────────────────────────────────────────────
function MatrixTab({ data, acc, onSaved, openHistory, openPeriods, openByGrid, openMsa, warnOf, highlight, resend, onResendDone, onResendCancel }) {
  const [stockOnly, setStockOnly] = useState(true)
  const [capOnly, setCapOnly] = useState(true)      // only the grids that cap allocation
  // back from MSA vs Alloc Review: bring the MAJ_CAT's row into view
  useEffect(() => {
    if (!highlight) return
    const t = setTimeout(() => {
      const tr = [...document.querySelectorAll('tr[data-rk]')].find(x => x.dataset.rk === highlight)
      tr?.scrollIntoView({ block: 'center' })
    }, 300)
    return () => clearTimeout(t)
  }, [highlight])
  const [editing, setEditing] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [pending, setPending] = useState({})        // { MAJ_CAT: { COLUMN: { old, value } } }
  const [dialog, setDialog] = useState(null)        // { conflicts }
  const [saving, setSaving] = useState(false)
  const [bulk, setBulk] = useState({ col: '', val: '' })
  const [onlyReq, setOnlyReq] = useState(true)      // correcting a returned request: show just its MAJ_CATs
  // a returned request to correct: its cells become the unsaved changes (from today's values)
  useEffect(() => {
    if (!resend) return
    const cur = Object.fromEntries(data.matrix.map(r => [r.MAJ_CAT, r]))
    const p = {}
    resend.cells.filter(c => !c.WRITTEN).forEach(c => {          // a written part stays as it is
      const r = cur[c.MAJ_CAT]
      const old = r && r[c.COLUMN] != null && String(r[c.COLUMN]).trim() !== '' ? String(r[c.COLUMN]).trim() : null
      if (norm(old) === norm(c.NEW)) return            // the table holds it already
      p[c.MAJ_CAT] = { ...(p[c.MAJ_CAT] || {}), [c.COLUMN]: { old, value: c.NEW } }
    })
    setPending(p); setEditing(true); setStockOnly(false); setOnlyReq(true)
  }, [resend?.REQ_ID])   // eslint-disable-line react-hooks/exhaustive-deps

  const colInfo = useMemo(() => {
    const m = Object.fromEntries(data.columns.map(c => [c.COLUMN, { ...c }]))
    data.columns.forEach(c => { if (c.DERIVED_FROM && m[c.DERIVED_FROM]) m[c.DERIVED_FROM].FOLLOWED_BY = c.COLUMN })
    return m
  }, [data.columns])
  const flagDefs = useMemo(() => data.columns.filter(c => c.KIND !== 'KEY').map(c => ({ ...c, BAND: bandOf(c) })),
    [data.columns])
  const shownDefs = capOnly ? flagDefs.filter(c => CAP_BANDS.has(c.BAND)) : flagDefs
  const editCols = shownDefs.filter(c => c.EDIT)
  const rows = useMemo(() => {
    if (resend && onlyReq) {
      const keep = new Set([...resend.cells.filter(c => !c.WRITTEN).map(c => c.MAJ_CAT), ...Object.keys(pending)])
      return data.matrix.filter(x => keep.has(x.MAJ_CAT))
    }
    return stockOnly ? data.matrix.filter(x => x.IN_MSA === 'Y' && (x.MSA_FNL_Q || 0) > 0) : data.matrix
  }, [data.matrix, stockOnly, resend, onlyReq, pending])
  const byMc = useMemo(() => Object.fromEntries(data.matrix.map(r => [r.MAJ_CAT, r])), [data.matrix])

  const setCell = useCallback((r, col, value) => {
    setPending(p => {
      const old = r[col] == null || String(r[col]).trim() === '' ? null : String(r[col]).trim()
      const cur = { ...(p[r.MAJ_CAT] || {}) }
      if (norm(value) === norm(old) && !r.NOT_IN_TABLE) delete cur[col]
      else cur[col] = { old, value }
      const n = { ...p }
      if (Object.keys(cur).length) n[r.MAJ_CAT] = cur
      else delete n[r.MAJ_CAT]
      return n
    })
  }, [])
  const cycle = (r, c) => {
    const opts = c.EDIT
    const eff = pending[r.MAJ_CAT]?.[c.COLUMN]?.value ?? r[c.COLUMN]
    const i = opts.indexOf(norm(eff))
    setCell(r, c.COLUMN, opts[(i + 1) % opts.length])
  }
  const list = useMemo(() => Object.entries(pending).flatMap(([mc, cols]) => Object.entries(cols).map(([column, v]) => ({
    maj_cat: mc, column, old: v.old, value: v.value, newRow: !!byMc[mc]?.NOT_IN_TABLE,
  }))), [pending, byMc])

  const columns = useMemo(() => {
    const flagCols = shownDefs.map(c => ({
      key: c.COLUMN, label: c.COLUMN, align: 'right', band: c.BAND,
      value: r => (r[c.COLUMN] == null ? '' : String(r[c.COLUMN]).trim()),
      tip: `${GRID_BANDS.find(b => b.key === c.BAND).label}\n${c.KIND}${c.GROUP ? ' · ' + c.GROUP : ''} — ${c.ROLE}${c.EDIT ? `\nValues: ${c.EDIT.join(' / ')}` : '\nNot edited here'}`,
      render: r => {
        const p = pending[r.MAJ_CAT]?.[c.COLUMN]
        const parentP = c.DERIVED_FROM ? pending[r.MAJ_CAT]?.[c.DERIVED_FROM] : null
        return (
          <FlagCell v={r[c.COLUMN]} label={!!c.EDIT && c.EDIT[0] === 'Y'} hist={r._H?.[c.COLUMN]} periods={r._P?.[c.COLUMN]}
            waiting={data.waiting?.[r.MAJ_CAT]?.[c.COLUMN]}
            onWaiting={() => toast(`${r.MAJ_CAT} · ${c.COLUMN} waits for approval in REQ-${data.waiting[r.MAJ_CAT][c.COLUMN]} — wait for it, or its maker withdraws it`, { icon: '⏳' })}
            warn={warnOf?.(r.MAJ_CAT, c.COLUMN)} onWarn={() => openByGrid(r.MAJ_CAT)}
            pending={p || (parentP ? { old: r[c.COLUMN], value: parentP.value } : null)}
            follows={editing && c.DERIVED_FROM ? c.DERIVED_FROM : null}
            editable={editing && !!c.EDIT} onClick={() => cycle(r, c)} />
        )
      },
    }))
    return [
      { key: 'MAJ_CAT', label: 'MAJ_CAT', tip: 'Click a MAJ_CAT to open it in MSA vs Alloc Review (its page has a Back button to here)', render: r => (
        <McLink mc={r.MAJ_CAT} onOpen={openMsa}
          extra={r.NOT_IN_TABLE && <span className="text-[10px] text-red-600" title="Not in ARS_GRID_HIERARCHY — Listing applies every grid">not in table</span>} />
      ) },
      { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
      { key: 'IN_MSA', label: 'IN MSA', tip: 'Has a row in ARS_MSA_TOTAL today' },
      { key: 'MSA_FNL_Q', label: 'MSA FNL_Q', align: 'right', tip: 'Allocatable stock in ARS_MSA_TOTAL today', nofilter: true },
      { key: 'REQ_REM_100', label: 'REQ_REM (100%)', align: 'right', nofilter: true,
        tip: `What the stores still need at 100% MBQ (before the run's growth %): Σ over stores of MAX(MBQ − store stock, 0) from ${data.kpis?.mj_grid_table || 'ARS_GRID_MJ'}. `
          + `Store stock includes pending allocation, so approved runs are already taken off. MJ grid built ${data.kpis?.mj_grid_built_at || '—'}, pending allocation synced since.`
          + '\nMSA FNL_Q left while REQ_REM is high = stock that could go but did not — check the grid flags of the MAJ_CAT.',
        render: r => (r.REQ_REM_100 == null ? <span className="text-gray-300" title="MAJ_CAT not in the MJ grid">—</span> : (
          <span title={`${fmt(r.REQ_STORES_SHORT)} of ${fmt(r.REQ_STORES)} stores short · MBQ ${fmt(r.MJ_MBQ)} · store stock ${fmt(r.MJ_STK)}`}
            className={r.REQ_REM_100 > 0 && (r.MSA_FNL_Q || 0) > 0 ? 'font-semibold text-rose-700' : r.REQ_REM_100 > 0 ? 'text-gray-700' : 'text-gray-400'}>
            <Fig v={r.REQ_REM_100} />
          </span>
        )) },
      ...flagCols,
      { key: 'GATE_GRIDS', label: 'GATES (PRIMARY)', tip: 'Primary grids with 1 — ALLOC_FLAG needs each of them to still need stock (MJ always counts)' },
      { key: 'CAP_GRIDS', label: 'CAPS', tip: 'Grids with 1 that cap allocation (Primary + sec-cap on)' },
      { key: 'RANK_GRIDS', label: 'RANK (SECONDARY)', tip: 'Secondary grids with 1 — counted in SEC_CT%, the option rank' },
      { key: 'GRIDS_ON', label: 'GRIDS ON', align: 'right', tip: 'Primary + Secondary grids with 1' },
      { key: 'CHANGES', label: 'TIMES CHANGED', align: 'right', tip: 'Saves from this page that changed the MAJ_CAT — click for its history',
        render: r => (r.CHANGES
          ? <button onClick={e => { e.stopPropagation(); openHistory(r.MAJ_CAT) }} className="text-violet-700 font-semibold hover:underline">{r.CHANGES}</button>
          : <span className="text-gray-300">0</span>) },
      { key: 'PERIODS', label: 'DATED', align: 'right', tip: 'Dated changes waiting or running on this MAJ_CAT — click to see them',
        render: r => (r.PERIODS
          ? <button onClick={e => { e.stopPropagation(); openPeriods(r.MAJ_CAT) }} className="inline-flex items-center gap-0.5 text-amber-700 font-semibold hover:underline"><CalendarClock size={11} />{r.PERIODS}</button>
          : <span className="text-gray-300">0</span>) },
      { key: 'LAST_CHANGED_AT', label: 'LAST CHANGED (IST)' },
      { key: 'LAST_CHANGED_BY', label: 'LAST CHANGED BY' },
    ]
  }, [data.columns, data.waiting, pending, editing, warnOf, capOnly])   // eslint-disable-line react-hooks/exhaustive-deps

  const save = async (remarks, validFrom, validTo, noEnd, reply) => {
    setSaving(true)
    try {
      const changes = list.map(c => ({
        maj_cat: c.maj_cat, column: c.column, value: c.value, old: c.old,
        valid_from: validFrom, valid_to: validTo, no_end: noEnd,
      }))
      const r = resend
        ? await gridHierarchyReportAPI.resubmit(resend.REQ_ID, { reply, remarks, changes })
        : await gridHierarchyReportAPI.save({ remarks, changes })
      toast.success(r.data?.message || 'Saved', { duration: 9000 })
      setPending({}); setDialog(null)
      window.dispatchEvent(new Event('ars:bell'))
      if (resend) { setEditing(false); onResendDone?.(resend.REQ_ID) }
      onSaved()
    } catch (e) {
      const d = e?.response?.data
      if (e?.response?.status === 409) setDialog({ conflicts: d?.conflicts || [] })
      else if (d?.errors) setDialog({ errors: d.errors })
      else setDialog({ errors: [{ where: 'Save', error: d?.detail || 'Save failed' }] })
    } finally {
      setSaving(false)
    }
  }
  const stopEditing = async () => {
    if (list.length && !await confirmDialog({
      tone: 'warn', title: `Discard ${list.length} unsaved change(s)?`, confirmLabel: 'Discard', cancelLabel: 'Keep editing',
    })) return
    setPending({}); setEditing(false)
    if (resend) onResendCancel?.()
  }

  const toolbar = (shown) => (
    <>
      <label className="flex items-center gap-1 text-xs text-gray-600" title="MAJ_CATs with a row in ARS_MSA_TOTAL and MSA_FNL_Q > 0">
        <input type="checkbox" checked={stockOnly} onChange={e => setStockOnly(e.target.checked)} /> In MSA with stock only
      </label>
      <label className="flex items-center gap-1 text-xs text-gray-600" title={CAP_ONLY_TIP}>
        <input type="checkbox" checked={capOnly} onChange={e => { setCapOnly(e.target.checked); setBulk({ col: '', val: '' }) }} />
        Cap grids only{capOnly ? ` (${shownDefs.length} of ${flagDefs.length} columns)` : ''}
      </label>
      {(acc.edit || acc.create) && !editing && (
        <button onClick={() => setEditing(true)} className="flex items-center gap-1 px-2 py-1 text-xs border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50">
          <Pencil size={12} /> Edit values
        </button>
      )}
      {acc.upload && (
        <button onClick={() => setUploading(true)} className="flex items-center gap-1 px-2 py-1 text-xs border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50">
          <Upload size={12} /> Bulk upload
        </button>
      )}
      {editing && (
        <>
          <span className="text-xs px-2 py-0.5 rounded bg-amber-50 border border-amber-200 text-amber-800">Editing — click a cell to change it</span>
          <select value={bulk.col} onChange={e => setBulk({ col: e.target.value, val: '' })} className="text-xs border border-gray-300 rounded px-1 py-1">
            <option value="">Set a column…</option>
            {editCols.map(c => <option key={c.COLUMN} value={c.COLUMN}>{c.COLUMN}</option>)}
          </select>
          {bulk.col && (
            <>
              <select value={bulk.val} onChange={e => setBulk(b => ({ ...b, val: e.target.value }))} className="text-xs border border-gray-300 rounded px-1 py-1">
                <option value="">value…</option>
                {colInfo[bulk.col]?.EDIT?.map(v => <option key={v} value={v}>{v}</option>)}
              </select>
              <button disabled={!bulk.val}
                onClick={() => { shown.forEach(r => setCell(r, bulk.col, bulk.val)); toast(`${bulk.col} = ${bulk.val} on ${shown.length} shown row(s) — not saved yet`) }}
                className="px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-40">
                Set for {shown.length} shown
              </button>
            </>
          )}
          <button onClick={stopEditing} className="px-2 py-1 text-xs text-gray-500 hover:underline">Stop editing</button>
        </>
      )}
    </>
  )

  return (
    <>
      {resend && (
        <div className="flex flex-wrap items-center gap-2 px-3 py-2 rounded border border-orange-300 bg-orange-50 text-xs text-orange-900">
          <span>Correcting <b>REQ-{resend.REQ_ID}</b> (round {resend.ROUND || 1}){resend.RETURNED_BY ? <> — returned by {resend.RETURNED_BY}{resend.RETURN_COMMENT ? <>: “{resend.RETURN_COMMENT}”</> : null}</> : null}.
            Change, add or remove cells, then <b>Review &amp; resend</b>.</span>
          <label className="flex items-center gap-1"><input type="checkbox" checked={onlyReq} onChange={e => setOnlyReq(e.target.checked)} /> Only its MAJ_CATs</label>
          <button onClick={() => { setPending({}); setEditing(false); onResendCancel?.() }} className="ml-auto px-2 py-0.5 rounded border border-orange-300 hover:bg-orange-100">Cancel correcting</button>
        </div>
      )}
      <GhTable id="matrix" rows={rows} columns={columns} rowKey={r => r.MAJ_CAT} stickyFirst bands={GRID_BANDS} scrollToKey={highlight}
        csvName="grid_hierarchy_majcat_matrix" toolbar={toolbar} maxHeight={list.length ? '58vh' : '64vh'}
        rowClass={r => (r.MAJ_CAT === highlight ? 'bg-indigo-50 outline outline-2 outline-indigo-300'
          : r.NOT_IN_TABLE ? 'bg-red-50/40' : pending[r.MAJ_CAT] ? 'bg-amber-50/50' : '')} />
      {list.length > 0 && (
        <div className="sticky bottom-0 z-20 flex items-center gap-3 px-3 py-2 bg-amber-50 border border-amber-300 rounded-lg shadow">
          <AlertTriangle size={14} className="text-amber-600" />
          <span className="text-xs text-amber-800 font-semibold">{list.length} unsaved change{list.length > 1 ? 's' : ''} on {Object.keys(pending).length} MAJ_CAT(s)</span>
          <div className="flex-1" />
          <button onClick={() => setPending({})} className="px-2 py-1 text-xs text-gray-600 hover:underline">Discard</button>
          <button onClick={() => setDialog({ conflicts: [] })}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700">
            <Save size={13} /> {resend ? `Review & resend REQ-${resend.REQ_ID}` : 'Review & save'}
          </button>
        </div>
      )}
      {dialog && (
        <SaveDialog list={list} colInfo={colInfo} conflicts={dialog.conflicts} errors={dialog.errors} saving={saving}
          canContinue={acc.edit} canTo={acc.create} resend={resend}
          onClose={() => setDialog(null)} onSave={save} />
      )}
      {uploading && (
        <UploadDialog onClose={() => setUploading(false)}
          onSaved={() => { setUploading(false); onSaved() }} />
      )}
    </>
  )
}

// ── bulk upload: template → fill → read (checked, nothing saved) → save ─────
function UploadDialog({ onClose, onSaved }) {
  const [file, setFile] = useState(null)
  const [preview, setPreview] = useState(null)
  const [reading, setReading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [remarks, setRemarks] = useState('')
  const [allRows, setAllRows] = useState(false)
  const [problems, setProblems] = useState(null)        // from the save itself
  const inputRef = useRef(null)

  const template = async () => {
    try { saveBlob(await gridHierarchyReportAPI.uploadTemplate({ all_rows: allRows }), 'grid_hierarchy_upload.xlsx') }
    catch { toast.error('Could not make the template') }
  }
  const read = async (f) => {
    setFile(f); setPreview(null); setProblems(null)
    if (!f) return
    setReading(true)
    try {
      const r = await gridHierarchyReportAPI.upload(f, '')
      setPreview(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not read the file')
    } finally {
      setReading(false)
    }
  }
  const save = async () => {
    setSaving(true); setProblems(null)
    try {
      const r = await gridHierarchyReportAPI.save({ changes: preview.changes, remarks, source: 'UPLOAD', ref: file.name })
      toast.success(r.data?.message || 'Saved', { duration: 6000 })
      onSaved()
    } catch (e) {
      const d = e?.response?.data
      if (d?.errors) setProblems(d.errors)
      else if (d?.conflicts) setProblems(d.conflicts.map(c => ({ row: c.row, MAJ_CAT: c.MAJ_CAT, COLUMN: c.COLUMN, error: `changed since the file was read — now ${shown0(c.NOW)}` })))
      else setProblems([{ error: d?.detail || 'Save failed' }])
    } finally {
      setSaving(false)
    }
  }
  const today = todayIso()
  const changes = preview?.changes || []
  const needRemarks = preview?.need_remarks || 0
  const errCols = [
    { key: 'row', label: 'ROW', align: 'right' }, { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'COLUMN', label: 'COLUMN' }, { key: 'error', label: 'PROBLEM', wrap: true, w: 380 },
  ]
  const chCols = [
    { key: 'row', label: 'ROW', align: 'right' },
    { key: 'maj_cat', label: 'MAJ_CAT' }, { key: 'column', label: 'COLUMN' },
    { key: 'old', label: 'NOW', value: r => shown0(r.old) },
    { key: 'value', label: 'NEW', render: r => <span className="font-semibold text-amber-700">{r.value}</span> },
    { key: 'when', label: 'WHEN', value: r => `${r.valid_from > today ? `from ${dmy(r.valid_from)}` : 'now'}${r.no_end ? ', continue (no end)' : ` to ${dmy(r.valid_to)}`}` },
    { key: 'remarks', label: 'REMARKS', value: r => r.remarks || '', render: r => (r.remarks || <span className="text-gray-400">(from the box below)</span>) },
  ]
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4">
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-4xl max-h-[90vh] flex flex-col">
        <div className="flex items-center px-4 py-3 border-b border-gray-100">
          <Upload size={15} className="text-indigo-600 mr-2" />
          <span className="font-semibold text-gray-800 text-sm">Bulk upload</span>
          <button onClick={onClose} className="ml-auto"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-3">
          <div className="flex flex-wrap items-center gap-2 p-2 rounded border border-gray-200 bg-slate-50">
            <span className="font-semibold text-gray-700">1 · Template</span>
            <button onClick={template} className="flex items-center gap-1 px-2 py-1 border border-gray-300 rounded bg-white hover:bg-gray-50">
              <FileSpreadsheet size={12} /> Download
            </button>
            <label className="flex items-center gap-1 text-gray-600">
              <input type="checkbox" checked={allRows} onChange={e => setAllRows(e.target.checked)} /> all MAJ_CATs (not only in MSA with stock)
            </label>
            <span className="text-gray-500 w-full">The checked file becomes one request for approval (an admin's is written at once). Change values (1 / 0, Y / N). Every changed row needs FROM_DATE (today or later, dd-mm-yyyy) and either TO_DATE or CONTINUE = Y (no end date) — not both; REMARKS per row. Only cells that differ from today's value are taken; blank cells are ignored. Long format MAJ_CAT, COLUMN, VALUE, FROM_DATE, TO_DATE, CONTINUE, REMARKS works too.</span>
          </div>
          <div className="flex flex-wrap items-center gap-2 p-2 rounded border border-gray-200 bg-slate-50">
            <span className="font-semibold text-gray-700">2 · File</span>
            <input ref={inputRef} type="file" accept=".xlsx,.xls,.csv" onChange={e => read(e.target.files?.[0] || null)} />
            {reading && <span className="inline-flex items-center gap-1 text-gray-500"><Loader2 size={12} className="animate-spin" /> Reading and checking…</span>}
          </div>
          {preview && (
            <>
              <div className="text-gray-700">
                <b>{preview.file}</b> · {fmt(preview.rows_read)} row(s) read · <b className="text-emerald-700">{fmt(changes.length)} change(s) ready</b>
                {' '}({fmt(preview.now)} from today, {fmt(preview.later)} from a later date · {fmt(preview.with_to)} with a To date, {fmt(preview.continue)} continue) · {fmt(preview.unchanged)} cell(s) same as today
                {preview.errors.length > 0 && <> · <b className="text-red-600">{preview.errors.length} problem(s) — those cells are left out</b></>}
                {preview.ignored_columns?.length > 0 && <span className="text-gray-500"> · ignored columns: {preview.ignored_columns.join(', ')}</span>}
              </div>
              {preview.errors.length > 0 && (
                <GhTable id="upload-errors" rows={preview.errors} columns={errCols} rowKey={(r, i) => i} maxHeight="22vh" csvName="grid_hierarchy_upload_problems" />
              )}
              {changes.length > 0 && (
                <GhTable id="upload-changes" rows={changes} columns={chCols} rowKey={(r, i) => i} maxHeight="30vh" csvName="grid_hierarchy_upload_changes" />
              )}
              {problems && (
                <div className="p-2 rounded border border-red-200 bg-red-50 text-red-700 max-h-40 overflow-auto">
                  <div className="font-semibold mb-1">Not saved — fix these and read the file again:</div>
                  {problems.map((e, i) => <div key={i}>{e.row ? `Row ${e.row} · ` : ''}{e.MAJ_CAT ? `${e.MAJ_CAT} · ${e.COLUMN}: ` : ''}{e.error}</div>)}
                </div>
              )}
              {changes.length > 0 && (
                <div>
                  <label className="font-semibold text-gray-700">Remarks {needRemarks > 0 ? <span className="text-red-500">* ({needRemarks} change(s) have no REMARKS in the file)</span> : <span className="text-gray-400">(optional — every row has its own)</span>}</label>
                  <textarea value={remarks} onChange={e => setRemarks(e.target.value)} rows={2} maxLength={1000}
                    placeholder="Why these values are changed — used for rows without REMARKS; kept in the history with your name, the time and the file name"
                    className="mt-1 w-full border border-gray-300 rounded p-2 focus:outline-none focus:border-indigo-400" />
                </div>
              )}
            </>
          )}
        </div>
        <div className="flex justify-end gap-2 px-4 py-3 border-t border-gray-100">
          <button onClick={onClose} className="px-3 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">Close</button>
          <button onClick={save} disabled={saving || !changes.length || (needRemarks > 0 && remarks.trim().length < 3)}
            className="flex items-center gap-1 px-3 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            {saving ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />} Submit {fmt(changes.length)} change(s)
          </button>
        </div>
      </div>
    </div>
  )
}

// ── By grid: need vs MSA per MAJ_CAT × grid, value drill ─────────────────
const VALUES_MAX_KEY = 'gridHierarchyReport.valuesMax'

// Values window depth (grid_hierarchy_depth.py): option figures from today's grid
// rows, dispatched / could still go / options left from the MAJ_CAT's last
// approved run — MSA vs Alloc Review's own figures
const DEPTH_BANDS = (run) => [
  { key: 'OPT', label: 'OPTIONS (GRID TODAY)', head: 'bg-violet-100 text-violet-800', th: 'bg-violet-50', line: 'border-l-violet-300',
    tip: 'From the grid rows behind REQ_REM: one option’s display quantity (ACS_D) and how many options fill the need' },
  { key: 'RUN', label: run ? `LAST APPROVED RUN · ${run.BATCH_ID}` : 'LAST APPROVED RUN', head: 'bg-teal-100 text-teal-800', th: 'bg-teal-50', line: 'border-l-teal-300',
    tip: 'The MAJ_CAT’s newest approved Listing & Alloc run — the same figures as MSA vs Alloc Review' },
]
const DEPTH_TIP = {
  PCS_PER_OPT: 'Pieces one option fills at a store: ACS_D (one option’s display quantity) of the grid row — average over the short stores',
  OPT_CNT: 'OPT_CNT of the grid row: the options the display plan wants — ROUND(DISP_Q × DISP_GR_DGR × CONT ÷ ACS_D)',
  OPTS_REQUIRED: 'Options the short stores need to fill REQ_REM: Σ over stores of CEIL(REQ_REM ÷ ACS_D). Stock goes out option by option and a store takes an option only up to its option MBQ, so pieces sitting in a few options cannot fill a need for many',
  DISPATCHED: 'Pieces shipped in the last approved run (MSA vs Alloc Review’s SHIPPED)',
  COULD_GO: 'What the stock left after that run could still send: sizes the stores asked for, within their need (MSA vs Alloc Review’s COULD STILL GO). CAN GO only compares totals',
  OPTS_LEFT: 'Options with stock left after the run. Size-OK = enough sizes left to open at a store as a new option, by the run’s size check: CONT % — the sizes left cover Size CONT % of CO’s size plan (each store is judged on its own plan) — or Count — the run’s Stock % / Min sizes (else Too few sizes for new option, TBL_SIZE_LT_60)',
  NEW_OPTS_SHORT: 'Σ over the short stores of size-OK options left that the store does not hold yet — the options that could still open there. Set it against OPTIONS REQUIRED',
  MSA_OPTS_HELD: 'Options of this value with MSA that the store already has stock of (after the run) — it gets more of them only up to their option MBQ',
  NEW_OPTS: 'Size-OK options left that this store does not hold yet — the options that could still open here',
}
const DEPTH_KEYS = ['PCS_PER_OPT', 'OPTS_REQUIRED', 'DISPATCHED', 'STORES_DISPATCHED', 'COULD_GO', 'OPTS_LEFT', 'OPTS_SIZE_OK', 'NEW_OPTS_SHORT']
const sumOf = (rows, k) => rows.reduce((a, r) => a + (Number(r[k]) || 0), 0)
const totalsOf = (keys) => (shown) => Object.fromEntries(keys.map(k => [k, <Num key={k} v={sumOf(shown, k)} />]))
const sizeRuleText = (r) => (!r ? ''
  : r.MODE === 'CONT' ? (r.CONT > 0 ? `Size CONT % ${Math.round(r.CONT * 100)} of CO’s size plan` : 'Size CONT % off — any size left')
  : `Stock % ${Math.round(r.PCT * 100)}${r.MIN_SIZES > 0 ? ` or Min sizes ${r.MIN_SIZES}` : ''}`)

// a value's stores: today's need and options, the run's dispatched / could still go
function DepthStores({ pick, value, depth, max, onStore }) {
  const [d, setD] = useState(null)
  const [shortOnly, setShortOnly] = useState(true)
  useEffect(() => {
    setD(null)
    gridHierarchyReportAPI.byGridDepthStores({ maj_cat: pick.MAJ_CAT, grid: pick.GRID, value })
      .then(r => setD(r.data?.data || null))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the stores'); setD({ stores: [], options_left: [] }) })
  }, [pick, value])
  const hasRun = !!depth?.run
  const rows = useMemo(() => (d?.stores || []).filter(r => !shortOnly || r.REQ_REM > 0), [d, shortOnly])
  if (!d) return <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading the stores…</div>
  const fig = (k, cls) => r => <span className={r[k] > 0 ? cls || '' : 'text-gray-400'}><Fig v={r[k]} /></span>
  const cols = [
    { key: 'WERKS', label: 'STORE', render: r => <button onClick={e => { e.stopPropagation(); onStore(r) }} title={hasRun ? 'Its options of this value' : ''}
      className="font-semibold text-indigo-700 hover:underline">{r.WERKS}</button> },
    { key: 'ST_NAME', label: 'NAME' },
    { key: 'RDC', label: 'RDC', render: r => r.RDC || <span className="text-gray-400" title="Not in the last run">—</span> },
    { key: 'MBQ', label: 'MBQ (100%)', align: 'right' },
    { key: 'STK', label: 'STORE STOCK', align: 'right', tip: 'Incl. pending allocation' },
    { key: 'REQ_REM', label: 'REQ_REM (100%)', align: 'right', render: fig('REQ_REM', 'font-semibold text-rose-700') },
    { key: 'ACS_D', label: 'PCS / OPTION', align: 'right', band: 'OPT', tip: 'ACS_D of the grid row: one option’s display quantity' },
    { key: 'OPT_CNT', label: 'OPTIONS PLANNED', align: 'right', band: 'OPT', tip: DEPTH_TIP.OPT_CNT },
    { key: 'OPTS_REQUIRED', label: 'OPTIONS REQUIRED', align: 'right', band: 'OPT', tip: 'CEIL(REQ_REM ÷ ACS_D): options at one option’s display quantity that fill the need',
      render: r => (r.OPTS_REQUIRED == null ? <span className="text-amber-700" title="Need but no ACS_D on the grid row">no ACS_D</span> : fig('OPTS_REQUIRED', 'font-semibold text-violet-700')(r)) },
    ...(hasRun ? [
      { key: 'MSA_OPTS_HELD', label: 'MSA OPTIONS HELD', align: 'right', band: 'RUN', tip: DEPTH_TIP.MSA_OPTS_HELD },
      { key: 'NEW_OPTS', label: 'NEW OPTIONS', align: 'right', band: 'RUN', tip: DEPTH_TIP.NEW_OPTS, render: fig('NEW_OPTS', 'font-semibold text-emerald-700') },
      { key: 'DISPATCHED', label: 'DISPATCHED', align: 'right', band: 'RUN', tip: 'Shipped to this store in the value in the last approved run', render: fig('DISPATCHED', 'font-semibold') },
      { key: 'COULD_GO', label: 'COULD STILL GO', align: 'right', band: 'RUN', tip: 'What it could still take from the stock left (sizes it asked for, within its need) — MSA vs Alloc Review', render: fig('COULD_GO', 'font-semibold text-teal-700') },
    ] : []),
  ]
  const optCols = [
    { key: 'OPTION', label: 'OPTION (GEN_ART | CLR)', render: r => <span className="font-semibold text-gray-800">{r.OPTION.replace('|', ' · ')}</span> },
    { key: 'LEFT', label: 'STOCK LEFT', align: 'right', tip: 'MSA left after the run, all RDCs' },
    { key: 'SIZES_LEFT', label: 'SIZES LEFT', align: 'right', value: r => r.SIZES_LEFT, render: r => <span><Fig v={r.SIZES_LEFT} /><span className="text-gray-400"> / <Fig v={r.SIZES} /></span></span> },
    { key: 'SIZE_OK', label: 'NEW OPTION?', value: r => (r.SIZE_OK ? 'Size-OK' : 'Too few sizes'), tip: DEPTH_TIP.OPTS_LEFT,
      render: r => <span className={r.SIZE_OK ? 'text-emerald-700 font-semibold' : 'text-amber-700'}>{r.SIZE_OK ? 'Size-OK' : 'Too few sizes'}</span> },
  ]
  const short = (d.stores || []).filter(r => r.REQ_REM > 0)
  return (
    <div className="space-y-2">
      <GhTable id="bygrid-depth-stores" displayFrom="bygrid-matrix" rows={rows} columns={cols} rowKey={r => r.WERKS} bands={DEPTH_BANDS(depth?.run)}
        onRowClick={hasRun ? onStore : undefined} stickyFirst maxHeight={max ? 'calc(100vh - 420px)' : '42vh'}
        totals={totalsOf(['MBQ', 'STK', 'REQ_REM', 'OPT_CNT', 'OPTS_REQUIRED', 'NEW_OPTS', 'DISPATCHED', 'COULD_GO'])}
        csvName={`grid_need_stores_${pick.MAJ_CAT}_${pick.COLUMN}_${value}`}
        emptyText={shortOnly ? 'No store is short in this value.' : 'No stores.'}
        toolbar={(
          <label className="flex items-center gap-1 text-xs text-gray-600" title="Only stores with REQ_REM (100%) > 0; off = every store with a grid row or a shipment">
            <input type="checkbox" checked={shortOnly} onChange={e => setShortOnly(e.target.checked)} /> Short stores only ({fmt(short.length)} of {fmt((d.stores || []).length)})
          </label>
        )} />
      {hasRun && (
        <>
          <div className="font-semibold text-gray-700">Stock left after the run, by option — {fmt(d.options_left.length)} option(s), {fmt(d.options_left.filter(o => o.SIZE_OK).length)} size-OK ({sizeRuleText(d.size_rule)})</div>
          <GhTable id="bygrid-depth-optleft" displayFrom="bygrid-matrix" rows={d.options_left} columns={optCols} rowKey={r => r.OPTION}
            maxHeight="24vh" totals={totalsOf(['LEFT'])} csvName={`grid_need_options_left_${pick.MAJ_CAT}_${pick.COLUMN}_${value}`}
            emptyText="No stock left in this value after the run." />
        </>
      )}
    </div>
  )
}

// one store's MSA options of the value: what the run did with each and why.
// Options with no stock left are hidden (user, 2026-10-30) unless the store was
// dispatched some, so DISPATCHED still adds up; the tick box shows them all.
function DepthStoreOptions({ pick, value, werks, max, onOption }) {
  const [d, setD] = useState(null)
  const [allRows, setAllRows] = useState(false)
  useEffect(() => {
    setD(null)
    gridHierarchyReportAPI.byGridDepthStoreOptions({ maj_cat: pick.MAJ_CAT, grid: pick.GRID, value, werks })
      .then(r => setD(r.data?.data || null))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the options'); setD({ items: [] }) })
  }, [pick, value, werks])
  const items = d?.items || []
  const rows = useMemo(() => items.filter(r => allRows || r.LEFT >= 1 || r.SHIP_QTY > 0), [items, allRows])
  if (!d) return <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading the store’s options…</div>
  const t = d.today || {}
  const cols = [
    { key: 'GEN_ART_NUMBER', label: 'GEN_ART', tip: 'Click an option for its sizes (VAR_ART) at this store',
      render: r => (
        <button onClick={e => { e.stopPropagation(); onOption(r) }} title="Its sizes (VAR_ART) at this store"
          className="inline-flex items-center gap-0.5 font-semibold text-indigo-700 hover:underline">
          {r.GEN_ART_NUMBER}<ChevronRight size={11} className="text-indigo-300" />
        </button>
      ) },
    { key: 'CLR', label: 'CLR' },
    { key: 'DESC', label: 'DESC' },
    { key: 'LEFT', label: 'STOCK LEFT', align: 'right', tip: 'MSA left after the run, all RDCs' },
    { key: 'SIZES_LEFT', label: 'SIZES LEFT', align: 'right', value: r => r.SIZES_LEFT, tip: DEPTH_TIP.OPTS_LEFT,
      render: r => <span className={r.SIZE_OK ? 'text-emerald-700' : 'text-amber-700'} title={r.SIZE_OK ? 'Size-OK: can open as a new option' : 'Too few sizes left to open as a new option'}>
        <Fig v={r.SIZES_LEFT} /> / <Fig v={r.SIZES} /></span> },
    { key: 'OPT_TYPE', label: 'TYPE', tip: 'RL / TBC = the store holds it, TBL = new to the store' },
    { key: 'OPT_MBQ', label: 'OPTION MBQ', align: 'right', tip: 'What the store takes of this option: ACS_D + sale rate × ALC_D' },
    { key: 'OPT_STK', label: 'STORE STOCK', align: 'right', tip: 'The option’s stock at the store at the run' },
    { key: 'SHIP_QTY', label: 'DISPATCHED', align: 'right', render: r => <span className={r.SHIP_QTY > 0 ? 'font-semibold' : 'text-gray-400'}><Fig v={r.SHIP_QTY} /></span> },
    { key: 'STK_AFTER', label: 'STOCK AFTER RUN', align: 'right',
      render: r => <span className={r.AT_MBQ ? 'text-gray-500' : ''} title={r.AT_MBQ ? 'At its option MBQ — it takes no more' : ''}><Fig v={r.STK_AFTER} /></span> },
    { key: 'OPT_REQ', label: 'OPTION NEED', align: 'right', tip: 'Option MBQ − store stock at the run' },
    { key: 'GO', label: 'COULD STILL GO', align: 'right', render: r => <span className={r.GO > 0 ? 'font-semibold text-teal-700' : 'text-gray-400'}><Fig v={r.GO} /></span> },
    { key: 'STATUS', label: 'STATUS' },
    { key: 'REASON', label: 'WHY', value: r => (r.REASON ? reasonInfo(r.REASON).label : ''),
      render: r => { if (!r.REASON) return ''; const i = reasonInfo(r.REASON); return <span title={[i.why, i.fix].filter(Boolean).join('\n')}>{i.label}</span> } },
  ]
  const facts = [
    ['REQ_REM (100%)', t.REQ_REM], ['PCS / OPTION', t.ACS_D], ['OPTIONS PLANNED', t.OPT_CNT], ['OPTIONS REQUIRED', t.OPTS_REQUIRED],
    ['MSA OPTIONS HELD', t.MSA_OPTS_HELD], ['NEW OPTIONS', t.NEW_OPTS], ['DISPATCHED', t.DISPATCHED], ['COULD STILL GO', t.COULD_GO],
  ]
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-1.5">
        {facts.map(([l, v]) => (
          <div key={l} title={DEPTH_TIP[{ 'OPTIONS REQUIRED': 'OPTS_REQUIRED', 'MSA OPTIONS HELD': 'MSA_OPTS_HELD', 'NEW OPTIONS': 'NEW_OPTS', 'OPTIONS PLANNED': 'OPT_CNT' }[l]] || ''}
            className="px-2 py-1 rounded border border-gray-200 bg-gray-50 min-w-[90px]">
            <div className="text-[10px] font-semibold text-gray-500 whitespace-nowrap">{l}</div>
            <div className="text-sm font-semibold tabular-nums text-gray-800">{v == null ? '—' : fmt(v)}</div>
          </div>
        ))}
      </div>
      <GhTable id="bygrid-depth-options" displayFrom="bygrid-matrix" rows={rows} columns={cols} rowKey={r => `${r.GEN_ART_NUMBER}|${r.CLR}`}
        onRowClick={onOption} stickyFirst maxHeight={max ? 'calc(100vh - 360px)' : '48vh'} totals={totalsOf(['LEFT', 'SHIP_QTY', 'GO'])}
        csvName={`grid_need_store_options_${pick.MAJ_CAT}_${pick.COLUMN}_${value}_${werks}`}
        emptyText={allRows ? 'No MSA option of this value in the run.' : 'No option of this value has stock left (or was dispatched here).'}
        toolbar={(
          <label className="flex items-center gap-1 text-xs text-gray-600"
            title="Off: options with stock left after the run, and any the store was dispatched. On: every MSA option of the value in the run">
            <input type="checkbox" checked={allRows} onChange={e => setAllRows(e.target.checked)} />
            Stock left 0 too ({fmt(items.length - items.filter(r => r.LEFT >= 1 || r.SHIP_QTY > 0).length)})
          </label>
        )} />
    </div>
  )
}

// one option at one store, size by size (VAR_ART): the run's stock left, the
// allocator's size row there and what could still go in the size
function DepthOptionSizes({ pick, value, werks, ga, clr, max }) {
  const [d, setD] = useState(null)
  const [allRows, setAllRows] = useState(false)          // sizes with no stock left, as the options list
  const sizes = d?.sizes || []
  const rows = useMemo(() => sizes.filter(z => allRows || z.LEFT >= 1 || z.SHIP_QTY > 0), [sizes, allRows])
  useEffect(() => {
    setD(null)
    gridHierarchyReportAPI.byGridDepthOptionSizes({ maj_cat: pick.MAJ_CAT, grid: pick.GRID, value, werks, gen_art: ga, clr })
      .then(r => setD(r.data?.data || null))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the sizes'); setD({ sizes: [] }) })
  }, [pick, value, werks, ga, clr])
  if (!d) return <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading the sizes (the first option of a MAJ_CAT reads the run, up to a minute)…</div>
  const o = d.option || {}
  const why = (code) => { if (!code) return ''; const i = reasonInfo(code); return <span title={[i.why, i.fix].filter(Boolean).join('\n')}>{i.label}</span> }
  const fig = (k, cls) => r => (r[k] == null ? <span className="text-gray-300">—</span> : <span className={r[k] > 0 ? cls || '' : 'text-gray-400'}><Fig v={r[k]} /></span>)
  const cols = [
    { key: 'VAR_ART', label: 'VAR_ART', render: r => <span className="font-semibold text-gray-800">{r.VAR_ART}</span> },
    { key: 'SZ', label: 'SIZE' },
    { key: 'MSA', label: 'MSA (RUN)', align: 'right', tip: 'The run’s MSA of the size, all RDCs' },
    { key: 'LEFT', label: 'STOCK LEFT', align: 'right', tip: 'MSA left after the run, all RDCs', render: fig('LEFT', 'font-semibold') },
    { key: 'SZ_MBQ', label: 'SIZE MBQ', align: 'right', tip: 'What the store takes of this size (option MBQ × the size’s share)', render: fig('SZ_MBQ') },
    { key: 'SZ_STK', label: 'STORE SIZE STOCK', align: 'right', render: fig('SZ_STK') },
    { key: 'SZ_REQ', label: 'SIZE NEED', align: 'right', tip: 'What the store asked for in the size in the run', render: fig('SZ_REQ') },
    { key: 'SHIP_QTY', label: 'DISPATCHED', align: 'right', render: fig('SHIP_QTY', 'font-semibold') },
    { key: 'ASKED_LEFT', label: 'ASKED, NOT SENT', align: 'right', tip: 'Size need − dispatched where the allocator did not finish the size', render: fig('ASKED_LEFT', 'text-rose-700') },
    { key: 'COULD_GO', label: 'COULD STILL GO', align: 'right', tip: 'What the stock left could still send to this store in the size (within its need) — MSA vs Alloc Review', render: fig('COULD_GO', 'font-semibold text-teal-700') },
    { key: 'STATUS', label: 'STATUS' },
    { key: 'REASON', label: 'WHY', value: r => (r.REASON ? reasonInfo(r.REASON).label : ''), render: r => why(r.REASON) },
    { key: 'REMARKS', label: 'ALLOCATOR REMARK' },
  ]
  const l = d.listing
  return (
    <div className="space-y-2">
      <div className="text-gray-700">
        <span className="font-semibold">{ga} · {clr}</span> at {werks}: {fmt(o.LEFT)} left in {fmt(o.SIZES_LEFT)} of {fmt(o.SIZES)} sizes
        {o.SIZE_OK === false ? <span className="text-amber-700"> — too few sizes to open as a new option ({sizeRuleText(d.size_rule)})</span> : ''}.
        {l && <> The option did not reach the allocator here: <span className="text-amber-800">{reasonInfo(l.REASON).label}</span> (option need {fmt(l.OPTION_NEED)}, option MBQ {fmt(l.OPT_MBQ)}, store stock {fmt(l.STK_TTL)}).</>}
        {!l && !(d.sizes || []).some(z => z.IN_ALLOC) && <span className="text-gray-500"> The store had no allocator or listing row asking for this option in the run.</span>}
      </div>
      <GhTable id="bygrid-depth-sizes" displayFrom="bygrid-matrix" rows={rows} columns={cols} rowKey={r => r.VAR_ART}
        maxHeight={max ? 'calc(100vh - 360px)' : '48vh'}
        totals={totalsOf(['MSA', 'LEFT', 'SZ_MBQ', 'SZ_STK', 'SZ_REQ', 'SHIP_QTY', 'ASKED_LEFT', 'COULD_GO'])}
        csvName={`grid_need_option_sizes_${pick.MAJ_CAT}_${werks}_${ga}_${clr}`}
        emptyText={allRows ? 'No sizes of this option in the run.' : 'No size of this option has stock left (or was dispatched here).'}
        toolbar={(
          <label className="flex items-center gap-1 text-xs text-gray-600" title="Off: sizes with stock left after the run, and any the store was dispatched. On: every size of the option">
            <input type="checkbox" checked={allRows} onChange={e => setAllRows(e.target.checked)} />
            Stock left 0 too ({fmt(sizes.length - sizes.filter(z => z.LEFT >= 1 || z.SHIP_QTY > 0).length)})
          </label>
        )} />
    </div>
  )
}

function ValuesModal({ pick, onClose, openMsa, openMatrix }) {
  const [data, setData] = useState(null)
  const [depth, setDepth] = useState(null)        // last run + option figures of every value
  const [depthErr, setDepthErr] = useState('')
  // drill: null = values · { value } = its stores · { value, werks, name } = a store's options
  const [lvl, setLvl] = useState(null)
  const lvlRef = useRef(null)
  lvlRef.current = lvl
  // full screen or a window — kept for the next one opened
  const [max, setMax] = useState(() => { try { return localStorage.getItem(VALUES_MAX_KEY) === '1' } catch { return false } })
  useEffect(() => { try { localStorage.setItem(VALUES_MAX_KEY, max ? '1' : '0') } catch { /* private window */ } }, [max])
  useEffect(() => {
    // Esc steps back one level, then closes
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      const l = lvlRef.current
      if (!l) onClose()
      else setLvl(l.ga ? { value: l.value, werks: l.werks, name: l.name } : l.werks ? { value: l.value } : null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  useEffect(() => {
    gridHierarchyReportAPI.byGridValues({ maj_cat: pick.MAJ_CAT, grid: pick.GRID })
      .then(r => setData(r.data?.data || null))
      .catch(e => { toast.error(e?.response?.data?.detail || 'Could not read the values'); onClose() })
    setDepth(null)
    setDepthErr('')
    gridHierarchyReportAPI.byGridDepth({ maj_cat: pick.MAJ_CAT, grid: pick.GRID })
      .then(r => setDepth(r.data?.data || null))
      .catch(e => setDepthErr(e?.response?.data?.detail || 'Could not read the last run'))
  }, [pick])   // eslint-disable-line react-hooks/exhaustive-deps
  const dv = depth?.values || {}
  const run = depth?.run
  // the values with the depth figures; a value only the run knows (e.g. (NOT LISTED)) is added
  const rows = useMemo(() => {
    if (!data) return null
    const pickD = (d) => (d ? Object.fromEntries(DEPTH_KEYS.map(k => [k, d[k]])) : {})
    const seen = new Set()
    const out = data.values.map(r => { seen.add(r.VALUE); return { ...r, ...pickD(dv[r.VALUE]) } })
    for (const [v, d] of Object.entries(dv)) {
      if (!seen.has(v) && ((d.LEFT || 0) > 0 || (d.DISPATCHED || 0) > 0)) out.push({ VALUE: v, ...pickD(d), RUN_ONLY: true })
    }
    return out
  }, [data, depth])   // eslint-disable-line react-hooks/exhaustive-deps
  const dt = useMemo(() => Object.fromEntries(['DISPATCHED', 'COULD_GO', 'OPTS_REQUIRED', 'NEW_OPTS_SHORT', 'OPTS_LEFT', 'OPTS_SIZE_OK']
    .map(k => [k, Object.values(dv).reduce((a, d) => a + (Number(d[k]) || 0), 0)])), [depth])   // eslint-disable-line react-hooks/exhaustive-deps
  const st = NEED_STATE[pick.STATE] || {}
  const isMj = pick.COLUMN === 'MJ'
  const navigate = useNavigate()
  const canStock = useAuthStore(s => s.can)('PAGE_GRID_STOCK_VALIDATION')
  // the cell's own figures (= totals of the table below), on screen instead of only on hover
  const stats = [
    ['MBQ (100%)', fmt(pick.MBQ), 'Σ MBQ of the values over stores, before growth'],
    ['STORE STOCK', fmt(pick.STK), 'Incl. pending allocation'],
    ['REQ_REM (100%)', fmt(pick.REQ_REM), 'Σ over values and stores of MAX(MBQ − store stock, 0) — a short value is not netted against excess in another', pick.REQ_REM > 0 ? 'text-rose-700' : ''],
    ['MSA FNL_Q', fmt(pick.MSA), 'Allocatable stock of the MAJ_CAT in ARS_MSA_TOTAL today'],
    ['CAN GO', fmt(pick.CAN_GO), 'Σ over values of MIN(MSA, REQ_REM)'],
    !isMj && ['HELD BACK', fmt(pick.HELD), 'MAJ_CAT can go − this grid can go: MSA the MAJ_CAT needs that this grid keeps from going', pick.HELD > 0 ? 'text-red-700' : ''],
    ['MSA NO NEED', fmt(pick.MSA_NO_NEED), 'Σ over values of MAX(MSA − REQ_REM, 0): stock in values no store needs', pick.MSA_NO_NEED > 0 ? 'text-amber-700' : ''],
    ['NEED, NO MSA', fmt(pick.NEED_NO_MSA), 'Σ over values of MAX(REQ_REM − MSA, 0): need with no stock to send'],
    !isMj && ['VALUES WITH MBQ', `${fmt(pick.PLANNED)} / ${fmt(pick.VALUES)}`, 'Values with a plan (MBQ > 0) of all values of the grid for the MAJ_CAT'],
    depth && ['OPTIONS REQUIRED', fmt(dt.OPTS_REQUIRED), DEPTH_TIP.OPTS_REQUIRED, 'text-violet-700'],
    run && ['DISPATCHED', fmt(dt.DISPATCHED), `${DEPTH_TIP.DISPATCHED} — run ${run.BATCH_ID}`],
    run && ['COULD STILL GO', fmt(dt.COULD_GO), DEPTH_TIP.COULD_GO, 'text-teal-700'],
    run && ['NEW OPTIONS', fmt(dt.NEW_OPTS_SHORT), DEPTH_TIP.NEW_OPTS_SHORT, 'text-emerald-700'],
  ].filter(Boolean)
  // depth figure: … while the run is read, — when there is none
  const dfig = (k, cls) => r => (r[k] == null ? <span className="text-gray-300">{depth || depthErr ? '—' : '…'}</span>
    : <span className={r[k] > 0 ? cls || '' : 'text-gray-400'}><Fig v={r[k]} /></span>)
  const cols = [
    { key: 'VALUE', label: pick.COLUMN === 'MJ' ? 'LEVEL' : pick.COLUMN, tip: 'Click a value for its stores, then a store for its options',
      render: r => (
        <button onClick={e => { e.stopPropagation(); setLvl({ value: r.VALUE }) }} title={r.RUN_ONLY ? 'Only in the last run (no grid row today)' : 'Its stores'}
          className="inline-flex items-center gap-0.5 font-semibold text-indigo-700 hover:underline">
          {r.VALUE}<ChevronRight size={11} className="text-indigo-300" />
        </button>
      ) },
    { key: 'MBQ', label: 'MBQ (100%)', align: 'right' },
    { key: 'STK', label: 'STORE STOCK', align: 'right', tip: 'Incl. pending allocation' },
    { key: 'REQ_REM', label: 'REQ_REM (100%)', align: 'right', render: r => <span className={r.REQ_REM > 0 ? 'font-semibold text-rose-700' : 'text-gray-400'}><Fig v={r.REQ_REM} /></span> },
    { key: 'STORES_SHORT', label: 'STORES SHORT', align: 'right', value: r => r.STORES_SHORT, render: r => <span><Fig v={r.STORES_SHORT} /><span className="text-gray-400"> / <Fig v={r.STORES} /></span></span> },
    { key: 'MSA', label: 'MSA FNL_Q', align: 'right', render: r => <span className={r.MSA > 0 ? 'font-semibold' : 'text-gray-400'}><Fig v={r.MSA} /></span> },
    { key: 'CAN_GO', label: 'CAN GO', align: 'right', tip: 'MIN(MSA, REQ_REM) in this value' },
    { key: 'MSA_NO_NEED', label: 'MSA NO NEED', align: 'right', tip: 'MSA in this value beyond its need', render: r => <span className={r.MSA_NO_NEED > 0 ? 'font-semibold text-amber-700' : 'text-gray-400'}><Fig v={r.MSA_NO_NEED} /></span> },
    { key: 'NEED_NO_MSA', label: 'NEED, NO MSA', align: 'right' },
    { key: 'PCS_PER_OPT', label: 'PCS / OPTION', align: 'right', band: 'OPT', tip: DEPTH_TIP.PCS_PER_OPT, render: dfig('PCS_PER_OPT') },
    { key: 'OPTS_REQUIRED', label: 'OPTIONS REQUIRED', align: 'right', band: 'OPT', tip: DEPTH_TIP.OPTS_REQUIRED, render: dfig('OPTS_REQUIRED', 'font-semibold text-violet-700') },
    { key: 'DISPATCHED', label: 'DISPATCHED', align: 'right', band: 'RUN', tip: DEPTH_TIP.DISPATCHED,
      render: r => (r.DISPATCHED == null ? dfig('DISPATCHED')(r) : (
        <span title={`${fmt(r.STORES_DISPATCHED)} store(s)`}><span className={r.DISPATCHED > 0 ? 'font-semibold' : 'text-gray-400'}><Fig v={r.DISPATCHED} /></span></span>
      )) },
    { key: 'COULD_GO', label: 'COULD STILL GO', align: 'right', band: 'RUN', tip: DEPTH_TIP.COULD_GO, render: dfig('COULD_GO', 'font-semibold text-teal-700') },
    { key: 'OPTS_LEFT', label: 'OPTIONS LEFT (SIZE-OK)', align: 'right', band: 'RUN', tip: DEPTH_TIP.OPTS_LEFT,
      render: r => (r.OPTS_LEFT == null ? dfig('OPTS_LEFT')(r) : (
        <span><span className={r.OPTS_SIZE_OK > 0 ? 'font-semibold text-emerald-700' : 'text-gray-400'}><Fig v={r.OPTS_SIZE_OK} /></span><span className="text-gray-400"> / <Fig v={r.OPTS_LEFT} /></span></span>
      )) },
    { key: 'NEW_OPTS_SHORT', label: 'NEW OPTIONS (SHORT STORES)', align: 'right', band: 'RUN', tip: DEPTH_TIP.NEW_OPTS_SHORT, render: dfig('NEW_OPTS_SHORT', 'font-semibold text-emerald-700') },
  ]
  const crumb = (label, onClick, here) => (here
    ? <span className="font-semibold text-gray-800">{label}</span>
    : <button onClick={onClick} className="text-indigo-700 hover:underline">{label}</button>)
  return (
    <div className={`fixed inset-0 z-[70] bg-black/30 flex items-center justify-center ${max ? 'p-2' : 'p-4'}`} onClick={onClose}>
      <div className={`bg-white rounded-lg shadow-2xl w-full flex flex-col ${max ? 'h-full' : 'max-w-7xl max-h-[92vh]'}`} onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <LayoutGrid size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">{pick.MAJ_CAT} · {pick.COLUMN}</span>
          <span className="text-gray-500">flag {pick.FLAG ?? 'blank'} · <span title={ROLE_TIP[pick.ROLE]}>{pick.ROLE_TEXT}</span></span>
          <span className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${st.cls || ''}`}>{st.label}</span>
          <div className="flex-1" />
          <button onClick={() => openMatrix(pick.MAJ_CAT)} className="px-2 py-1 border border-gray-300 rounded hover:bg-gray-50">Flags in matrix</button>
          {!isMj && canStock && (
            <button onClick={() => navigate(`/reports/grid-stock?grid=${encodeURIComponent(pick.GRID)}&mc=${encodeURIComponent(pick.MAJ_CAT)}`)}
              title={`Open ${pick.MAJ_CAT} in Grid Stock Validation: RDC stock per ${pick.COLUMN} value against the CONT% plan, store by store`}
              className="inline-flex items-center gap-1 px-2 py-1 border border-gray-300 rounded hover:bg-gray-50">
              Grid Stock Validation <ExternalLink size={11} />
            </button>
          )}
          <button onClick={() => openMsa(pick.MAJ_CAT, isMj ? null : pick.COLUMN)}
            title={`Open ${pick.MAJ_CAT}${isMj ? '' : ` on its ${pick.COLUMN} tab`} in MSA vs Alloc Review (with a link back here)`}
            className="inline-flex items-center gap-1 px-2 py-1 border border-indigo-300 text-indigo-700 rounded hover:bg-indigo-50">
            MSA vs Alloc Review <ExternalLink size={11} />
          </button>
          <button onClick={() => setMax(m => !m)} title={max ? 'Back to a window' : 'Full screen'}
            className="p-1 border border-gray-300 rounded hover:bg-gray-50 text-gray-600">
            {max ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto text-xs space-y-2 flex-1 min-h-0">
          <div className="text-gray-700">{pick.READING}</div>
          {run && (
            <div className="text-gray-700">
              Last approved run <span className="font-semibold">{run.BATCH_ID}</span>: dispatched <span className="font-semibold">{fmt(dt.DISPATCHED)}</span>;
              the stock left could still send <span className="font-semibold text-teal-700">{fmt(dt.COULD_GO)}</span> (CAN GO above only compares totals).
              Short stores need <span className="font-semibold text-violet-700">{fmt(dt.OPTS_REQUIRED)}</span> options at one option’s display each;
              {' '}<span className="font-semibold text-emerald-700">{fmt(dt.NEW_OPTS_SHORT)}</span> new options are open to them
              ({fmt(dt.OPTS_SIZE_OK)} of {fmt(dt.OPTS_LEFT)} options left have enough sizes) — the rest of their need waits for more options, not more pieces.
            </div>
          )}
          {depthErr && <div className="text-amber-700">Last run: {depthErr}</div>}
          {depth && !run && <div className="text-amber-700">No approved Listing & Alloc run has {pick.MAJ_CAT} yet — DISPATCHED, COULD STILL GO and the options left need one.</div>}
          <div className="flex flex-wrap gap-1.5">
            {stats.map(([l, v, tip, cls]) => (
              <div key={l} title={tip} className="px-2 py-1 rounded border border-gray-200 bg-gray-50 min-w-[96px]">
                <div className="text-[10px] font-semibold text-gray-500 whitespace-nowrap">{l}</div>
                <div className={`text-sm font-semibold tabular-nums ${cls || 'text-gray-800'}`}>{v}</div>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-1 text-xs">
            {crumb('Values', () => setLvl(null), !lvl)}
            {lvl && <><ChevronRight size={12} className="text-gray-400" />{crumb(isMj ? 'Stores' : `${lvl.value} · stores`, () => setLvl({ value: lvl.value }), !lvl.werks)}</>}
            {lvl?.werks && <><ChevronRight size={12} className="text-gray-400" />{crumb(`${lvl.werks}${lvl.name ? ` ${lvl.name}` : ''} · options`, () => setLvl({ value: lvl.value, werks: lvl.werks, name: lvl.name }), !lvl.ga)}</>}
            {lvl?.ga && <><ChevronRight size={12} className="text-gray-400" />{crumb(`${lvl.ga} ${lvl.clr} · sizes`, null, true)}</>}
            {!depth && !depthErr && <span className="inline-flex items-center gap-1 text-gray-400 ml-2"><Loader2 size={11} className="animate-spin" /> Reading the last run (the first read of a MAJ_CAT can take a minute)…</span>}
          </div>
          {lvl?.ga ? <DepthOptionSizes pick={pick} value={lvl.value} werks={lvl.werks} ga={lvl.ga} clr={lvl.clr} max={max} />
            : lvl?.werks ? <DepthStoreOptions pick={pick} value={lvl.value} werks={lvl.werks} max={max}
              onOption={r => setLvl({ ...lvl, ga: r.GEN_ART_NUMBER, clr: r.CLR })} />
            : lvl ? <DepthStores pick={pick} value={lvl.value} depth={depth} max={max}
              onStore={r => setLvl({ value: lvl.value, werks: r.WERKS, name: r.ST_NAME })} />
            : !rows ? <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading the values…</div> : (
              <GhTable id="bygrid-values" displayFrom="bygrid-matrix" rows={rows} columns={cols} rowKey={r => r.VALUE} bands={DEPTH_BANDS(run)}
                onRowClick={r => setLvl({ value: r.VALUE })} maxHeight={max ? 'calc(100vh - 340px)' : '50vh'}
                totals={totalsOf(['MBQ', 'STK', 'REQ_REM', 'MSA', 'CAN_GO', 'MSA_NO_NEED', 'NEED_NO_MSA', 'OPTS_REQUIRED', 'DISPATCHED', 'COULD_GO', 'NEW_OPTS_SHORT'])}
                csvName={`grid_need_${pick.MAJ_CAT}_${pick.COLUMN}`} emptyText="No values in this grid for the MAJ_CAT." />
            )}
          <div className="text-gray-400">
            Grid {data?.table || ''}{data?.built_at ? ` built ${data.built_at}` : ''}; read {data?.computed_at || ''}. Need at 100% MBQ — the gate and the cap use the run’s growth %, so they allow a little more.
            {run && ` Last approved run ${run.BATCH_ID} (${run.AT}); new-option size rule ${sizeRuleText(depth.size_rule)}.`}
            {depth?.skipped?.length > 0 && ` Newer run(s) not approved: ${depth.skipped.map(s => `${s.BATCH_ID} (${s.SNAPSHOT.toLowerCase()})`).join(', ')}.`}
          </div>
        </div>
      </div>
    </div>
  )
}

// MAJ_CAT × grid matrix: each cell = that grid's REQ_REM (100%) for the MAJ_CAT —
// the same rows as the MAJ_CAT matrix, numbers in place of the 1 / 0 flags.
// Only grids applied to the MAJ_CAT (flag 1) show a number unless "flag 0 too".
const CELL_TONE = {
  HOLDS: 'bg-red-50 text-red-700 font-semibold ring-1 ring-red-200',
  MAY_LIMIT: 'bg-amber-50 text-amber-800 font-semibold ring-1 ring-amber-200',
  MISMATCH: 'bg-yellow-50 text-yellow-800',
  NO_PLAN: 'bg-orange-50 text-orange-700',
}

function ByGridTab({ need, data, loading, mc, setMc, reload, openMsa, openMatrix, highlight }) {
  const [stockOnly, setStockOnly] = useState(true)
  const [lookOnly, setLookOnly] = useState(false)
  const [showOff, setShowOff] = useState(false)
  const [capOnly, setCapOnly] = useState(true)      // only the grids that cap allocation
  const [pick, setPick] = useState(null)
  const applied = (c) => !!c && String(c.FLAG ?? '').trim().startsWith('1')
  const info = useMemo(() => Object.fromEntries((data?.matrix || []).map(r => [r.MAJ_CAT, r])), [data])

  const allGrids = need?.grids || []
  // "needs a look" and the columns follow the grids shown
  const grids = useMemo(() => (capOnly ? allGrids.filter(g => CAP_BANDS.has(ROLE_BAND[g.ROLE])) : allGrids),
    [allGrids, capOnly])   // eslint-disable-line react-hooks/exhaustive-deps
  const rows = useMemo(() => {
    const by = {}
    for (const c of need?.rows || []) {
      const r = by[c.MAJ_CAT] || (by[c.MAJ_CAT] = { MAJ_CAT: c.MAJ_CAT, cells: {}, IN_MSA_STOCK: c.IN_MSA_STOCK, NO_ROW: c.NO_ROW })
      r.cells[c.GRID === 'MJ' ? 'MJ' : c.COLUMN] = c
    }
    let out = Object.values(by).map(r => {
      const m = info[r.MAJ_CAT] || {}
      const look = grids.some(g => applied(r.cells[g.COLUMN]) && WARN_STATES.has(r.cells[g.COLUMN].STATE))
      return { ...r, SEG: m.SEG, DIV: m.DIV, SUB_DIV: m.SUB_DIV, MSA_FNL_Q: r.cells.MJ?.MSA, LOOK: look }
    })
    if (mc) return out.filter(r => r.MAJ_CAT === mc)
    if (stockOnly) out = out.filter(r => r.IN_MSA_STOCK)
    if (lookOnly) out = out.filter(r => r.LOOK)
    return out.sort((a, b) => a.MAJ_CAT.localeCompare(b.MAJ_CAT))
  }, [need, info, grids, mc, stockOnly, lookOnly])   // eslint-disable-line react-hooks/exhaustive-deps

  const cell = (r, key, label) => {
    const c = r.cells[key]
    if (!c) return <span className="text-gray-300" title="Not in this grid">—</span>
    const on = key === 'MJ' || applied(c)
    const st = NEED_STATE[c.STATE] || {}
    const tip = [
      `${r.MAJ_CAT} · ${label} · ${c.ROLE_TEXT} · flag ${c.FLAG ?? 'blank'}`,
      `${st.label || c.STATE}: ${c.READING}`,
      `REQ_REM ${fmt(c.REQ_REM)} · MSA ${fmt(c.MSA)} · can go ${fmt(c.CAN_GO)}${key === 'MJ' ? '' : ` · held back ${fmt(c.HELD)}`}`,
      key === 'MJ' ? '' : `Values with MBQ ${fmt(c.PLANNED)} of ${fmt(c.VALUES)} — click for them`,
    ].filter(Boolean).join('\n')
    if (!on && !showOff) {
      return <button onClick={e => { e.stopPropagation(); setPick(c) }} title={tip} className="text-gray-300 hover:text-gray-500">·</button>
    }
    const tone = on && WARN_STATES.has(c.STATE) ? CELL_TONE[c.STATE] : ''
    return (
      <button onClick={e => { e.stopPropagation(); setPick(c) }} title={tip}
        className={`inline-flex items-center gap-0.5 px-1 rounded tabular-nums hover:ring-1 hover:ring-indigo-300 ${!on ? 'text-gray-300' : tone || (c.REQ_REM > 0 ? 'text-gray-800' : 'text-gray-400')}`}>
        {on && WARN_STATES.has(c.STATE) && <AlertTriangle size={9} />}
        <Fig v={c.REQ_REM} />
      </button>
    )
  }
  const num = (r, key) => { const c = r.cells[key]; return c && (key === 'MJ' || applied(c) || showOff) ? c.REQ_REM : null }
  const cols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', tip: 'Click a MAJ_CAT to open it in MSA vs Alloc Review (its page has a Back button to here)',
      render: r => <McLink mc={r.MAJ_CAT} onOpen={openMsa}
        extra={r.LOOK && <AlertTriangle size={10} className="text-red-500" title="A grid applied to this MAJ_CAT needs a look" />} /> },
    { key: 'SEG', label: 'SEG' }, { key: 'DIV', label: 'DIV' }, { key: 'SUB_DIV', label: 'SUB_DIV' },
    { key: 'MSA_FNL_Q', label: 'MSA FNL_Q', align: 'right', nofilter: true, tip: 'Allocatable stock in ARS_MSA_TOTAL today' },
    { key: 'MJ', label: 'MJ', align: 'right', nofilter: true, value: r => num(r, 'MJ'),
      tip: 'REQ_REM (100%) of the MAJ_CAT: Σ over stores of MAX(MBQ − store stock, 0) from the MJ grid — need left after the last approved run',
      render: r => cell(r, 'MJ', 'MJ') },
    ...grids.map(g => ({
      key: g.COLUMN, label: g.COLUMN, align: 'right', nofilter: true, value: r => num(r, g.COLUMN), band: ROLE_BAND[g.ROLE] || 'OTHER',
      tip: `${g.GRID} · ${ROLE_TIP[g.ROLE]}${g.ROLE === 'Cap' && g.CAP_PCT ? ` Cap ${g.CAP_PCT}%.` : ''}\n`
        + `Cell = REQ_REM (100%) of this grid for the MAJ_CAT: Σ over its values and stores of MAX(MBQ − store stock, 0) — a short value is not netted against excess in another, so it can be above MJ. `
        + `Blank (·) = flag 0, the grid is not applied to the MAJ_CAT. Colour = the grid needs a look (hover for why).${g.BUILT_AT ? ` Grid built ${g.BUILT_AT}.` : ''}`,
      render: r => cell(r, g.COLUMN, g.COLUMN),
    })),
  ]
  const toolbar = (
    <>
      {mc ? (
        <span className="text-xs px-2 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700">
          MAJ_CAT {mc} <button onClick={() => setMc('')} className="align-middle ml-1"><X size={11} /></button>
        </span>
      ) : (
        <>
          <label className="flex items-center gap-1 text-xs text-gray-600" title="MAJ_CATs in ARS_MSA_TOTAL with MSA_FNL_Q > 0">
            <input type="checkbox" checked={stockOnly} onChange={e => setStockOnly(e.target.checked)} /> In MSA with stock only
          </label>
          <label className="flex items-center gap-1 text-xs text-gray-600" title="Only MAJ_CATs where an applied grid holds back, may limit, has stock where there is no need, or has no plan">
            <input type="checkbox" checked={lookOnly} onChange={e => setLookOnly(e.target.checked)} /> Needs a look only
          </label>
        </>
      )}
      <label className="flex items-center gap-1 text-xs text-gray-600" title="Show the need of grids with flag 0 too (grey)">
        <input type="checkbox" checked={showOff} onChange={e => setShowOff(e.target.checked)} /> Flag 0 grids too
      </label>
      <label className="flex items-center gap-1 text-xs text-gray-600" title={CAP_ONLY_TIP}>
        <input type="checkbox" checked={capOnly} onChange={e => setCapOnly(e.target.checked)} />
        Cap grids only{capOnly ? ` (${grids.length} of ${allGrids.length} grids)` : ''}
      </label>
      <button onClick={() => reload(true)} disabled={loading} title="Read the grid tables and the MSA again (otherwise kept 5 minutes)"
        className="flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
        {loading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />} Re-read
      </button>
    </>
  )
  if (!need) return <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the grid tables and the MSA…</div>
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-gray-500">
        <span>Each cell = the grid’s REQ_REM (100%) for the MAJ_CAT; only grids applied to it (flag 1). Hover a cell for MSA, can go, held back and why; click it for its values.</span>
        {[['HOLDS', 'holds back MSA the MAJ_CAT needs'], ['MAY_LIMIT', 'sec-cap may limit'], ['MISMATCH', 'stock not where the need is (rank only)'], ['NO_PLAN', 'no MBQ in any value']].map(([k, t]) => (
          <span key={k} className="inline-flex items-center gap-1"><span className={`px-1 rounded ${CELL_TONE[k]}`}>123</span>{t}</span>
        ))}
        <span>· Read {need.computed_at}</span>
      </div>
      <GhTable id="bygrid-matrix" rows={rows} columns={cols} rowKey={r => r.MAJ_CAT} csvName="grid_hierarchy_req_rem_by_grid" scrollToKey={highlight}
        toolbar={toolbar} maxHeight="64vh" stickyFirst bands={GRID_BANDS}
        rowClass={r => (r.MAJ_CAT === highlight ? 'bg-indigo-50 outline outline-2 outline-indigo-300' : '')}
        emptyText={lookOnly ? 'Nothing needs a look — every applied grid lets the MSA go where it is needed.' : 'No rows.'} />
      {pick && <ValuesModal pick={pick} onClose={() => setPick(null)} openMsa={openMsa} openMatrix={m => { setPick(null); openMatrix(m) }} />}
    </div>
  )
}

// ── Dated changes tab ─────────────────────────────────────────────────────
function PeriodsTab({ mc, setMc, canEnd, reloadKey, onChanged }) {
  const [data, setData] = useState(null)
  const [status, setStatus] = useState('OPEN')
  const [busy, setBusy] = useState(null)
  const [tick, setTick] = useState(0)
  useEffect(() => {
    let live = true
    gridHierarchyReportAPI.periods(mc ? { maj_cat: mc } : {})
      .then(r => { if (live) setData(r.data?.data || null) })
      .catch(e => toast.error(e?.response?.data?.detail || 'Could not load the dated changes'))
    return () => { live = false }
  }, [mc, reloadKey, tick])

  const act = async (p, action) => {
    const remarks = await promptDialog({
      tone: 'warn',
      title: action === 'cancel' ? `Cancel dated change #${p.ID}?` : `End dated change #${p.ID} now?`,
      body: action === 'cancel' ? 'It has not started yet, so no value changes.' : `The old value ${shown0(p.OLD_VALUE)} is put back.`,
      input: { label: 'Remarks', multiline: true },
      confirmLabel: action === 'cancel' ? 'Cancel the change' : 'End now', cancelLabel: 'Close',
    })
    if (remarks === null) return
    if (remarks.trim().length < 3) { toast.error('Remarks are required'); return }
    setBusy(p.ID)
    try {
      const r = await gridHierarchyReportAPI.endPeriod(p.ID, { action, remarks })
      toast.success(r.data?.message || 'Done')
      setTick(t => t + 1); onChanged()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Failed')
    } finally {
      setBusy(null)
    }
  }
  const rows = useMemo(() => {
    const all = data?.items || []
    if (status === 'OPEN') return all.filter(p => p.STATUS === 'PENDING' || p.STATUS === 'ACTIVE')
    if (status === 'ALL') return all
    return all.filter(p => p.STATUS === status)
  }, [data, status])
  const cols = [
    { key: 'ID', label: '#', align: 'right' },
    { key: 'STATUS', label: 'STATUS', value: r => STATUS_LABEL[r.STATUS] || r.STATUS,
      render: r => <span className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-semibold ${STATUS_STYLE[r.STATUS] || ''}`}>{STATUS_LABEL[r.STATUS] || r.STATUS}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <button onClick={() => setMc(r.MAJ_CAT)} className="font-semibold text-gray-800 hover:underline">{r.MAJ_CAT}</button> },
    { key: 'COLUMN_NAME', label: 'COLUMN' },
    { key: 'NEW_VALUE', label: 'NEW VALUE', render: r => <span className="font-semibold text-amber-700">{r.NEW_VALUE}</span> },
    { key: 'VALID_FROM', label: 'FROM', value: r => dmy(r.VALID_FROM) },
    { key: 'VALID_TO', label: 'TO', value: r => (r.VALID_TO ? dmy(r.VALID_TO) : 'continue (no end)') },
    { key: 'BACK', label: 'OLD VALUE BACK ON', tip: 'The day after TO, the value the cell had when the period started comes back',
      value: r => (r.VALID_TO ? `${dmy(nextDay(r.VALID_TO))} → ${r.STATUS === 'PENDING' ? 'value of the start day' : shown0(r.OLD_VALUE)}` : '—') },
    { key: 'BY', label: 'GIVEN BY', value: r => r.CREATED_BY_NAME || r.CREATED_BY },
    { key: 'CREATED_AT', label: 'GIVEN AT (IST)' },
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 260 },
    { key: 'STARTED_AT', label: 'STARTED' },
    { key: 'ENDED_AT', label: 'ENDED' },
    { key: 'ENDED_BY', label: 'ENDED BY', value: r => r.ENDED_BY_NAME || r.ENDED_BY || '' },
    { key: 'END_REMARKS', label: 'END REMARKS', wrap: true, w: 220 },
    { key: 'NOTE', label: 'NOTE', wrap: true, w: 240 },
    { key: 'REF', label: 'FILE' },
    ...(canEnd ? [{ key: 'ACT', label: '', nofilter: true, render: r => (
      r.STATUS === 'PENDING'
        ? <button disabled={busy === r.ID} onClick={() => act(r, 'cancel')} className="text-red-600 hover:underline">Cancel</button>
        : r.STATUS === 'ACTIVE'
          ? <button disabled={busy === r.ID} onClick={() => act(r, 'end')} className="text-amber-700 hover:underline">End now</button>
          : null) }] : []),
  ]
  const c = data?.counts || {}
  const toolbar = (
    <>
      <div className="flex rounded border border-gray-300 overflow-hidden text-xs">
        {[['OPEN', `Waiting / running (${(c.PENDING || 0) + (c.ACTIVE || 0)})`], ['PENDING', `Waiting (${c.PENDING || 0})`],
          ['ACTIVE', `Running (${c.ACTIVE || 0})`], ['REVERTED', `Old value back (${c.REVERTED || 0})`],
          ['SKIPPED', `Not put back (${c.SKIPPED || 0})`], ['ALL', 'All']].map(([k, l]) => (
          <button key={k} onClick={() => setStatus(k)} className={`px-2 py-1 ${status === k ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
        ))}
      </div>
      {mc && (
        <span className="text-xs px-2 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700">
          MAJ_CAT {mc} <button onClick={() => setMc('')} className="align-middle ml-1"><X size={11} /></button>
        </span>
      )}
    </>
  )
  if (!data) return <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the dated changes…</div>
  return (
    <div className="space-y-2">
      <div className="text-xs text-gray-500">
        A dated change starts on its FROM day and, when it has a TO date, the old value comes back the day after —
        checked every 5 minutes and again before each listing run. If someone changed the cell during the period, it is left as it is (Not put back).
        {data.job?.at && <> Last check {data.job.at}.</>}
      </div>
      <GhTable id="periods" rows={rows} columns={cols} rowKey={r => r.ID} csvName="grid_hierarchy_dated_changes" toolbar={toolbar}
        emptyText="No dated changes here." />
    </div>
  )
}

// ── Change history tab ────────────────────────────────────────────────────
function HistoryTab({ mc, setMc, reloadKey }) {
  const [view, setView] = useState('changes')
  const [hist, setHist] = useState(null)
  const [loading, setLoading] = useState(false)
  useEffect(() => {
    let live = true
    setLoading(true)
    gridHierarchyReportAPI.history(mc ? { maj_cat: mc } : {})
      .then(r => { if (live) setHist(r.data?.data || null) })
      .catch(e => toast.error(e?.response?.data?.detail || 'Could not load the history'))
      .finally(() => { if (live) setLoading(false) })
    return () => { live = false }
  }, [mc, reloadKey])

  const fromOf = (r) => (r.ACTION === 'INSERT' ? '(no row)' : shown0(r.OLD_VALUE))
  const changeCols = [
    { key: 'CHANGED_AT', label: 'CHANGED AT (IST)' },
    { key: 'WHO', label: 'CHANGED BY', value: r => r.CHANGED_BY_NAME || r.CHANGED_BY,
      render: r => <span title={r.CHANGED_BY}>{r.CHANGED_BY_NAME || r.CHANGED_BY}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <button onClick={() => setMc(r.MAJ_CAT)} className="font-semibold text-gray-800 hover:underline">{r.MAJ_CAT}</button> },
    { key: 'COLUMN_NAME', label: 'COLUMN' },
    { key: 'FROM', label: 'FROM', value: fromOf, render: r => <span className="text-gray-500">{fromOf(r)}</span> },
    { key: 'TO', label: 'TO', value: r => shown0(r.NEW_VALUE), render: r => <span className="font-semibold text-amber-700">{shown0(r.NEW_VALUE)}</span> },
    { key: 'SOURCE', label: 'HOW', value: r => (r.ACTION === 'INSERT' ? 'New row' : HOW[r.SOURCE] || r.SOURCE),
      tip: 'Edited on this page · Uploaded from a file · New row (MAJ_CAT added) · Followed parent (MERGE_<X> moved with <X>) · Period started (a dated change reached its From day) · Back to old value (the day after its To date, or ended early)' },
    { key: 'PERIOD', label: 'PERIOD', value: r => (r.PERIOD_FROM ? `${dmy(r.PERIOD_FROM)} to ${r.PERIOD_TO ? dmy(r.PERIOD_TO) : 'no end'}` : ''),
      tip: 'The dated change this belongs to' },
    { key: 'REMARKS', label: 'REMARKS', wrap: true, w: 320 },
    { key: 'REF', label: 'FILE / REQUEST', tip: 'The approval request (REQ-n) and the upload file name' },
    { key: 'APPROVED_BY', label: 'APPROVED BY', wrap: true, w: 220, tip: 'Who approved the request (Name (mobile)), or why no approval was needed' },
    { key: 'CHANGE_ID', label: 'SAVE', tip: 'One id per save — rows with the same id were saved together' },
  ]
  const summaryCols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <button onClick={() => { setMc(r.MAJ_CAT); setView('changes') }} className="font-semibold text-gray-800 hover:underline">{r.MAJ_CAT}</button> },
    { key: 'COLUMN_NAME', label: 'COLUMN' },
    { key: 'TIMES', label: 'TIMES CHANGED', align: 'right' },
    { key: 'FIRST_AT', label: 'FIRST CHANGE' },
    { key: 'FIRST_FROM', label: 'ORIGINAL VALUE', value: r => shown0(r.FIRST_FROM) },
    { key: 'LAST_AT', label: 'LAST CHANGE' },
    { key: 'LAST', label: 'LAST FROM → TO', value: r => `${shown0(r.LAST_FROM)} → ${shown0(r.LAST_TO)}` },
    { key: 'LAST_BY', label: 'LAST BY' },
    { key: 'BY', label: 'ALL WHO CHANGED IT' },
    { key: 'LAST_REMARKS', label: 'LAST REMARKS', wrap: true, w: 300 },
  ]
  const toolbar = (
    <>
      <div className="flex rounded border border-gray-300 overflow-hidden text-xs">
        {[['changes', 'Every change'], ['summary', 'Times changed']].map(([k, l]) => (
          <button key={k} onClick={() => setView(k)} className={`px-2 py-1 ${view === k ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
        ))}
      </div>
      {mc && (
        <span className="text-xs px-2 py-0.5 rounded bg-violet-50 border border-violet-200 text-violet-700">
          MAJ_CAT {mc} <button onClick={() => setMc('')} className="align-middle ml-1"><X size={11} /></button>
        </span>
      )}
      {loading && <Loader2 size={13} className="animate-spin text-gray-400" />}
    </>
  )
  if (!hist) return <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading the history…</div>
  return (
    <div className="space-y-2">
      <div className="text-xs text-gray-500">
        {fmt(hist.total)} change(s) in {fmt(hist.saves)} save(s){hist.users.length ? ` by ${hist.users.join(', ')}` : ''}.
        Only changes made on this page are logged — edits in Data Management are not.
      </div>
      {view === 'changes'
        ? <GhTable key="h-changes" id="history" rows={hist.items} columns={changeCols} rowKey={r => r.ID} csvName="grid_hierarchy_changes" toolbar={toolbar}
            emptyText="No changes saved from this page yet." />
        : <GhTable key="h-summary" id="history-summary" rows={hist.summary} columns={summaryCols} rowKey={r => r.MAJ_CAT + '|' + r.COLUMN_NAME}
            csvName="grid_hierarchy_times_changed" toolbar={toolbar} emptyText="No changes saved from this page yet." />}
    </div>
  )
}

export default function GridHierarchyReportPage() {
  const [params, setParams] = useSearchParams()
  const rawTab = params.get('tab') === 'all' ? 'mine' : params.get('tab')     // 'all' = My requests › Everyone's
  const tab = TABS.some(t => t.k === rawTab) ? rawTab : 'matrix'
  const reqId = Number(params.get('req')) || null         // a request window (from the bell / a mail / a list)
  const mc = params.get('mc') || ''
  const hl = params.get('hl') || ''              // back from MSA vs Alloc Review: the MAJ_CAT to show
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [reloadKey, setReloadKey] = useState(0)
  const [need, setNeed] = useState(null)         // By grid (also the matrix's warning marks)
  const [needLoading, setNeedLoading] = useState(false)
  // Settings → Roles › Reports › Grid Hierarchy: View / Add (change with From–To dates) /
  // Edit (Continue, no end date) / Delete (cancel / end a dated change) / Upload / Export
  // — backend checks the same codes
  // ADMIN has every action here, like SUPER_ADMIN (the approver mechanism); Approve = approve / return / reject;
  // who approves is set in Settings › Approvals (page APPROVALS)
  const can = useAuthStore(s => s.can)
  const roles = useAuthStore(s => s.roles) || []
  const admin = roles.includes('ADMIN') || roles.includes('SUPER_ADMIN')
  const acc = {
    edit: admin || can(GH_PAGE, 'EDIT'), create: admin || can(GH_PAGE, 'CREATE'), del: admin || can(GH_PAGE, 'DELETE'),
    upload: admin || can(GH_PAGE, 'UPLOAD'), export: can(GH_PAGE, 'EXPORT'),
    approve: admin || can(GH_PAGE, 'APPROVE'), settings: admin || can('APPROVALS', 'VIEW'),
  }
  const [waitN, setWaitN] = useState(0)            // requests waiting for my approval (the Approvals tab's count)
  const [resend, setResend] = useState(null)       // a returned request being corrected on the matrix
  const navigate = useNavigate()
  const openMsa = useCallback((m, grid) => navigate(msaReviewHref(m, grid)), [navigate])

  const loadNeed = useCallback(async (refresh = false) => {
    setNeedLoading(true)
    try {
      const r = await gridHierarchyReportAPI.byGrid(refresh ? { refresh: true } : {})
      setNeed(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not read the grids')
    } finally {
      setNeedLoading(false)
    }
  }, [])
  const warnMap = useMemo(() => {
    const m = {}
    ;(need?.rows || []).forEach(r => { if (r.GRID !== 'MJ' && WARN_STATES.has(r.STATE)) m[`${r.MAJ_CAT}|${String(r.COLUMN).toUpperCase()}`] = r })
    return m
  }, [need])
  const warnOf = useCallback((m, col) => warnMap[`${m}|${String(col).toUpperCase()}`], [warnMap])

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
      const r = await gridHierarchyReportAPI.report()
      setData(r.data?.data || null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not load the report')
    } finally {
      setLoading(false)
    }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => {
    if (!acc.approve) return
    gridHierarchyReportAPI.requests({ box: 'approve' }).then(r => setWaitN((r.data?.data || []).length)).catch(() => {})
  }, [acc.approve, reloadKey])
  // flags changed (save / period / reload) → readings follow; the grid figures stay cached on the server
  useEffect(() => { if (data?.exists) loadNeed() }, [data, loadNeed])

  const doExport = async () => {
    setExporting(true)
    try {
      saveBlob(await gridHierarchyReportAPI.export(), 'grid_hierarchy.xlsx')
    } catch {
      toast.error('Export failed')
    } finally {
      setExporting(false)
    }
  }
  const k = data?.kpis || {}

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex items-center gap-2">
          <Network size={22} className="text-indigo-600" />
          <div>
            <h1 className="text-lg font-bold text-gray-900">Grid Hierarchy <ScopeNote className="ml-1 align-middle" /></h1>
            <p className="text-xs text-gray-500">
              <span className="font-mono">ARS_GRID_HIERARCHY</span> — which grids apply to each MAJ_CAT (1 / 0) and its labels; every change saved here is kept with remarks.
            </p>
          </div>
        </div>
        <div className="flex-1" />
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

      {!data && loading && <div className="flex items-center gap-2 text-sm text-gray-500 py-10 justify-center"><Loader2 size={16} className="animate-spin" /> Reading ARS_GRID_HIERARCHY…</div>}
      {data && !data.exists && (
        <div className="p-4 bg-amber-50 border border-amber-200 rounded text-sm text-amber-800">
          ARS_GRID_HIERARCHY does not exist yet — Grid Builder creates it when a grid is saved or run.
        </div>
      )}

      {data?.exists && (
        <>
          <div className="flex flex-wrap gap-2">
            <Kpi label="In MSA with stock" value={fmt(k.msa_with_stock)} sub="shown by default" onClick={() => setQ({ tab: 'matrix', mc: '' })}
              tip="MAJ_CATs in ARS_MSA_TOTAL with MSA_FNL_Q > 0" />
            <Kpi label="MAJ_CATs in table" value={fmt(k.rows)} sub={`${fmt(k.not_in_msa)} with no MSA row`} onClick={() => setQ({ tab: 'matrix', mc: '' })} />
            <Kpi label="MSA MAJ_CATs covered" value={`${fmt(k.msa_covered)} / ${fmt(k.msa_majcats)}`}
              sub={k.msa_missing ? `${fmt(k.msa_missing)} missing — all grids apply` : 'none missing'}
              tone={k.msa_missing ? 'text-red-600' : 'text-emerald-700'}
              tip="MAJ_CATs of ARS_MSA_TOTAL that have a row in the table" />
            <Kpi label="Dated changes open" value={fmt(k.periods_open)} sub="waiting or running" tone="text-amber-700"
              onClick={() => setQ({ tab: 'periods', mc: '' })} tip="Changes with a From / To date that have not ended yet" />
            <Kpi label="Changes logged" value={fmt(k.changes)} sub={`${fmt(k.majcats_changed)} MAJ_CAT(s)`} tone="text-violet-700"
              onClick={() => setQ({ tab: 'history', mc: '' })} tip="Every value changed from this page, an upload or a dated change" />
          </div>

          <div className="flex gap-1 border-b border-gray-200">
            {TABS.map(t => {
              const Icon = t.icon
              const on = tab === t.k
              return (
                <button key={t.k} onClick={() => setQ({ tab: t.k })}
                  className={`flex items-center gap-1.5 px-3 py-1.5 text-xs font-semibold border-b-2 -mb-px ${on ? 'border-indigo-600 text-indigo-700' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
                  <Icon size={13} /> {t.label}
                  {t.k === 'approve' && waitN > 0 && <span className="px-1.5 rounded-full bg-amber-500 text-white text-[10px]">{waitN}</span>}
                </button>
              )
            })}
            {!(acc.edit || acc.create || acc.upload) && (
              <span className="ml-auto self-center text-[11px] text-gray-400">View only — From–To dates / Continue / Upload are ticked per role in Settings → Roles</span>
            )}
          </div>

          {tab === 'matrix' && (
            <MatrixTab data={data} acc={acc}
              onSaved={() => { load(); setReloadKey(x => x + 1) }}
              openHistory={m => setQ({ tab: 'history', mc: m })}
              openPeriods={m => setQ({ tab: 'periods', mc: m })}
              openByGrid={m => setQ({ tab: 'bygrid', mc: m, hl: '' })}
              openMsa={openMsa} warnOf={warnOf} highlight={hl}
              resend={resend} onResendCancel={() => setResend(null)}
              onResendDone={id => { setResend(null); setQ({ tab: 'mine', req: String(id) }) }} />
          )}
          {tab === 'bygrid' && (
            <ByGridTab need={need} data={data} loading={needLoading} mc={mc} setMc={m => setQ({ mc: m })} reload={loadNeed}
              openMsa={openMsa} openMatrix={m => setQ({ tab: 'matrix', mc: '', hl: m })} highlight={hl} />
          )}
          {tab === 'periods' && (
            <PeriodsTab mc={mc} setMc={m => setQ({ mc: m })} canEnd={acc.del} reloadKey={reloadKey}
              onChanged={() => { load(); setReloadKey(x => x + 1) }} />
          )}
          {tab === 'history' && <HistoryTab mc={mc} setMc={m => setQ({ mc: m })} reloadKey={reloadKey} />}
          {(tab === 'approve' || tab === 'mine') && (
            <RequestsTab box={params.get('tab') === 'all' ? 'all' : tab} openReq={id => setQ({ req: String(id) })} reloadKey={reloadKey} />
          )}
          {tab === 'levels' && <WhoApprovesTab canSettings={acc.settings} />}
          {reqId && (
            <RequestWindow id={reqId} canApprove={acc.approve} onClose={() => setQ({ req: '' })}
              onChanged={() => { load(); setReloadKey(x => x + 1) }}
              onEditOnMatrix={d => { setResend(d); setQ({ tab: 'matrix', req: '', mc: '' }) }} />
          )}
        </>
      )}
    </div>
  )
}
