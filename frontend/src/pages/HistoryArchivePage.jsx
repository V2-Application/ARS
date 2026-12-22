/*
 * Settings › History & Archive (superadmin) — per history table:
 *   X  Keep runs     the table keeps its newest X approved runs
 *   Y  Archive days  older runs move to <table>_ARCHIVE, which keeps a run
 *                    Y days (0 = no archive, blank = for ever)
 * Date-keyed archives (ET_STORE_STOCK_ARCHIVE_DATA) only lose rows older than Y days.
 * Tabs: Tables | Runs in history (session register) | Move log | Changes.
 * Preview says what the move would do (changes nothing); Run now does it on
 * this server in the background. The one-time switch of a table stays a
 * by-hand step (backend/scripts/042_history_archive.py).
 *
 * access: export-open — superadmin-only page (route and API are SUPER_ADMIN); the tables'
 * CSV still goes through GhTable's can(exportPage, 'EXPORT'), always true for a superadmin.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import {
  Archive, RefreshCw, Eye, Play, Plus, Pencil, X, AlertTriangle, Loader2, Info,
} from 'lucide-react'
import { historyArchiveAPI } from '@/services/api'
import { GhTable, Kpi, fmt } from '@/components/reports/GhTable'
import { fmtDateTime, fmtDate } from '@/utils/istTime'

const PREFS = 'historyArchive.table.'
const PAGE = 'PAGE_HISTORY_ARCHIVE'
const TABS = [
  { k: 'tables', label: 'Tables' },
  { k: 'sessions', label: 'Runs in history' },
  { k: 'runs', label: 'Move log' },
  { k: 'changes', label: 'Changes' },
]
const LOC = {
  HOT: { label: 'History', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200', tip: 'In the history table (one of its newest X runs)' },
  ARCHIVE: { label: 'Archive', cls: 'bg-indigo-50 text-indigo-700 border-indigo-200', tip: 'Moved to <table>_ARCHIVE' },
  OLD: { label: 'Old table', cls: 'bg-amber-50 text-amber-700 border-amber-200', tip: 'Left in <table>_OLD at the switch (read through <table>_ALL)' },
  PURGED: { label: 'Deleted', cls: 'bg-gray-50 text-gray-500 border-gray-200', tip: 'Past Y days (or past X with Y = 0): deleted' },
  REVERTED: { label: 'Reverted', cls: 'bg-red-50 text-red-600 border-red-200', tip: 'The approve was reverted: the run went back to parked' },
}
const STATUS_CLS = {
  DONE: 'text-emerald-700', PARTIAL: 'text-amber-700', SKIPPED: 'text-gray-500',
  WAITED: 'text-gray-500', FAILED: 'text-red-600', RUNNING: 'text-indigo-600',
}
const FIELD_LABEL = {
  HOT_KEEP_SESSIONS: 'Keep runs (X)', ARCHIVE_KEEP_DAYS: 'Archive days (Y)', IS_ON: 'On / off',
  REMARKS: 'Remarks', TABLE_GROUP: 'Group', SORT_ORDER: 'Order', SWITCHED_AT: 'Switched at',
  OLD_DROP_AFTER: 'Old table may be dropped from', ADDED: 'Table added',
}

const gb = (v) => (v == null ? '' : Number(v).toLocaleString('en-IN', { maximumFractionDigits: 2 }))
const errText = (e) => e?.response?.data?.detail || e?.message || 'Request failed'

function Pill({ loc }) {
  const l = LOC[loc] || { label: loc, cls: 'bg-gray-50 text-gray-600 border-gray-200' }
  return <span title={l.tip} className={`inline-block text-[11px] px-1.5 py-0.5 rounded border ${l.cls}`}>{l.label}</span>
}

function stateOf(p) {
  if (!p.exists) return { k: 'MISSING', label: 'Table missing', cls: 'text-red-600' }
  if (p.MODE === 'PURGE_ONLY') return { k: 'DATED', label: 'Date-keyed', cls: 'text-indigo-700' }
  if (p.switched) return { k: 'SWITCHED', label: 'Switched', cls: 'text-emerald-700' }
  return { k: 'NOT_SWITCHED', label: 'Not switched yet', cls: 'text-amber-700' }
}

const yText = (p) => {
  const y = p.ARCHIVE_KEEP_DAYS
  if (p.MODE === 'PURGE_ONLY') return y == null ? 'not set' : `${y} days`
  if (y == null) return 'for ever'
  if (y === 0) return 'no archive'
  return `${y} days`
}

// a count opens its runs; 0 is plain text
function CountLink({ n, onOpen }) {
  if (!n) return <span className="text-gray-400">{n === 0 ? '0' : ''}</span>
  return <button onClick={onOpen} className="text-indigo-600 hover:underline tabular-nums">{fmt(n)}</button>
}

function Modal({ title, onClose, children, wide }) {
  return (
    <div className="fixed inset-0 z-[60] bg-black/30 flex items-start justify-center overflow-auto py-10 px-4" onClick={onClose}>
      <div onClick={e => e.stopPropagation()} className={`bg-white rounded-lg shadow-xl w-full ${wide ? 'max-w-5xl' : 'max-w-lg'}`}>
        <div className="flex items-center justify-between px-4 py-2.5 border-b border-gray-200">
          <h3 className="text-sm font-semibold text-gray-800">{title}</h3>
          <button onClick={onClose} className="text-gray-400 hover:text-gray-600"><X size={16} /></button>
        </div>
        <div className="p-4">{children}</div>
      </div>
    </div>
  )
}

function Field({ label, hint, children }) {
  return (
    <label className="block mb-3">
      <span className="block text-xs font-medium text-gray-600 mb-1">{label}</span>
      {children}
      {hint && <span className="block text-[11px] text-gray-400 mt-0.5">{hint}</span>}
    </label>
  )
}
const inputCls = 'w-full text-sm border border-gray-300 rounded px-2 py-1.5 focus:outline-none focus:ring-1 focus:ring-indigo-300'

// ── edit one table's settings ───────────────────────────────────────────────
function EditDialog({ p, all, onClose, onSaved }) {
  const split = p.MODE === 'SPLIT'
  const [x, setX] = useState(p.HOT_KEEP_SESSIONS ?? '')
  const [y, setY] = useState(p.ARCHIVE_KEEP_DAYS ?? '')
  const [on, setOn] = useState(!!p.IS_ON)
  const [group, setGroup] = useState(p.TABLE_GROUP || '')
  const [order, setOrder] = useState(p.SORT_ORDER ?? '')
  const [remarks, setRemarks] = useState(p.REMARKS || '')
  const [saving, setSaving] = useState(false)
  const st = stateOf(p)
  const groupXs = all.filter(o => o.MODE === 'SPLIT' && o.TABLE_GROUP && o.TABLE_GROUP === group && o.TABLE_NAME !== p.TABLE_NAME
    && o.HOT_KEEP_SESSIONS).map(o => o.HOT_KEEP_SESSIONS)
  const xn = Number(x)
  const warn = []
  if (on && split && !p.switched) warn.push('Nothing moves until the table is switched (backend/scripts/042_history_archive.py prepare / switch).')
  if (split && group === 'APPROVE_RUN' && x !== '' && groupXs.length && xn < Math.min(...groupXs))
    warn.push(`An approve can only be reverted while its run is in every approve table: with X = ${xn} here the revert window becomes the last ${xn} run(s).`)
  if (split && y !== '' && Number(y) === 0) warn.push('Y = 0: runs past X are deleted, not archived.')

  const save = async () => {
    const body = { fields: [] }
    const put = (k, v, cur) => { if (v !== cur) { body[k] = v; body.fields.push(k) } }
    if (split) put('HOT_KEEP_SESSIONS', x === '' ? null : x, p.HOT_KEEP_SESSIONS ?? null)
    put('ARCHIVE_KEEP_DAYS', y === '' ? null : y, p.ARCHIVE_KEEP_DAYS ?? null)
    put('IS_ON', on, !!p.IS_ON)
    put('TABLE_GROUP', group || null, p.TABLE_GROUP || null)
    put('SORT_ORDER', order === '' ? null : order, p.SORT_ORDER ?? null)
    put('REMARKS', remarks || null, p.REMARKS || null)
    if (!body.fields.length) { onClose(); return }
    setSaving(true)
    try {
      const r = await historyArchiveAPI.update(p.TABLE_NAME, body)
      toast.success(r.data?.message || 'Saved')
      onSaved()
    } catch (e) { toast.error(errText(e)) } finally { setSaving(false) }
  }

  return (
    <Modal title={`Edit · ${p.TABLE_NAME}`} onClose={onClose}>
      <div className="text-xs text-gray-500 mb-3">
        {split ? 'History table with an archive' : 'Date-keyed archive (rows are only deleted)'} ·{' '}
        <span className={st.cls}>{st.label}</span>
      </div>
      {split && (
        <Field label="Keep runs (X)" hint="The history table keeps this many of the newest approved runs (1 or more); older runs move to the archive.">
          <input type="number" min={1} value={x} onChange={e => setX(e.target.value)} className={inputCls} />
        </Field>
      )}
      <Field label={split ? 'Archive days (Y)' : 'Keep days (Y)'}
        hint={split ? 'The archive keeps a run this many days after its approve. 0 = no archive (runs past X are deleted); blank = keep for ever.'
          : 'Rows dated more than this many days ago are deleted.'}>
        <input type="number" min={0} value={y} onChange={e => setY(e.target.value)} className={inputCls}
          placeholder={split ? 'blank = for ever' : ''} />
      </Field>
      <Field label="Group" hint="Tables in one group share one list of runs. The approve tables are APPROVE_RUN.">
        <input value={group} onChange={e => setGroup(e.target.value)} className={inputCls} />
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label="Order"><input type="number" min={0} value={order} onChange={e => setOrder(e.target.value)} className={inputCls} /></Field>
        <Field label="Nightly move">
          <label className="flex items-center gap-2 text-sm py-1.5">
            <input type="checkbox" checked={on} onChange={e => setOn(e.target.checked)} /> On for this table
          </label>
        </Field>
      </div>
      <Field label="Remarks"><textarea value={remarks} onChange={e => setRemarks(e.target.value)} rows={2} className={inputCls} /></Field>
      {warn.map(w => (
        <div key={w} className="flex gap-1.5 items-start text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mb-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> {w}
        </div>
      ))}
      <div className="flex justify-end gap-2 mt-2">
        <button onClick={onClose} className="px-3 py-1.5 text-sm border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
        <button onClick={save} disabled={saving} className="px-3 py-1.5 text-sm bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
          {saving ? 'Saving…' : 'Save'}
        </button>
      </div>
    </Modal>
  )
}

// ── add a table ─────────────────────────────────────────────────────────────
function AddDialog({ onClose, onSaved }) {
  const [f, setF] = useState({ TABLE_NAME: '', MODE: 'SPLIT', KEY_COL: 'SESSION_ID', DATE_COL: 'APPROVED_AT',
    TABLE_GROUP: '', HOT_KEEP_SESSIONS: 3, ARCHIVE_KEEP_DAYS: 30, REMARKS: '' })
  const [saving, setSaving] = useState(false)
  const set = (k) => (e) => setF(o => ({ ...o, [k]: e.target.value }))
  const split = f.MODE === 'SPLIT'
  const save = async () => {
    setSaving(true)
    try {
      const body = { ...f, HOT_KEEP_SESSIONS: split ? f.HOT_KEEP_SESSIONS : null,
        ARCHIVE_KEEP_DAYS: f.ARCHIVE_KEEP_DAYS === '' ? null : f.ARCHIVE_KEEP_DAYS }
      const r = await historyArchiveAPI.add(body)
      toast.success(r.data?.message || 'Added')
      onSaved()
    } catch (e) { toast.error(errText(e)) } finally { setSaving(false) }
  }
  return (
    <Modal title="Add a table" onClose={onClose}>
      <Field label="Table" hint="An existing table in Rep_Data. It starts off.">
        <input value={f.TABLE_NAME} onChange={set('TABLE_NAME')} className={inputCls} placeholder="e.g. ARS_BBA_HISTORY" />
      </Field>
      <Field label="Kind">
        <select value={f.MODE} onChange={e => setF(o => ({ ...o, MODE: e.target.value,
          KEY_COL: e.target.value === 'SPLIT' ? 'SESSION_ID' : 'DATE', DATE_COL: e.target.value === 'SPLIT' ? 'APPROVED_AT' : 'DATE' }))}
          className={inputCls}>
          <option value="SPLIT">History table + archive (keep X runs, archive Y days)</option>
          <option value="PURGE_ONLY">Date-keyed archive (delete rows older than Y days)</option>
        </select>
      </Field>
      <div className="grid grid-cols-2 gap-3">
        <Field label={split ? 'Run column' : 'Date column'} hint={split ? 'One value per run' : 'Its date'}>
          <input value={split ? f.KEY_COL : f.DATE_COL} onChange={split ? set('KEY_COL') : (e => setF(o => ({ ...o, KEY_COL: e.target.value, DATE_COL: e.target.value })))} className={inputCls} />
        </Field>
        {split && <Field label="Date column" hint="When the run was approved"><input value={f.DATE_COL} onChange={set('DATE_COL')} className={inputCls} /></Field>}
      </div>
      <div className="grid grid-cols-2 gap-3">
        {split && <Field label="Keep runs (X)"><input type="number" min={1} value={f.HOT_KEEP_SESSIONS} onChange={set('HOT_KEEP_SESSIONS')} className={inputCls} /></Field>}
        <Field label={split ? 'Archive days (Y)' : 'Keep days (Y)'} hint={split ? '0 = no archive, blank = for ever' : ''}>
          <input type="number" min={0} value={f.ARCHIVE_KEEP_DAYS} onChange={set('ARCHIVE_KEEP_DAYS')} className={inputCls} />
        </Field>
      </div>
      <Field label="Group" hint="Optional. Tables in one group share one list of runs.">
        <input value={f.TABLE_GROUP} onChange={set('TABLE_GROUP')} className={inputCls} />
      </Field>
      <Field label="Remarks"><textarea value={f.REMARKS} onChange={set('REMARKS')} rows={2} className={inputCls} /></Field>
      <div className="flex justify-end gap-2">
        <button onClick={onClose} className="px-3 py-1.5 text-sm border border-gray-300 rounded hover:bg-gray-50">Cancel</button>
        <button onClick={save} disabled={saving || !f.TABLE_NAME.trim()} className="px-3 py-1.5 text-sm bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
          {saving ? 'Adding…' : 'Add (off)'}
        </button>
      </div>
    </Modal>
  )
}

// ── preview result ──────────────────────────────────────────────────────────
const ACTION_LABEL = { keep: 'Stays in history', to_archive: 'Moves to archive', to_delete: 'Deleted (past X, no archive / past Y)', to_purge: 'Deleted from archive (past Y days)', to_old: 'Left in the old table at the switch' }
const COUNT_KEY = { keep: 'KEEP', to_archive: 'TO_ARCHIVE', to_delete: 'TO_DELETE', to_purge: 'TO_PURGE', to_old: 'TO_OLD' }

function PreviewDialog({ res, onClose }) {
  const [open, setOpen] = useState(null)        // { table, action }
  const rows = useMemo(() => Object.entries(res.tables || {}).map(([t, v]) => ({
    TABLE_NAME: t, MODE: v.mode, ON: v.on ? 'On' : 'Off', SKIP: v.skip || v.error || '',
    KEEP: v.keep_runs?.length ?? null, TO_ARCHIVE: v.to_archive?.length ?? null, TO_DELETE: v.to_delete?.length ?? null,
    TO_PURGE: v.to_purge?.length ?? null, TO_OLD: v.to_old?.length ?? null, OLD_DROP: v.old_drop_after || '',
    CUTOFF: v.cutoff || '', PURGE_ROWS: v.purge_rows ?? null, NOTE: v.note || '', _v: v,
  })), [res])
  const runsOf = (r, action) => {
    const v = r._v
    if (action === 'keep') {
      const hot = Object.fromEntries((v.hot || []).map(s => [String(s.key), s]))
      return (v.keep_runs || []).map(k => ({ key: k, approved_at: hot[k]?.approved_at, rows: hot[k]?.rows, action }))
    }
    return (v[action] || []).map(s => ({ ...s, action }))
  }
  const cnt = (action) => ({
    align: 'right',
    value: r => r[COUNT_KEY[action]],
    render: r => {
      const n = r[COUNT_KEY[action]]
      return n == null ? '' : <CountLink n={n} onOpen={() => setOpen({ table: r.TABLE_NAME, action })} />
    },
  })
  const columns = [
    { key: 'TABLE_NAME', label: 'Table' },
    { key: 'ON', label: 'On' },
    { key: 'KEEP', label: 'Stay in history', tip: 'Runs among the newest X of the group that are in this table', ...cnt('keep') },
    { key: 'TO_ARCHIVE', label: 'To archive', tip: 'Runs past X that move to the archive', ...cnt('to_archive') },
    { key: 'TO_DELETE', label: 'To delete', tip: 'Runs past X deleted straight away (Y = 0, or already older than Y days)', ...cnt('to_delete') },
    { key: 'TO_PURGE', label: 'Archive past Y', tip: 'Archived runs older than Y days, deleted', ...cnt('to_purge') },
    { key: 'TO_OLD', label: 'At the switch: old table', tip: 'Table not switched yet: runs the switch would leave in <table>_OLD (read through <table>_ALL), from the register', ...cnt('to_old') },
    { key: 'OLD_DROP', label: 'Old table drop from', tip: 'Table not switched yet: the day <table>_OLD could be dropped with the current Y', render: r => (r.OLD_DROP ? fmtDate(r.OLD_DROP) : '') },
    { key: 'CUTOFF', label: 'Deleted if before', tip: 'Runs / rows dated before this day are older than Y days', render: r => (r.CUTOFF ? fmtDate(r.CUTOFF) : '') },
    { key: 'PURGE_ROWS', label: 'Rows to delete', align: 'right', tip: 'Date-keyed tables: rows dated before the cut-off' },
    { key: 'SKIP', label: 'Not done because', wrap: true },
    { key: 'NOTE', label: 'Note', wrap: true },
  ]
  const opened = open && rows.find(r => r.TABLE_NAME === open.table)
  return (
    <Modal title="Preview — what the move would do (nothing changed)" onClose={onClose} wide>
      <p className="text-xs text-gray-500 mb-2">Every table, on or off. A table not switched yet shows what the switch would do with today&apos;s X and Y (from the register).</p>
      <GhTable id="preview" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} rowKey={r => r.TABLE_NAME}
        csvName="history_archive_preview" maxHeight="40vh" />
      {opened && (
        <div className="mt-3">
          <div className="flex items-center justify-between mb-1">
            <span className="text-xs font-semibold text-gray-700">{opened.TABLE_NAME} · {ACTION_LABEL[open.action]}</span>
            <button onClick={() => setOpen(null)} className="text-xs text-gray-500 hover:underline">Close</button>
          </div>
          <GhTable id="preview_runs" prefsPrefix={PREFS} exportPage={PAGE} rows={runsOf(opened, open.action)} rowKey={r => r.key}
            csvName="history_archive_preview_runs" maxHeight="30vh"
            columns={[
              { key: 'key', label: 'Run (SESSION_ID)' },
              { key: 'approved_at', label: 'Approved', render: r => fmtDateTime(r.approved_at) },
              { key: 'rows', label: 'Rows', align: 'right' },
            ]} />
        </div>
      )}
    </Modal>
  )
}

// ── page ────────────────────────────────────────────────────────────────────
export default function HistoryArchivePage() {
  const [params, setParams] = useSearchParams()
  const tab = TABS.some(t => t.k === params.get('tab')) ? params.get('tab') : 'tables'
  const fTable = params.get('table') || ''
  const fLoc = params.get('loc') || ''
  const fType = params.get('type') || ''
  const setParam = useCallback((kv) => {
    const n = new URLSearchParams(params)
    Object.entries(kv).forEach(([k, v]) => (v ? n.set(k, v) : n.delete(k)))
    setParams(n, { replace: true })
  }, [params, setParams])

  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [sessions, setSessions] = useState(null)
  const [runs, setRuns] = useState(null)
  const [changes, setChanges] = useState(null)
  const [edit, setEdit] = useState(null)
  const [adding, setAdding] = useState(false)
  const [preview, setPreview] = useState(null)
  const [busyBtn, setBusyBtn] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await historyArchiveAPI.overview()
      setData(r.data?.data)
    } catch (e) { toast.error(errText(e)) } finally { setLoading(false) }
  }, [])
  const loadTab = useCallback(async (t) => {
    try {
      if (t === 'sessions') setSessions((await historyArchiveAPI.sessions()).data?.data?.items || [])
      if (t === 'runs') setRuns((await historyArchiveAPI.runs()).data?.data?.items || [])
      if (t === 'changes') setChanges((await historyArchiveAPI.changes()).data?.data?.items || [])
    } catch (e) { toast.error(errText(e)) }
  }, [])
  useEffect(() => { load() }, [load])
  useEffect(() => { if (tab !== 'tables') loadTab(tab) }, [tab, loadTab])

  // while a Run now is going, refresh every 5 s
  const running = !!data?.run_state?.running
  useEffect(() => {
    if (!running) return undefined
    const id = setInterval(() => { load(); if (tab === 'runs') loadTab('runs') }, 5000)
    return () => clearInterval(id)
  }, [running, load, loadTab, tab])

  const pols = data?.policies || []
  const refreshAll = () => { load(); if (tab !== 'tables') loadTab(tab) }

  const doPreview = async (tables) => {
    setBusyBtn('preview')
    try {
      const r = await historyArchiveAPI.preview(tables)
      setPreview(r.data?.data)
    } catch (e) { toast.error(errText(e)) } finally { setBusyBtn('') }
  }
  const doRun = async (tables) => {
    const what = tables?.length ? tables.join(', ') : 'every table that is on'
    if (!await confirmDialog({
      tone: 'danger', title: `Run the move now for ${what}?`,
      body: 'Runs past X move to the archive and runs past Y days are deleted.',
      footnote: 'It runs in the background on this server.', confirmLabel: 'Run the move',
    })) return
    setBusyBtn('run')
    try {
      await historyArchiveAPI.run(tables)
      toast.success('Run started')
      load()
    } catch (e) { toast.error(errText(e)) } finally { setBusyBtn('') }
  }
  const toggleOn = async (p) => {
    try {
      const r = await historyArchiveAPI.update(p.TABLE_NAME, { IS_ON: !p.IS_ON, fields: ['IS_ON'] })
      toast.success(r.data?.message || 'Saved')
      load()
    } catch (e) { toast.error(errText(e)) }
  }
  const openRuns = (table, loc) => setParam({ tab: 'sessions', table, loc })

  // ── Tables tab ──
  const tableRows = useMemo(() => pols.map(p => {
    const reg = p.register || {}
    const s = p.sizes || {}
    const st = stateOf(p)
    return {
      ...p, _p: p, STATE: st.label,
      HOT_RUNS: reg.HOT?.runs ?? 0, ARCH_RUNS: reg.ARCHIVE?.runs ?? 0, OLD_RUNS: reg.OLD?.runs ?? 0,
      PURGED_RUNS: reg.PURGED?.runs ?? 0,
      HOT_GB: s.hot?.gb, HOT_ROWS: s.hot?.rows, ARCH_GB: s.archive?.gb, OLD_GB: s.old?.gb,
      OLDEST_ARCH: reg.ARCHIVE?.oldest || null,
      LAST_AT: p.last_run?.ENDED_AT || p.last_run?.STARTED_AT || null, LAST_STATUS: p.last_run?.STATUS || '',
      LAST_MSG: p.last_run?.MESSAGE || '',
    }
  }), [pols])
  const tableColumns = useMemo(() => [
    { key: 'TABLE_NAME', label: 'Table', tip: 'History table (or date-keyed archive) in Rep_Data' },
    { key: 'STATE', label: 'State', tip: 'Switched = history table + <table>_ARCHIVE in place. Not switched yet = still one table; run the switch script first.',
      render: r => { const st = stateOf(r._p); return <span className={st.cls}>{st.label}</span> } },
    { key: 'IS_ON', label: 'On', tip: 'Whether the nightly move (and Run now) works on this table. Click to switch.',
      value: r => (r.IS_ON ? 'On' : 'Off'),
      render: r => (
        <button onClick={() => toggleOn(r._p)} title={r.IS_ON ? 'On — click to turn off' : 'Off — click to turn on'}
          className={`text-[11px] px-2 py-0.5 rounded-full border ${r.IS_ON ? 'bg-emerald-50 border-emerald-300 text-emerald-700' : 'bg-gray-50 border-gray-300 text-gray-500'}`}>
          {r.IS_ON ? 'On' : 'Off'}
        </button>
      ) },
    { key: 'HOT_KEEP_SESSIONS', label: 'Keep runs (X)', align: 'right', tip: 'The history table keeps this many of the newest approved runs',
      value: r => (r.MODE === 'SPLIT' ? r.HOT_KEEP_SESSIONS : null) },
    { key: 'ARCHIVE_KEEP_DAYS', label: 'Archive days (Y)', align: 'right', tip: 'The archive keeps a run this many days (0 = no archive, blank = for ever). Date-keyed: rows older than Y days are deleted.',
      value: r => yText(r._p) },
    { key: 'HOT_RUNS', label: 'Runs in history', align: 'right', tip: 'Runs the register shows in the history table — click to see them',
      render: r => <CountLink n={r.HOT_RUNS} onOpen={() => openRuns(r.TABLE_NAME, 'HOT')} /> },
    { key: 'HOT_GB', label: 'History GB', align: 'right', value: r => r.HOT_GB, render: r => gb(r.HOT_GB) },
    { key: 'ARCH_RUNS', label: 'Runs in archive', align: 'right',
      render: r => <CountLink n={r.ARCH_RUNS} onOpen={() => openRuns(r.TABLE_NAME, 'ARCHIVE')} /> },
    { key: 'ARCH_GB', label: 'Archive GB', align: 'right', value: r => r.ARCH_GB, render: r => gb(r.ARCH_GB) },
    { key: 'OLD_RUNS', label: 'Runs in old table', align: 'right', tip: 'Runs left in <table>_OLD at the switch',
      render: r => <CountLink n={r.OLD_RUNS} onOpen={() => openRuns(r.TABLE_NAME, 'OLD')} /> },
    { key: 'OLD_GB', label: 'Old table GB', align: 'right', value: r => r.OLD_GB, render: r => gb(r.OLD_GB) },
    { key: 'OLD_DROP_AFTER', label: 'Old table drop from', tip: 'From this day <table>_OLD may be dropped (scripts/042_history_archive.py drop-old)',
      render: r => (r.OLD_DROP_AFTER ? fmtDate(r.OLD_DROP_AFTER) : '') },
    { key: 'PURGED_RUNS', label: 'Runs deleted', align: 'right',
      render: r => <CountLink n={r.PURGED_RUNS} onOpen={() => openRuns(r.TABLE_NAME, 'PURGED')} /> },
    { key: 'LAST_AT', label: 'Last move', render: r => (r.LAST_AT ? fmtDateTime(r.LAST_AT, { label: false }) : '') },
    { key: 'LAST_STATUS', label: 'Result', render: r => <span className={STATUS_CLS[r.LAST_STATUS] || ''}>{r.LAST_STATUS}</span> },
    { key: 'LAST_MSG', label: 'Last message', wrap: true },
    { key: 'TABLE_GROUP', label: 'Group' },
    { key: 'REMARKS', label: 'Remarks', wrap: true },
    { key: 'ACT', label: '', nofilter: true, value: () => '',
      render: r => (
        <span className="inline-flex gap-2">
          <button onClick={() => setEdit(r._p)} title="Edit X, Y, on/off" className="text-gray-500 hover:text-indigo-600"><Pencil size={13} /></button>
          <button onClick={() => doPreview([r.TABLE_NAME])} title="Preview this table" className="text-gray-500 hover:text-indigo-600"><Eye size={13} /></button>
          {r.IS_ON && <button onClick={() => doRun([r.TABLE_NAME])} disabled={running} title="Run now for this table" className="text-gray-500 hover:text-indigo-600 disabled:opacity-40"><Play size={13} /></button>}
        </span>
      ) },
  ], [running]) // eslint-disable-line react-hooks/exhaustive-deps

  // ── Runs in history tab (filters cascade: each list counts the rows the other leaves) ──
  const sessRows = sessions || []
  const sessShown = sessRows.filter(r => (!fTable || r.TABLE_NAME === fTable) && (!fLoc || r.LOCATION === fLoc))
  const countBy = (rows, k) => rows.reduce((m, r) => { m[r[k]] = (m[r[k]] || 0) + 1; return m }, {})
  const tblCounts = countBy(sessRows.filter(r => !fLoc || r.LOCATION === fLoc), 'TABLE_NAME')
  const locCounts = countBy(sessRows.filter(r => !fTable || r.TABLE_NAME === fTable), 'LOCATION')
  const sessColumns = [
    { key: 'TABLE_NAME', label: 'Table' },
    { key: 'SESSION_KEY', label: 'Run (SESSION_ID)' },
    { key: 'APPROVED_AT', label: 'Approved', render: r => fmtDateTime(r.APPROVED_AT, { label: false }) },
    { key: 'APPROVED_BY', label: 'Approved by' },
    { key: 'ROW_COUNT', label: 'Rows', align: 'right' },
    { key: 'LOCATION', label: 'Where', value: r => LOC[r.LOCATION]?.label || r.LOCATION, render: r => <Pill loc={r.LOCATION} /> },
    { key: 'MOVED_AT', label: 'Moved', render: r => (r.MOVED_AT ? fmtDateTime(r.MOVED_AT, { label: false }) : '') },
    { key: 'PURGED_AT', label: 'Deleted', render: r => (r.PURGED_AT ? fmtDateTime(r.PURGED_AT, { label: false }) : '') },
  ]

  // ── Move log tab ──
  const runRows = runs || []
  const runShown = runRows.filter(r => (!fTable || r.TABLE_NAME === fTable) && (!fType || r.RUN_TYPE === fType))
  const runTblCounts = countBy(runRows.filter(r => !fType || r.RUN_TYPE === fType), 'TABLE_NAME')
  const runTypeCounts = countBy(runRows.filter(r => !fTable || r.TABLE_NAME === fTable), 'RUN_TYPE')
  const runColumns = [
    { key: 'STARTED_AT', label: 'Started', render: r => fmtDateTime(r.STARTED_AT, { label: false }) },
    { key: 'RUN_TYPE', label: 'Kind', value: r => ({ NIGHTLY: 'Nightly', RUN_NOW: 'Run now', PREVIEW: 'Preview' }[r.RUN_TYPE] || r.RUN_TYPE) },
    { key: 'TABLE_NAME', label: 'Table' },
    { key: 'STATUS', label: 'Result', render: r => <span className={STATUS_CLS[r.STATUS] || ''}>{r.STATUS}</span> },
    { key: 'SESSIONS_MOVED', label: 'Runs archived', align: 'right' },
    { key: 'ROWS_MOVED', label: 'Rows archived', align: 'right' },
    { key: 'SESSIONS_PURGED', label: 'Runs deleted', align: 'right' },
    { key: 'ROWS_PURGED', label: 'Rows deleted', align: 'right' },
    { key: 'HOT_GB_AFTER', label: 'History GB after', align: 'right', render: r => gb(r.HOT_GB_AFTER) },
    { key: 'ARCHIVE_GB_AFTER', label: 'Archive GB after', align: 'right', render: r => gb(r.ARCHIVE_GB_AFTER) },
    { key: 'ENDED_AT', label: 'Ended', render: r => (r.ENDED_AT ? fmtDateTime(r.ENDED_AT, { label: false }) : '') },
    { key: 'STARTED_BY', label: 'By' },
    { key: 'MESSAGE', label: 'Message', wrap: true },
  ]

  const chgColumns = [
    { key: 'CHANGED_AT', label: 'When', render: r => fmtDateTime(r.CHANGED_AT, { label: false }) },
    { key: 'TABLE_NAME', label: 'Table' },
    { key: 'FIELD_NAME', label: 'Setting', value: r => FIELD_LABEL[r.FIELD_NAME] || r.FIELD_NAME },
    { key: 'OLD_VALUE', label: 'Was', wrap: true },
    { key: 'NEW_VALUE', label: 'Now', wrap: true },
    { key: 'CHANGED_BY', label: 'By' },
  ]

  const rules = data?.rules || {}
  const on = pols.filter(p => p.IS_ON).length
  const sum = (k) => pols.reduce((a, p) => a + (Number(p.sizes?.[k]?.gb) || 0), 0)
  const rs = data?.run_state || {}

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h1 className="text-lg font-semibold text-gray-800 flex items-center gap-2"><Archive size={18} className="text-indigo-600" /> History &amp; Archive</h1>
          <p className="text-xs text-gray-500 max-w-3xl">
            Each history table keeps its newest <b>X</b> approved runs; older runs move to its archive, which keeps a run <b>Y</b> days.
            Date-keyed archives only lose rows older than Y days. A table moves only once it is switched and on, and the nightly move is on.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button onClick={refreshAll} className="flex items-center gap-1 px-2.5 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">
            <RefreshCw size={13} className={loading ? 'animate-spin' : ''} /> Refresh
          </button>
          <button onClick={() => doPreview(null)} disabled={busyBtn === 'preview'} className="flex items-center gap-1 px-2.5 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50 disabled:opacity-50">
            {busyBtn === 'preview' ? <Loader2 size={13} className="animate-spin" /> : <Eye size={13} />} Preview all
          </button>
          <button onClick={() => doRun(null)} disabled={running || !on || busyBtn === 'run'} title={on ? 'Move every table that is on, now' : 'No table is on'}
            className="flex items-center gap-1 px-2.5 py-1.5 text-xs bg-indigo-600 text-white rounded hover:bg-indigo-700 disabled:opacity-50">
            <Play size={13} /> Run now
          </button>
          <button onClick={() => setAdding(true)} className="flex items-center gap-1 px-2.5 py-1.5 text-xs border border-gray-300 rounded hover:bg-gray-50">
            <Plus size={13} /> Add table
          </button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        <Link to="/settings/business-rules">
          <Kpi label="Nightly move" value={rules.HIST_ARCHIVE_ON ? 'On' : 'Off'} tone={rules.HIST_ARCHIVE_ON ? 'text-emerald-700' : 'text-gray-500'}
            sub={`${String(rules.HIST_ARCHIVE_HOUR ?? 5).padStart(2, '0')}:00 IST · ${rules.HIST_ARCHIVE_BUDGET_MIN ?? 120} min limit`}
            tip="Business Rules › HIST_ARCHIVE_ON / HIST_ARCHIVE_HOUR / HIST_ARCHIVE_BUDGET_MIN (prod server only)" />
        </Link>
        <Kpi label="Tables on" value={`${on} of ${pols.length}`} />
        <Kpi label="Revert window" value={data?.revert_window ? `last ${data.revert_window} run(s)` : 'no limit'}
          sub={data?.revert_window ? 'smallest X among switched approve tables' : 'no approve table switched'}
          tip="An approve can be reverted only while its run is in every approve table's history" />
        <Kpi label="History GB" value={gb(sum('hot'))} />
        <Kpi label="Archive GB" value={gb(sum('archive'))} />
        <Kpi label="Old tables GB" value={gb(sum('old'))} sub="dropped by hand once past Y days" />
      </div>

      {running && (
        <div className="flex items-center gap-2 text-xs text-indigo-800 bg-indigo-50 border border-indigo-200 rounded px-3 py-2">
          <Loader2 size={14} className="animate-spin" /> Run now by {rs.started_by} since {fmtDateTime(rs.started_at, { label: false })}
          {rs.table ? <> — working on <b>{rs.table}</b></> : null}
        </div>
      )}
      {!running && rs.ended_at && (rs.error ? (
        <div className="flex items-center gap-2 text-xs text-red-700 bg-red-50 border border-red-200 rounded px-3 py-2">
          <AlertTriangle size={14} /> Last Run now ({fmtDateTime(rs.ended_at, { label: false })}): {rs.error}
        </div>
      ) : null)}
      {data?.busy && (
        <div className="flex items-center gap-2 text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded px-3 py-2">
          <Info size={14} /> The move waits: {data.busy}.
        </div>
      )}

      <div className="flex gap-1 border-b border-gray-200">
        {TABS.map(t => (
          <button key={t.k} onClick={() => setParam({ tab: t.k === 'tables' ? '' : t.k })}
            className={`px-3 py-1.5 text-xs -mb-px border-b-2 ${tab === t.k ? 'border-indigo-600 text-indigo-700 font-semibold' : 'border-transparent text-gray-500 hover:text-gray-700'}`}>
            {t.label}
          </button>
        ))}
      </div>

      {tab === 'tables' && (
        <GhTable id="tables" prefsPrefix={PREFS} exportPage={PAGE} rows={tableRows} columns={tableColumns} rowKey={r => r.TABLE_NAME}
          stickyFirst csvName="history_archive_tables" emptyText={data ? 'No managed table' : 'Loading…'}
          rowClass={r => (!r.exists ? 'bg-red-50/40' : '')} />
      )}

      {tab === 'sessions' && (
        <GhTable id="sessions" prefsPrefix={PREFS} exportPage={PAGE} rows={sessShown} columns={sessColumns}
          rowKey={r => `${r.TABLE_NAME}|${r.SESSION_KEY}`} csvName="history_archive_runs"
          emptyText={sessions ? 'No run in the register for this choice' : 'Loading…'}
          toolbar={
            <>
              <select value={fTable} onChange={e => setParam({ table: e.target.value })} className="text-xs border border-gray-300 rounded px-1 py-1">
                <option value="">All tables ({Object.values(tblCounts).reduce((a, b) => a + b, 0)})</option>
                {Object.entries(tblCounts).sort().map(([t, n]) => <option key={t} value={t}>{t} ({n})</option>)}
                {fTable && !tblCounts[fTable] && <option value={fTable}>{fTable} (0)</option>}
              </select>
              <select value={fLoc} onChange={e => setParam({ loc: e.target.value })} className="text-xs border border-gray-300 rounded px-1 py-1">
                <option value="">Anywhere ({Object.values(locCounts).reduce((a, b) => a + b, 0)})</option>
                {Object.keys(LOC).filter(l => locCounts[l] || l === fLoc).map(l => <option key={l} value={l}>{LOC[l].label} ({locCounts[l] || 0})</option>)}
              </select>
            </>
          } />
      )}

      {tab === 'runs' && (
        <GhTable id="runs" prefsPrefix={PREFS} exportPage={PAGE} rows={runShown} columns={runColumns} rowKey={r => r.LOG_ID}
          csvName="history_archive_move_log" emptyText={runs ? 'No move has run yet' : 'Loading…'}
          toolbar={
            <>
              <select value={fType} onChange={e => setParam({ type: e.target.value })} className="text-xs border border-gray-300 rounded px-1 py-1">
                <option value="">All kinds ({Object.values(runTypeCounts).reduce((a, b) => a + b, 0)})</option>
                {Object.entries(runTypeCounts).map(([t, n]) => <option key={t} value={t}>{({ NIGHTLY: 'Nightly', RUN_NOW: 'Run now', PREVIEW: 'Preview' }[t] || t)} ({n})</option>)}
              </select>
              <select value={fTable} onChange={e => setParam({ table: e.target.value })} className="text-xs border border-gray-300 rounded px-1 py-1">
                <option value="">All tables ({Object.values(runTblCounts).reduce((a, b) => a + b, 0)})</option>
                {Object.entries(runTblCounts).sort().map(([t, n]) => <option key={t} value={t}>{t} ({n})</option>)}
              </select>
            </>
          } />
      )}

      {tab === 'changes' && (
        <GhTable id="changes" prefsPrefix={PREFS} exportPage={PAGE} rows={changes || []} columns={chgColumns} rowKey={r => r.LOG_ID}
          csvName="history_archive_changes" emptyText={changes ? 'No setting changed yet' : 'Loading…'} />
      )}

      <p className="text-[11px] text-gray-400">
        Switching a table (one time, by hand, in a quiet window): <code>python scripts/042_history_archive.py prepare &lt;table&gt; --yes</code>, then{' '}
        <code>switch &lt;table&gt; --yes</code>; smallest first, one per night. <code>undo</code> puts it back; <code>drop-old</code> frees the old table once past its date.
      </p>

      {edit && <EditDialog p={edit} all={pols} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); if (tab === 'changes') loadTab('changes') }} />}
      {adding && <AddDialog onClose={() => setAdding(false)} onSaved={() => { setAdding(false); load() }} />}
      {preview && <PreviewDialog res={preview} onClose={() => setPreview(null)} />}
    </div>
  )
}
