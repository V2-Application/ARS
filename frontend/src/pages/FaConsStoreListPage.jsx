/**
 * FA & CONS › Store Master (was "UPC Store List") — user 2026-11-30: "I need a separate store master as like
 * BDC schedule and validate from master store as is. Add ACT/IN store for alloc FA and CONS. CONS only alloc if
 * X days balance from OP date. X days variable and configurable."
 *
 * Like the BDC Schedule: this page's own table keeps only what FA & CONS decides per store — ACTIVE 1 / 0 (one flag
 * for FA and CONS, user 2026-11-30) and the store's own CONS days; a store code is 4 characters; the store itself (name, RDC, HUB, status, LISTING, opening date)
 * is shown AS IS from the store master (Master_ALC_INPUT_ST_MASTER). CHECK: OK = in both · NOT ADDED = in the
 * store master, not here · NOT IN STORE MASTER = here only (gets nothing). FA NOW / CONS NOW = what Allocation
 * and the Gap Report do today, with why. Edits are kept on the page (yellow) until Save; every change is logged.
 * Every table is the shared GhTable (Table Standard); tiles count the rows the other filters leave (5.7).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Upload, Download, RefreshCw, Trash2, Plus, History, Save, Database, ChevronDown, ChevronRight, Undo2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { FcModal, FcHeader, LoadError, errText } from '@/components/facons/FcUi'
import useUnsavedGuard from '@/components/facons/useUnsavedGuard'
import { fmtDateTime, todayIst } from '@/utils/istTime'
import { GhTable, Kpi, saveBlob } from '@/components/reports/GhTable'
import { passColumn, matchGlobal } from '@/components/facons/ColumnFilter'
import { fmtDay } from '@/components/facons/stockAge'
import { confirmDialog } from '@/components/ui/ConfirmDialog'

const PAGE = 'PAGE_FA_STORE_LIST'
const PREFS = 'faConsStoreMaster.table.'
const T_OWN = 'ARS_FACONS_STORE_LIST'
const T_MASTER = 'Master_ALC_INPUT_ST_MASTER'
const fmtDT = iso => fmtDateTime(iso, { seconds: false, fallback: '' })
const CHECK = {
  OK: { label: 'OK', cls: 'bg-green-100 text-green-800' },
  MISSING: { label: 'NOT ADDED', cls: 'bg-red-100 text-red-700' },
  EXTRA: { label: 'NOT IN STORE MASTER', cls: 'bg-amber-100 text-amber-800' },
}
const ST = { OLD: 'bg-green-100 text-green-800', UPC: 'bg-blue-100 text-blue-800' }

// the same rule as the server (facons_store_list_service.store_ok), so an edit shows its effect before Save
const addDays = (iso, n) => { const d = new Date(`${iso}T00:00:00`); d.setDate(d.getDate() + n); const p = x => String(x).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` }
const daysBetween = (a, b) => Math.round((new Date(`${b}T00:00:00`) - new Date(`${a}T00:00:00`)) / 86400000)
function storeOk(r, stream, today, dflt) {
  if (!r.in_list) return [false, 'not added to the FA & CONS store master']
  if (!r.in_master) return [false, 'not in the store master']
  if (!r.is_active) return [false, 'store is set 0 (inactive)']
  if (!r.rdc) return [false, 'no RDC in the store master']
  if (stream === 'CONS' && r.status !== 'OLD') {
    if (!r.op_dt) return [false, 'no opening date in the store master']
    const x = r.cons_days ?? dflt
    const left = daysBetween(today, r.op_dt)
    if (left > x) return [false, `opens ${fmtDay(r.op_dt)} (${left} days away) — CONS from ${fmtDay(addDays(r.op_dt, -x))} (${x} days before opening)`]
  }
  return [true, null]
}
function derive(r, today, dflt) {
  const x = { ...r }
  const days = x.cons_days ?? dflt
  x.cons_days_used = days
  x.cons_from = x.op_dt && x.status === 'UPC' ? addDays(x.op_dt, -days) : null
  ;[x.fa_ok, x.fa_why] = storeOk(x, 'FA', today, dflt)
  ;[x.cons_ok, x.cons_why] = storeOk(x, 'CONS', today, dflt)
  return x
}

function HistoryModal({ st_cd, onClose }) {
  const [events, setEvents] = useState(null)
  const [err, setErr] = useState(null)
  const load = () => {
    setErr(null); setEvents(null)
    faConsAPI.storeHistory(st_cd).then(({ data }) => setEvents(data.data?.items || [])).catch(e => { setErr(errText(e)); setEvents([]) })
  }
  useEffect(load, [st_cd])   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <FcModal width={860} onClose={onClose} bodyClass="p-4 space-y-2" title={<>History · <span className="font-mono">{st_cd}</span></>}>
        {err !== null && <LoadError what="The store's history" why={err} onRetry={load} />}
        <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="stores" slim rows={events || []} rowKey={r => r.id} maxHeight="55vh"
          csvName={`facons_store_${st_cd}_history`} emptyText={events === null ? 'Loading…' : err !== null ? 'Not loaded' : 'No events'}
          columns={[
            { key: 'changed_at', label: 'WHEN (IST)', value: r => fmtDT(r.changed_at) },
            { key: 'action', label: 'ACTION' },
            { key: 'field', label: 'FIELD' },
            { key: 'old_value', label: 'BEFORE' },
            { key: 'new_value', label: 'AFTER' },
            { key: 'status_at', label: 'MASTER STATUS', value: r => `${r.status_at || ''}${r.in_master === false ? ' (not in store master)' : ''}` },
            { key: 'source', label: 'FROM' },
            { key: 'remarks', label: 'REMARKS', wrap: true },
            { key: 'changed_by', label: 'BY' },
          ]} />
    </FcModal>
  )
}

function SourcesPanel({ src, days, err, onRetry }) {
  if (err != null) return <LoadError what="Where this data comes from" why={err} onRetry={onRetry} />
  if (!src) return <div className="card p-3 text-[11px] text-gray-400">Loading…</div>
  const o = src.own || {}, m = src.store_master || {}
  const rows = [
    { k: 'own', what: 'This page (FA & CONS Store Master)', table: T_OWN, cols: 'ACTIVE (1 / 0), CONS DAYS',
      rows: `${o.rows ?? 0} stores · active ${o.active ?? 0}`,
      last: o.last_change_at ? `${fmtDT(o.last_change_at)} · ${o.last_change_by || ''}` : '—', how: 'Edit here and Save, Upload list, Add store' },
    { k: 'master', what: 'Store master (as it is)', table: T_MASTER, cols: 'STORE NAME, RDC, HUB, ST STATUS, LISTING, OP DATE',
      rows: `${m.rows ?? 0} stores · UPC ${m.upc ?? 0} · Old ${m.old ?? 0}`,
      last: m.last_upload ? `upload ${fmtDT(m.last_upload.at)} · ${m.last_upload.by || ''}` : (m.last_edit ? `edit ${fmtDT(m.last_edit.at)} · ${m.last_edit.by || ''}` : '—'),
      how: 'Data Management › Upload Data / Data Editor — never changed here' },
    { k: 'check', what: 'CHECK', table: `${T_OWN} joined with ${T_MASTER} on ST_CD`, cols: 'OK / NOT ADDED / NOT IN STORE MASTER',
      rows: `not added ${m.missing ?? 0} · not in store master ${m.extra ?? 0}`, last: '—', how: 'Worked out on every load' },
    { k: 'setting', what: 'CONS days (X)', table: 'ARS_FACONS_SETTING · cons_days_before_open', cols: 'CONS FROM, CONS NOW',
      rows: `${days} days before opening (a store's own CONS DAYS wins)`, last: '—', how: 'Allocation › Rules (Change rules right)' },
    { k: 'hist', what: 'History', table: o.history_table || 'ARS_FACONS_STORE_LIST_HIST', cols: 'every add / remove / change, field by field',
      rows: `${o.history_rows ?? 0} events`, last: '—', how: 'History on a row' },
  ]
  return (
    <GhTable id="sources" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="stores" slim rows={rows} rowKey={r => r.k} csvName="facons_store_master_sources"
      columns={[{ key: 'what', label: 'SOURCE' }, { key: 'table', label: 'TABLE', cls: 'font-mono' }, { key: 'cols', label: 'COLUMNS', wrap: true },
        { key: 'rows', label: 'NOW' }, { key: 'last', label: 'LAST CHANGE (IST)' }, { key: 'how', label: 'CHANGED BY', wrap: true }]} />
  )
}

export default function FaConsStoreListPage() {
  const can = useAuthStore(s => s.can)
  const canCreate = can(PAGE, 'CREATE')
  const canEdit = can(PAGE, 'EDIT')
  const canDelete = can(PAGE, 'DELETE')
  const canUpload = can(PAGE, 'UPLOAD')
  const canExport = can(PAGE, 'EXPORT')
  const [rows, setRows] = useState([])
  const [days, setDays] = useState(10)
  const [today, setToday] = useState(todayIst())
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [tile, setTile] = useState('')
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  const [histStore, setHistStore] = useState(null)
  const [addOpen, setAddOpen] = useState(false)
  const [addSt, setAddSt] = useState('')
  const [showSrc, setShowSrc] = useState(false)
  const [src, setSrc] = useState(null)
  const fileRef = useRef()

  const load = async () => {
    setLoading(true)
    try {
      const { data } = await faConsAPI.storeList()
      const d = data.data || {}
      setDays(d.cons_days_before_open ?? 10); if (d.today) setToday(d.today)
      setRows((d.items || []).map(r => ({ ...r, _dirty: false, _orig: r })))
    } catch (e) { toast.error(e.response?.data?.detail || 'Failed to load stores') } finally { setLoading(false) }
  }
  const [srcErr, setSrcErr] = useState(null)       // the sources panel failed: said, it no longer sits on "Loading…"
  const loadSrc = () => faConsAPI.storeSources().then(({ data }) => { setSrc(data.data); setSrcErr(null) })
    .catch(e => { setSrc(null); setSrcErr(errText(e)) })
  useEffect(() => { load() }, [])
  useEffect(() => { if (showSrc) loadSrc() }, [showSrc])

  const mayEdit = r => (r.in_list ? canEdit : canCreate)
  // an edit: a store not added yet becomes "to add" (FA / CONS ACT unless set); the row turns yellow until Save
  const setField = (st, field, val) => setRows(rs => rs.map(r => {
    if (r.st_cd !== st) return r
    const n = { ...r, [field]: val, _dirty: true }
    if (!r.in_list) { n._add = true; n.is_active = n.is_active ?? 1 }
    return n
  }))
  const addRow = st => setRows(rs => rs.map(r => (r.st_cd === st ? { ...r, _add: true, _dirty: true, is_active: r.is_active ?? 1 } : r)))
  const undo = () => setRows(rs => rs.map(r => (r._dirty ? { ...r._orig, _dirty: false, _orig: r._orig } : r)))

  // what the page shows: the saved row with the page's edits, its CHECK and FA / CONS NOW worked out again
  const view = useMemo(() => rows.map(r => {
    const x = { ...r, in_list: r.in_list || !!r._add }
    if (r._add && !r.in_list) x.check = r.in_master ? 'OK' : 'EXTRA'
    return derive(x, today, days)
  }), [rows, today, days])
  const dirty = view.filter(r => r._dirty)
  // edits stay on the page (yellow) until Save: Refresh, an upload, Add store, Remove or leaving the page asks first —
  // each of them reloads the rows (2026-12-01 review follow-up: the edits were dropped without a word)
  const askDiscard = useUnsavedGuard(dirty.length, 'store change')
  const refresh = async () => { if (await askDiscard()) load() }

  const save = async () => {
    if (!dirty.length) { toast('Nothing to save', { icon: 'ℹ️' }); return }
    setSaving(true)
    try {
      const payload = dirty.map(r => ({ st_cd: r.st_cd, is_active: r.is_active ? 1 : 0,
        cons_days: r.cons_days === '' || r.cons_days == null ? null : Number(r.cons_days) }))
      const { data } = await faConsAPI.storeSave(payload)
      toast.success(data.message || 'Saved'); load(); if (showSrc) loadSrc()
    } catch (e) { toast.error(e.response?.data?.detail || 'Save failed') } finally { setSaving(false) }
  }
  const pickFile = async () => { if (await askDiscard()) fileRef.current?.click() }
  const onUpload = async (e) => {
    const file = e.target.files?.[0]; if (!file) return
    const fd = new FormData(); fd.append('file', file)
    try { const { data } = await faConsAPI.storeUpload(fd); toast.success(data.message || 'Uploaded'); load() }
    catch (err) { toast.error(err.response?.data?.detail || 'Upload failed', { duration: 9000 }) } finally { if (fileRef.current) fileRef.current.value = '' }
  }
  const onAdd = async () => {
    if (!addSt.trim()) { toast.error('Store code required'); return }
    if (addSt.trim().length !== 4) { toast.error('A store code is exactly 4 characters'); return }
    if (!await askDiscard()) return
    try {
      const { data } = await faConsAPI.storeAdd({ st_cd: addSt.trim() })
      toast.success(data.message); if (data.data && data.data.in_master === false) toast(`${data.data.st_cd} is not in the store master — it gets nothing until it is`, { icon: '⚠️' })
      setAddOpen(false); setAddSt(''); load()
    } catch (e) { toast.error(e.response?.data?.detail || 'Add failed') }
  }
  const onDelete = async (r) => {
    if (!await confirmDialog({ tone: 'danger', title: `Remove ${r.st_cd} from the FA & CONS Store Master?`,
      body: `The store gets no FA and no CONS until it is added again. Its history is kept.${dirty.length ? ` Your ${dirty.length} unsaved change(s) on this page are dropped.` : ''}`,
      confirmLabel: 'Remove' })) return
    try { await faConsAPI.storeRemove(r.id); toast.success(`${r.st_cd} removed`); load() }
    catch (e) { toast.error(e.response?.data?.detail || 'Remove failed') }
  }

  // ACTIVE and CONS DAYS fit the normal row height (user 30-Nov: "table cell height high due to active and cons days"):
  // ACTIVE is a small 1 / 0 pill — a click flips it (yellow until Save); CONS DAYS a 16 px box with no spinner
  const sel = (r) => {
    if (!r.in_list && !r._add) return <span className="text-gray-300">—</span>
    const v = r.is_active ? 1 : 0
    const can = mayEdit(r)
    return (
      <button type="button" disabled={!can} onClick={() => setField(r.st_cd, 'is_active', v ? 0 : 1)}
        title={can ? `Click to set ${v ? 0 : 1}` : undefined} aria-label={`Active of ${r.st_cd}: ${v}`}
        className={`inline-flex items-center justify-center rounded border font-semibold ${v ? 'bg-green-50 text-green-800 border-green-300' : 'bg-gray-100 text-gray-500 border-gray-300'} ${can ? 'cursor-pointer hover:brightness-95' : 'cursor-default'}`}
        style={{ minWidth: 22, height: 16, padding: '0 6px', fontSize: 11, lineHeight: '14px' }}>{v}</button>)
  }
  const now = (ok, why) => (ok ? <span className="text-green-700 font-semibold">Yes</span>
    : <span className="text-red-700" title={why || undefined}><b>No</b>{why ? <span className="text-gray-500"> · {why}</span> : null}</span>)

  const columns = useMemo(() => [
    { key: 'st_cd', label: 'STORE', cls: 'font-mono' },
    { key: 'check', label: 'CHECK', value: r => CHECK[r.check]?.label || r.check,
      tip: `OK = in both · NOT ADDED = in the store master, not here (gets nothing) · NOT IN STORE MASTER = here only (gets nothing)\n= ${T_OWN} joined with ${T_MASTER} on ST_CD`,
      render: r => <span className={`text-[10px] font-semibold px-1.5 py-0.5 rounded ${CHECK[r.check]?.cls || ''}`}>{CHECK[r.check]?.label || r.check}</span> },
    { key: 'priority', label: '#', align: 'right', tip: 'Allocation order — opening date, older store first' },
    { key: 'st_nm', label: 'STORE NAME', band: 'master' },
    { key: 'rdc', label: 'RDC', band: 'master' },
    { key: 'hub', label: 'HUB', band: 'master' },
    { key: 'st_status', label: 'ST STATUS', band: 'master', tip: 'ST_STATUS in the store master as it is (OLD = opened; anything else = UPC here)',
      render: r => (r.st_status ? <span className={`text-[10px] px-1.5 py-0.5 rounded ${ST[r.status] || 'bg-gray-100'}`}>{r.st_status}</span> : '') },
    { key: 'listing', label: 'LISTING', band: 'master', align: 'right', tip: 'LISTING in the store master (1 = in apparel listing) — shown, not used here' },
    { key: 'op_dt', label: 'OP DATE', band: 'master', value: r => r.op_dt, render: r => fmtDay(r.op_dt) },
    // UPC stores only (user 30-Nov): an opened store's days since opening say nothing here
    { key: 'days_to_open', label: 'DAYS TO OPEN', band: 'master', align: 'right',
      value: r => (r.status === 'UPC' && r.op_dt ? daysBetween(today, r.op_dt) : null),
      tip: 'UPC stores only: opening date − today (IST); below 0 = the date has passed. Blank for opened (OLD) stores' },
    { key: 'is_active', label: 'ACTIVE', band: 'facons', value: r => (r.in_list || r._add ? (r.is_active ? '1' : '0') : 'not added'),
      render: r => sel(r), tip: '1 = FA and CONS may go to this store (CONS for a UPC store only from CONS FROM) · 0 = nothing goes' },
    { key: 'cons_days', label: 'CONS DAYS', band: 'facons', align: 'right', nofilter: false, value: r => r.cons_days ?? null,
      tip: `This store's own X: CONS goes to it only from X days before its opening date. Blank = the setting (${days} days, Allocation › Rules)`,
      render: r => ((r.in_list || r._add)
        ? <input type="number" min={0} max={365} value={r.cons_days ?? ''} placeholder={String(days)} disabled={!mayEdit(r)}
            onChange={e => setField(r.st_cd, 'cons_days', e.target.value === '' ? null : e.target.value)}
            className="text-right rounded border border-gray-300 bg-white placeholder-gray-400 focus:outline-none focus:border-primary-500 [appearance:textfield] [&::-webkit-inner-spin-button]:appearance-none [&::-webkit-outer-spin-button]:appearance-none"
            style={{ width: 40, height: 16, padding: '0 3px', fontSize: 11, lineHeight: '14px', boxShadow: 'none' }} aria-label={`CONS days of ${r.st_cd}`} />
        : <span className="text-gray-300">—</span>) },
    { key: 'cons_from', label: 'CONS FROM', band: 'facons', value: r => r.cons_from, render: r => (r.cons_from ? fmtDay(r.cons_from) : ''),
      tip: 'Opening date − CONS days (UPC stores). Opened stores: no wait' },
    { key: 'fa_ok', label: 'FA NOW', band: 'facons', value: r => (r.fa_ok ? 'Yes' : 'No'), render: r => now(r.fa_ok, r.fa_why),
      tip: 'Would an Allocation run today send FA here — and if not, why (hover a No for the whole reason)' },
    { key: 'cons_ok', label: 'CONS NOW', band: 'facons', value: r => (r.cons_ok ? 'Yes' : 'No'), render: r => now(r.cons_ok, r.cons_why),
      tip: 'Would an Allocation run today send CONS here — and if not, why (hover a No for the whole reason)' },
    { key: 'mbq_fa', label: 'MBQ FA', align: 'right', tip: 'FA MBQ rows planned for the store' },
    { key: 'mbq_cons', label: 'MBQ CONS', align: 'right', tip: 'CONS MBQ rows planned for the store' },
    { key: 'updated_by', label: 'CHANGED BY' },
    { key: 'updated_at', label: 'CHANGED (IST)', value: r => fmtDT(r.updated_at) },
    { key: 'act', label: '', nofilter: true, noexport: true, render: r => (
      <span className="flex gap-2 text-xs whitespace-nowrap">
        {!r.in_list && !r._add && canCreate && <button onClick={() => addRow(r.st_cd)} className="text-primary-700 hover:underline inline-flex items-center gap-0.5"><Plus size={11} /> Add</button>}
        {(r.in_list || r.id) && <button onClick={() => setHistStore(r.st_cd)} className="text-gray-600 hover:underline inline-flex items-center gap-0.5"><History size={11} /> History</button>}
        {r.id && canDelete && <button onClick={() => onDelete(r)} className="text-red-600 hover:underline inline-flex items-center gap-0.5"><Trash2 size={11} /> Remove</button>}
      </span>) },
  ], [days, today, canCreate, canEdit, canDelete])   // eslint-disable-line react-hooks/exhaustive-deps
  const bands = [
    { key: 'master', label: 'FROM STORE MASTER (AS IS)', tip: `${T_MASTER} — read every time, never changed here` },
    { key: 'facons', label: 'FA & CONS (THIS PAGE)', tip: `${T_OWN} — set here; FA / CONS NOW = what Allocation does today` },
  ]

  // tiles: the rows the column filters + search leave (5.7); a tile filters the table, 0 is not clickable
  const others = useMemo(() => view.filter(r => columns.every(c => c.nofilter || passColumn(filters[c.key], c.value ? c.value(r) : r[c.key]))
    && (!search.trim() || matchGlobal(search, columns.map(c => String((c.value ? c.value(r) : r[c.key]) ?? ''))))), [view, filters, search, columns])
  const TILES = [
    ['added', 'Stores', 'added here', r => r.in_list, 'text-gray-900'],
    ['missing', 'Not added', 'in store master only', r => r.check === 'MISSING', 'text-red-700'],
    ['extra', 'Not in store master', 'get nothing', r => r.check === 'EXTRA', 'text-amber-700'],
    ['upc', 'UPC', 'added, not opened', r => r.in_list && r.status === 'UPC', 'text-blue-700'],
    ['old', 'Old', 'added, opened', r => r.in_list && r.status === 'OLD', 'text-green-700'],
    ['fa', 'FA now', 'FA goes today', r => r.fa_ok, 'text-green-700'],
    ['cons', 'CONS now', 'CONS goes today', r => r.cons_ok, 'text-green-700'],
    ['wait', 'CONS waiting', `UPC, more than its CONS days away`, r => r.in_list && r.is_active && r.status === 'UPC' && !r.cons_ok && r.op_dt, 'text-amber-700'],
    ['in', 'Inactive', 'set 0, nothing goes', r => r.in_list && !r.is_active, 'text-gray-600'],
  ]
  const tileFn = Object.fromEntries(TILES.map(t => [t[0], t[3]]))
  const shown = tile ? view.filter(tileFn[tile]) : view
  const missingShown = shown.filter(r => !r.in_list)

  return (
    <div className="p-4 space-y-3">
      <FcHeader title="Store Master" right={
        <button onClick={() => setShowSrc(v => !v)} className="btn-secondary btn-sm flex items-center gap-1">
          <Database size={12} /> Where this data comes from {showSrc ? <ChevronDown size={12} /> : <ChevronRight size={12} />}</button>}>
        The stores FA &amp; CONS allocate to, like the BDC Schedule: <b>ACTIVE 1 / 0</b> (FA and CONS) and the store’s own CONS days are set here
        (store code = 4 characters);
        name, RDC, HUB, status and opening date come <b>as they are</b> from the store master. <b>CONS goes to a UPC store only from {days} days
        before its opening date</b> (Allocation › Rules; a store’s own CONS DAYS wins); opened stores and FA are not held back. A store not added,
        set 0 or not in the store master gets nothing. Priority = opening date, older first.
      </FcHeader>
      {showSrc && <SourcesPanel src={src} days={days} err={srcErr} onRetry={loadSrc} />}

      <div className="flex flex-wrap items-center gap-1.5">
        <button onClick={save} disabled={saving || !dirty.length || !(canCreate || canEdit)} className="btn-primary btn-sm flex items-center gap-1.5"
          title={canCreate || canEdit ? undefined : "Needs 'Add store' or 'Edit active' on Store Master (Settings › Roles)"}>
          <Save size={13} /> Save{dirty.length ? ` (${dirty.length})` : ''}</button>
        {dirty.length > 0 && <button onClick={undo} className="btn-secondary btn-sm flex items-center gap-1"><Undo2 size={13} /> Undo changes</button>}
        {canCreate && missingShown.length > 0 && (
          <button onClick={() => missingShown.forEach(r => addRow(r.st_cd))} className="btn-secondary btn-sm flex items-center gap-1"
            title="Marks every NOT ADDED store the table shows now (filters, search and tile) to be added as ACTIVE 1 — then Save">
            <Plus size={13} /> Add {missingShown.length} not added</button>)}
        <button onClick={() => setAddOpen(true)} disabled={!canCreate} title={canCreate ? undefined : "Needs 'Add store' on Store Master (Settings › Roles)"} className="btn-secondary btn-sm flex items-center gap-1"><Plus size={13} /> Add store</button>
        <button onClick={pickFile} disabled={!canUpload} title={canUpload ? undefined : "Needs 'Upload list' on Store Master (Settings › Roles)"} className="btn-secondary btn-sm flex items-center gap-1.5"><Upload size={13} /> Upload list</button>
        <input ref={fileRef} type="file" accept=".xlsx,.xls" onChange={onUpload} className="hidden" />
        <button onClick={async () => { try { saveBlob(await faConsAPI.storeTemplate(), 'facons_store_master_template.xlsx') } catch { toast.error('Template failed') } }} className="btn-secondary btn-sm flex items-center gap-1"><Download size={13} /> Template</button>
        <button onClick={refresh} className="btn-secondary btn-sm flex items-center gap-1"><RefreshCw size={13} className={loading ? 'animate-spin' : ''} /> Refresh</button>
        {dirty.length > 0 && <span className="text-[11px] text-amber-700 font-semibold">{dirty.length} unsaved — Save before you leave</span>}
        {!canExport && <span className="text-[10px] text-gray-400">CSV download needs “Export CSV” on Store Master.</span>}
      </div>

      <div className="flex flex-wrap gap-2">
        {TILES.map(([k, label, sub, fn, tone]) => {
          const n = others.filter(fn).length
          return <Kpi key={k} label={label} value={n.toLocaleString('en-IN')} sub={sub} tone={tone} active={tile === k}
            onClick={n || tile === k ? () => setTile(t => (t === k ? '' : k)) : undefined} />
        })}
      </div>

      <GhTable id="stores" prefsPrefix={PREFS} exportPage={PAGE} rows={shown} columns={columns} bands={bands} rowKey={r => r.st_cd} csvName="facons_store_master"
        filters={filters} onFilters={setFilters} search={search} onSearch={setSearch} stickyFirst compact defaultSort={{ key: 'priority', dir: 'asc' }}
        defaultHidden={['listing', 'updated_by', 'updated_at']}
        rowClass={r => (r._dirty ? 'bg-amber-50' : r.check === 'MISSING' ? 'bg-red-50/50' : r.check === 'EXTRA' ? 'bg-amber-50/40' : '')}
        totals={rs => ({ st_cd: 'TOTAL', mbq_fa: rs.reduce((n, r) => n + (+r.mbq_fa || 0), 0), mbq_cons: rs.reduce((n, r) => n + (+r.mbq_cons || 0), 0) })}
        emptyText={loading ? 'Loading…' : 'No stores'} />

      {histStore && <HistoryModal st_cd={histStore} onClose={() => setHistStore(null)} />}

      {addOpen && (
        <FcModal width={380} title="Add a store" onClose={() => setAddOpen(false)}>
          <div className="text-gray-500">A store code is exactly 4 characters. It starts ACTIVE 1; a code not in the store master is added but gets nothing until it is there.</div>
          <label className="block" htmlFor="store-add-code"><span className="font-semibold">Store code</span>
            <input id="store-add-code" autoFocus value={addSt} onChange={e => setAddSt(e.target.value)} className="input !text-xs mt-1" /></label>
          <div className="flex justify-end gap-2 pt-1">
            <button onClick={() => setAddOpen(false)} className="btn-secondary btn-sm">Cancel</button>
            <button onClick={onAdd} disabled={!addSt.trim()} className="btn-primary btn-sm">Add</button>
          </div>
        </FcModal>
      )}
    </div>
  )
}
