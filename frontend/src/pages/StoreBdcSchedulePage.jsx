/**
 * StoreBdcSchedulePage — manage the Mon–Sat BDC schedule per store, on the shared table
 * (GhTable, docs/obsidian/Table Standard.md): search, column filters that cascade with row
 * counts, sort, show / hide / move columns, Display, Autofit, frozen ST_CD, TOTAL row,
 * full screen and CSV (with the page's Export right).
 *
 * Where each column comes from (user, 2026-11-19: "source of hub, rdc details or other
 * information"): every header tip names its table, the columns are grouped
 *   · BDC SCHEDULE — ARS_STORE_BDC_SCHEDULE, set on this page (Save / Import / Delete)
 *   · STORE MASTER — Master_ALC_INPUT_ST_MASTER, filled by Data Management › Upload Data
 *                    or Data Editor, never on this page (HUB, RDC, ST STATUS, LISTING, OP DT)
 * and "Where this data comes from" lists both with live counts and their last change (IST).
 * STORE NAME is the master's ST_NM (user, 2026-11-19: "show store name from master"); the
 * schedule's own ST_NAME is not shown and is sent back unchanged on Save (Import ignores it).
 *
 * STATUS: OK = in both · EXTRA = in the schedule, not in the master · MISSING = in the master,
 * no schedule yet (a stub to fill). CHECK flags rows to look at (no day ticked, RDC that is a
 * store code, …). Tiles count the rows the table's filters and search leave (5.7) and filter
 * the table; a 0 tile does nothing (7.7). Generate BDC uses only the day ticks + Active.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { pendAlcAPI } from '@/services/api'
import ScopeNote from '@/components/rls/ScopeNote'
import useAuthStore from '@/store/authStore'
import { fmtDateTime } from '@/utils/istTime'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { passColumn, matchGlobal } from '@/components/facons/ColumnFilter'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import {
  CalendarDays, Plus, Save, Trash2, RefreshCw, X, Upload, Download,
  AlertTriangle, AlertCircle, CheckCircle2, History, Database, ChevronDown, ChevronRight,
} from 'lucide-react'

const PAGE = 'PAGE_PEND_BDC_SCHEDULE'
const PREFS = 'bdcSchedule.table.'
const T_SCHED = 'ARS_STORE_BDC_SCHEDULE'
const T_MASTER = 'Master_ALC_INPUT_ST_MASTER'

const DAYS = [
  { key: 'mon', label: 'MON', name: 'Monday' },
  { key: 'tue', label: 'TUE', name: 'Tuesday' },
  { key: 'wed', label: 'WED', name: 'Wednesday' },
  { key: 'thu', label: 'THU', name: 'Thursday' },
  { key: 'fri', label: 'FRI', name: 'Friday' },
  { key: 'sat', label: 'SAT', name: 'Saturday' },
]

let newSeq = 0
const NEW_ROW = () => ({
  _id: `new-${++newSeq}`,
  st_cd: '', st_name: '',
  mon: false, tue: false, wed: false, thu: false, fri: false, sat: false,
  is_active: true,
  rdc: null, hub: null, st_status: null, master_status: 'EXTRA',
  _new: true, _dirty: true,
})

const dayCount = (r) => DAYS.filter(d => r[d.key]).length

// A human-readable pattern label from the 6 day flags.
function patternOf(r) {
  if (r.master_status === 'MISSING') return 'NOT SET'
  if (r.is_active === false) return 'Inactive'
  const days = DAYS.filter(d => r[d.key]).map(d => d.label)
  if (days.length === 6) return 'Daily'
  if (days.length === 0) return 'No day'
  if (days.length === 3 && r.mon && r.wed && r.fri) return 'M/W/F'
  if (days.length === 2 && r.tue && r.thu) return 'T/Th'
  return days.join('/')
}
const PATTERN_TONE = {
  Daily: 'bg-green-50 text-green-700', 'M/W/F': 'bg-cyan-50 text-cyan-700', 'T/Th': 'bg-indigo-50 text-indigo-700',
  Inactive: 'bg-gray-100 text-gray-500', 'No day': 'bg-amber-50 text-amber-700', 'NOT SET': 'bg-amber-50 text-amber-700',
}
const STATUS_BADGE = {
  OK:      { cls: 'bg-green-50 text-green-700',  label: 'OK',      icon: CheckCircle2 },
  EXTRA:   { cls: 'bg-amber-50 text-amber-700',  label: 'EXTRA',   icon: AlertTriangle },
  MISSING: { cls: 'bg-red-50 text-red-700',      label: 'MISSING', icon: AlertCircle },
}

// the column groups name where the columns come from
const BANDS = [
  { key: 'SCHED', label: `BDC SCHEDULE · ${T_SCHED} · set on this page`, head: 'bg-indigo-100 text-indigo-800', th: 'bg-indigo-50', line: 'border-l-indigo-300',
    tip: `Saved in ${T_SCHED} by this page (Save, Import CSV, Delete). Every change is logged in ARS_STORE_BDC_SCHEDULE_AUDIT — the clock icon shows a store's history.` },
  { key: 'MASTER', label: `STORE MASTER · ${T_MASTER} · read only here`, head: 'bg-emerald-100 text-emerald-800', th: 'bg-emerald-50', line: 'border-l-emerald-300',
    tip: `Read from ${T_MASTER}. It is filled by Data Management › Upload Data (whole file) or Data Editor (one cell) — not on this page.` },
]

const yesNo = (b) => (b ? 'Yes' : 'No')

export default function StoreBdcSchedulePage() {
  // Add = a store with no schedule yet (new / MISSING row, CSV import); Edit = days / name;
  // Active / Inactive = the Active tick. The server checks the same per row on Save.
  const can = useAuthStore(s => s.can)
  const acc = {
    create: can(PAGE, 'CREATE'), edit: can(PAGE, 'EDIT'),
    del: can(PAGE, 'DELETE'), status: can(PAGE, 'STATUS'),
  }
  const isNewRow = (r) => !r.updated_at          // not saved yet: new / MISSING / CSV-only store
  const canDays = (r) => (isNewRow(r) ? acc.create : acc.edit)
  const [rows, setRows]       = useState([])
  const [loading, setLoading] = useState(false)
  const [saving, setSaving]   = useState(false)
  const [sources, setSources] = useState(null)
  const [showSources, setShowSources] = useState(false)

  // the table's column filters and search, held here so the tiles follow them (5.7)
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  // tile filter: '' | daily | threex | twox | onex | otherx | noday | inactive | extra | missing
  const [cardFilter, setCardFilter] = useState('')

  // After a CSV import, the next Save tags the audit rows with source='CSV_IMPORT'.
  const [pendingSource, setPendingSource] = useState({ source: 'UI', note: null })

  // Per-row history drawer
  const [historyFor,    setHistoryFor]    = useState(null)
  const [historyData,   setHistoryData]   = useState([])
  const [historyLoading,setHistoryLoading]= useState(false)

  const fileRef = useRef()

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await pendAlcAPI.scheduleList()
      setRows((data?.data || []).map(r => ({ ...r, _id: r.st_cd, _dirty: false, _new: false })))
    } catch {
      toast.error('Failed to load schedule')
    } finally { setLoading(false) }
    try {
      const { data } = await pendAlcAPI.scheduleSources()
      setSources(data?.data || null)
    } catch { setSources(null) }
  }, [])
  useEffect(() => { load() }, [load])

  // master facts every row needs: which codes are stores (+ their master name), how many stores each HUB serves
  const { storeSet, hubCount, masterNames } = useMemo(() => {
    const st = new Set(), hc = {}, nm = {}
    rows.forEach(r => {
      if (r.master_status !== 'EXTRA' && r.st_cd) { st.add(r.st_cd); if (r.master_name) nm[r.st_cd] = r.master_name }
      if (r.hub) hc[r.hub] = (hc[r.hub] || 0) + 1
    })
    return { storeSet: st, hubCount: hc, masterNames: nm }
  }, [rows])
  // the store name is the master's ST_NM; a store typed on a new row shows its master name straight away
  const storeName = useCallback((r) => r.master_name || (r._new ? masterNames[r.st_cd] || '' : ''), [masterNames])
  const checksOf = useCallback((r) => {
    const out = []
    if (r.master_status === 'EXTRA' && !r._new) out.push('Not in store master')
    if (r.master_status === 'MISSING') out.push('No schedule yet')
    if (r.master_status !== 'MISSING' && r.is_active !== false && dayCount(r) === 0) out.push('Active, no day ticked')
    if (r.rdc && storeSet.has(r.rdc)) out.push('RDC is a store code')
    if (r.master_status !== 'EXTRA' && !r.hub) out.push('No HUB in master')
    if (r.master_status !== 'EXTRA' && !r.rdc) out.push('No RDC in master')
    return out
  }, [storeSet])

  // ----- mutations ---------------------------------------------------------
  const setField = useCallback((id, field, val) => {
    setRows(prev => prev.map(r => {
      if (r._id !== id) return r
      const updated = { ...r, [field]: val, _dirty: true }
      // a MISSING row that gets a day becomes a real schedule
      if (r.master_status === 'MISSING' && DAYS.some(d => updated[d.key])) updated.master_status = 'OK'
      return updated
    }))
  }, [])

  const addRow = () => {
    setRows(prev => [NEW_ROW(), ...prev])
    setCardFilter(''); setFilters({}); setSearch('')        // so the new row is in view
  }

  const removeRow = async (r) => {
    if (r._new || r.master_status === 'MISSING') {
      setRows(prev => prev.filter(x => x._id !== r._id))     // never saved / only a placeholder
      return
    }
    if (!await confirmDialog({ tone: 'danger', title: `Delete the schedule of ${r.st_cd}?`, confirmLabel: 'Delete schedule' })) return
    try {
      await pendAlcAPI.scheduleDelete(r.st_cd, { source: 'UI' })
      setRows(prev => prev.filter(x => x._id !== r._id))
      toast.success(`Deleted ${r.st_cd}`)
    } catch { toast.error('Delete failed') }
  }

  const dirtyRows = useMemo(() => rows.filter(r => r._dirty), [rows])

  const saveDirty = async () => {
    if (dirtyRows.length === 0) { toast('Nothing to save', { icon: 'ℹ️' }); return }
    if (dirtyRows.find(r => !r.st_cd?.trim())) { toast.error('All rows need a Store Code'); return }
    setSaving(true)
    try {
      const payload = dirtyRows.map(r => ({
        st_cd: r.st_cd.trim(),
        st_name: r.st_name?.trim() || null,
        mon: !!r.mon, tue: !!r.tue, wed: !!r.wed, thu: !!r.thu, fri: !!r.fri, sat: !!r.sat,
        is_active: r.is_active !== false,
      }))
      const { data } = await pendAlcAPI.scheduleUpsert(payload, { source: pendingSource.source, note: pendingSource.note })
      const audited = data?.audit_rows_written || 0
      toast.success(`Saved ${payload.length} schedule${payload.length > 1 ? 's' : ''}` + (audited > 0 ? ` · ${audited} audit entries` : ''))
      setPendingSource({ source: 'UI', note: null })
      load()
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Save failed')
    } finally { setSaving(false) }
  }

  const handleCsvUpload = (e) => {
    const file = e.target.files?.[0]
    if (!file) return
    const reader = new FileReader()
    reader.onload = ev => {
      try {
        const lines = ev.target.result.trim().split('\n')
        const hdr = lines[0].split(',').map(h => h.trim().toLowerCase())
        const idx = (n) => hdr.findIndex(h => h === n.toLowerCase())
        const stIdx = idx('st_cd')
        if (stIdx < 0) { toast.error('CSV needs ST_CD column'); return }
        // a ST_NAME column in the file is ignored: the page shows the store master's name
        const dayIdx = Object.fromEntries(DAYS.map(d => [d.key, idx(d.key)]))
        const isTrue = (v) => /^(1|y|yes|true)$/i.test(v || '')
        const newRows = lines.slice(1).filter(l => l.trim()).map(l => {
          const cols = l.split(',').map(c => c.trim())
          return {
            st_cd: cols[stIdx],
            mon: isTrue(cols[dayIdx.mon]), tue: isTrue(cols[dayIdx.tue]), wed: isTrue(cols[dayIdx.wed]),
            thu: isTrue(cols[dayIdx.thu]), fri: isTrue(cols[dayIdx.fri]), sat: isTrue(cols[dayIdx.sat]),
            is_active: true, _dirty: true, _new: false,
          }
        }).filter(r => r.st_cd)
        setRows(prev => {
          const map = new Map(prev.map(r => [r.st_cd || r._id, r]))
          newRows.forEach(r => {
            const old = map.get(r.st_cd)
            map.set(r.st_cd, { ...(old || { master_status: 'EXTRA' }), ...r, _id: old?._id || r.st_cd, _dirty: true })
          })
          return [...map.values()]
        })
        setPendingSource({ source: 'CSV_IMPORT', note: `CSV: ${file.name}` })
        toast.success(`Imported ${newRows.length} row(s) from ${file.name} — click Save to persist`)
      } catch { toast.error('CSV parse failed') }
    }
    reader.readAsText(file)
    e.target.value = ''
  }

  const openHistory = async (r) => {
    setHistoryFor(r); setHistoryData([]); setHistoryLoading(true)
    try {
      const { data } = await pendAlcAPI.scheduleAudit({ st_cd: r.st_cd, page_size: 200 })
      setHistoryData(data?.data || [])
    } catch {
      toast.error('Failed to load history')
    } finally { setHistoryLoading(false) }
  }
  const closeHistory = () => { setHistoryFor(null); setHistoryData([]) }
  useEffect(() => {
    if (!historyFor) return undefined
    const onKey = (e) => { if (e.key === 'Escape') closeHistory() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [historyFor])

  // access: export-open — blank CSV template (headers + hard-coded sample rows, no data)
  const downloadTemplate = () => {
    const csv = 'ST_CD,MON,TUE,WED,THU,FRI,SAT\n'
              + 'HB05,1,0,1,0,1,0\n'
              + 'HB08,1,1,1,1,1,1\n'
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
    a.download = 'BDC_Schedule_Template.csv'
    document.body.appendChild(a); a.click(); document.body.removeChild(a)
    setTimeout(() => URL.revokeObjectURL(a.href), 1000)
  }

  // a count of stores per HUB opens just those stores (7.7): the HUB column filter on that hub
  const openHub = useCallback((hub) => {
    setCardFilter(''); setSearch('')
    setFilters({ hub: { sel: [hub], mode: 'in' } })
  }, [])

  // ----- the table's columns ------------------------------------------------
  const SRC_S = `Source: ${T_SCHED} (this page)`
  const SRC_M = `Source: ${T_MASTER} (Upload Data / Data Editor)`
  const columns = useMemo(() => [
    { key: 'st_cd', label: 'ST_CD', tip: `Store code (SAP plant)\n= the key both tables are joined on\n${SRC_S} · ${T_MASTER}`,
      render: r => (r._new
        ? <input value={r.st_cd} onChange={e => setField(r._id, 'st_cd', e.target.value.toUpperCase())} placeholder="HB05"
            className="w-20 px-1.5 py-0.5 border border-gray-300 rounded font-mono font-bold text-[11px] focus:outline-none focus:border-indigo-400" />
        : <span className="font-mono font-bold text-gray-800">{r.st_cd}</span>) },
    { key: 'master_status', label: 'STATUS',
      tip: `OK = the store is in both tables · EXTRA = in the schedule, not in the store master · MISSING = in the store master, no schedule yet\n= ${T_SCHED} joined with ${T_MASTER} on ST_CD`,
      render: r => { const b = STATUS_BADGE[r.master_status] || STATUS_BADGE.OK
        return <span className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded text-[9px] font-bold ${b.cls}`}><b.icon size={9} />{b.label}</span> } },
    { key: 'store_name', label: 'STORE NAME', value: storeName,
      tip: `The store's name in the store master (blank when the store is not in it)\n${SRC_M} · ST_NM` },
    { key: 'pattern', label: 'PATTERN', band: 'SCHED', tip: `The ticked days in short (Daily, M/W/F, …)\n= worked out from MON–SAT and ACTIVE`, value: patternOf,
      render: r => { const p = patternOf(r); return <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${PATTERN_TONE[p] || 'bg-gray-50 text-gray-600'}`}>{p}</span> } },
    { key: 'days', label: 'DAYS / WK', band: 'SCHED', align: 'right', tip: 'How many days a week the store gets a BDC\n= count of MON–SAT ticked (blank when not set)',
      value: r => (r.master_status === 'MISSING' ? null : dayCount(r)) },
    ...DAYS.map(d => ({
      key: d.key, label: d.label, band: 'SCHED',
      tip: `Ticked = Generate BDC picks this store on ${d.name}s (when Active)\n${SRC_S}\nNote: TOTAL = stores shown that get a BDC this day (ticked and Active)`,
      value: r => yesNo(r[d.key]),
      render: r => <input type="checkbox" checked={!!r[d.key]} disabled={r.master_status === 'EXTRA' && !r._new ? true : !canDays(r)}
        onChange={() => setField(r._id, d.key, !r[d.key])} aria-label={`${d.name} for ${r.st_cd || 'new store'}`}
        className="accent-indigo-600 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed" />,
    })),
    { key: 'is_active', label: 'ACTIVE', band: 'SCHED', tip: `Unticked = no BDC on any day, whatever days are ticked\n${SRC_S}`,
      value: r => (r.master_status === 'MISSING' ? 'Not set' : r.is_active !== false ? 'Active' : 'Inactive'),
      render: r => <input type="checkbox" checked={r.is_active !== false} disabled={r.master_status === 'MISSING' || !(isNewRow(r) ? acc.create : acc.status)}
        onChange={e => setField(r._id, 'is_active', e.target.checked)} aria-label={`Active for ${r.st_cd || 'new store'}`}
        className="accent-indigo-600 disabled:opacity-40" /> },
    { key: 'updated_at', label: 'SAVED (IST)', band: 'SCHED', tip: `When this store's schedule was last saved\n${SRC_S} · UPDATED_AT`,
      value: r => (r.updated_at ? fmtDateTime(r.updated_at, { seconds: false, label: false, fallback: '' }) : ''),
      sortValue: r => r.updated_at || '' },
    { key: 'updated_by', label: 'SAVED BY', band: 'SCHED', tip: `Who last saved it\n${SRC_S} · UPDATED_BY` },
    { key: 'hub', label: 'HUB', band: 'MASTER', tip: `The hub the store is served through\n${SRC_M} · HUB\nNote: not used to pick BDC stores — only the day ticks and Active are`,
      render: r => (r.hub ? <span className="font-mono font-bold text-indigo-700">{r.hub}</span> : '') },
    { key: 'hub_stores', label: 'HUB STORES', band: 'MASTER', align: 'right', value: r => (r.hub ? hubCount[r.hub] || 0 : null),
      tip: `How many stores of the master have this HUB — click to see just them\n= count of ${T_MASTER} rows with the same HUB`,
      render: r => { const n = r.hub ? hubCount[r.hub] || 0 : null
        if (!n) return n == null ? '' : '0'
        return <button onClick={() => openHub(r.hub)} className="text-indigo-700 hover:underline tabular-nums" title={`Show the ${n} store(s) of hub ${r.hub}`}><Fig v={n} /></button> } },
    { key: 'rdc', label: 'RDC', band: 'MASTER', tip: `The store's own warehouse\n${SRC_M} · RDC`,
      render: r => (r.rdc ? <span className="font-mono text-gray-700">{r.rdc}</span> : '') },
    { key: 'st_status', label: 'ST STATUS', band: 'MASTER', tip: `OLD = running store · UPC = upcoming store\n${SRC_M} · ST_STATUS` },
    { key: 'listing', label: 'LISTING', band: 'MASTER', tip: `Yes = the store takes part in Listing\n${SRC_M} · LISTING (1 / 0)`,
      value: r => (r.listing == null ? '' : r.listing === 1 ? 'Yes' : 'No') },
    { key: 'op_dt', label: 'OPENING DATE', band: 'MASTER', tip: `${SRC_M} · OP_DT` },
    { key: 'check', label: 'CHECK', tip: 'Things to look at on this row (blank = nothing)\n= no day ticked, RDC that is a store code, not in the master, no schedule, no HUB / RDC',
      value: r => checksOf(r).join(' · '),
      render: r => <span className="flex flex-wrap gap-1">{checksOf(r).map(c => <span key={c} className="px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 text-[9px] font-semibold whitespace-nowrap">{c}</span>)}</span> },
    { key: '_act', label: 'HISTORY', nofilter: true, noexport: true, value: () => '', tip: `Change history of the store's schedule (ARS_STORE_BDC_SCHEDULE_AUDIT); bin = delete its schedule`,
      render: r => (
        <span className="inline-flex items-center gap-1.5">
          <button onClick={() => openHistory(r)} disabled={r._new} title="View change history" aria-label={`History of ${r.st_cd}`}
            className="text-indigo-600 disabled:text-gray-300"><History size={12} /></button>
          {(acc.del || r._new || r.master_status === 'MISSING') && (
            <button onClick={() => removeRow(r)} title="Delete this schedule" aria-label={`Delete ${r.st_cd || 'new row'}`} className="text-red-600"><Trash2 size={12} /></button>
          )}
        </span>) },
  // eslint-disable-next-line react-hooks/exhaustive-deps
  ], [setField, storeName, hubCount, checksOf, openHub, acc.create, acc.edit, acc.status, acc.del])

  // rows after the table's column filters + search: what the tiles count (every filter but the tile's own)
  const tileRows = useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    let out = rows.filter(r => columns.every(c => passColumn(filters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, columns.map(c => val(c, r))))
    return out
  }, [rows, columns, filters, search])

  const TILE_TEST = useMemo(() => {
    const live = (r) => r.master_status !== 'MISSING' && r.is_active !== false
    return {
      daily:    r => live(r) && dayCount(r) === 6,
      threex:   r => live(r) && dayCount(r) === 3,
      twox:     r => live(r) && dayCount(r) === 2,
      onex:     r => live(r) && dayCount(r) === 1,
      otherx:   r => live(r) && (dayCount(r) === 4 || dayCount(r) === 5),
      noday:    r => live(r) && dayCount(r) === 0,
      inactive: r => r.master_status !== 'MISSING' && r.is_active === false,
      extra:    r => r.master_status === 'EXTRA',
      missing:  r => r.master_status === 'MISSING',
    }
  }, [])
  const stats = useMemo(() => {
    const out = { total: tileRows.length }
    Object.entries(TILE_TEST).forEach(([k, t]) => { out[k] = tileRows.filter(t).length })
    return out
  }, [tileRows, TILE_TEST])

  const tableRows = useMemo(() => (cardFilter && TILE_TEST[cardFilter] ? rows.filter(TILE_TEST[cardFilter]) : rows),
    [rows, cardFilter, TILE_TEST])
  const shownCount = useMemo(() => (cardFilter && TILE_TEST[cardFilter] ? tileRows.filter(TILE_TEST[cardFilter]).length : tileRows.length),
    [tileRows, cardFilter, TILE_TEST])

  const totals = useCallback((shown) => {
    const out = {}
    DAYS.forEach(d => {
      const n = shown.filter(r => r[d.key] && r.is_active !== false && r.master_status !== 'MISSING').length
      out[d.key] = <span className="tabular-nums" title={`${n} store(s) shown get a BDC on ${d.name}s`}><Fig v={n} /></span>
    })
    out.is_active = <span className="tabular-nums" title="Active stores shown"><Fig v={shown.filter(r => r.is_active !== false && r.master_status !== 'MISSING').length} /></span>
    out.check = <span title="Rows shown with something to check">{shown.filter(r => checksOf(r).length).length} to check</span>
    return out
  }, [checksOf])

  const tile = (k, label, sub, tone, tip) => (
    <Kpi key={k} label={label} value={(stats[k] ?? 0).toLocaleString('en-IN')} sub={sub} tone={tone} tip={tip} active={cardFilter === k}
      onClick={stats[k] || cardFilter === k ? () => setCardFilter(p => (p === k ? '' : k)) : undefined} />
  )
  const anyFilter = !!(cardFilter || search.trim() || Object.keys(filters).some(k => filters[k]))
  const clearAll = () => { setCardFilter(''); setFilters({}); setSearch('') }

  const canSave = acc.create || acc.edit || acc.status
  return (
    <div className="p-4 space-y-3 text-[11px] text-gray-800 bg-gray-50 min-h-screen">
      {/* Header */}
      <div className="flex items-center gap-2.5 flex-wrap">
        <CalendarDays size={16} className="text-indigo-600" />
        <div>
          <div className="text-[13px] font-extrabold">Store BDC Schedule <ScopeNote className="ml-2" /></div>
          <div className="text-[10px] text-gray-400">
            Mon–Sat BDC days per store ({T_SCHED}) · store name, HUB, RDC, status read from the store master ({T_MASTER})
          </div>
        </div>
        <div className="flex-1" />
        <button onClick={() => setShowSources(s => !s)} aria-expanded={showSources}
          className="inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px] hover:border-indigo-300">
          <Database size={11} /> Where this data comes from {showSources ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
        </button>
        <button onClick={load} disabled={loading}
          className="inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px]">
          <RefreshCw size={11} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
        {(acc.create || acc.edit) && (
          <button onClick={() => fileRef.current?.click()}
            className="inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px]">
            <Upload size={11} /> Import
          </button>
        )}
        <button onClick={downloadTemplate}
          className="inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px]">
          <Download size={11} /> Template
        </button>
        <input ref={fileRef} type="file" accept=".csv" onChange={handleCsvUpload} className="hidden" />
        {acc.create && (
          <button onClick={addRow} className="inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px]">
            <Plus size={11} /> Add Store
          </button>
        )}
        <button onClick={saveDirty} disabled={saving || dirtyRows.length === 0 || !canSave}
          title={canSave ? undefined : "Needs the 'Add', 'Edit' or 'Active / Inactive' permission on BDC Schedule (Settings → Roles)"}
          className="inline-flex items-center gap-1 px-3 py-1 rounded border border-green-600 bg-green-50 text-green-700 font-bold text-[10px] disabled:opacity-50">
          <Save size={11} /> Save{dirtyRows.length > 0 ? ` (${dirtyRows.length})` : ''}
        </button>
      </div>

      <SourceStrip sources={sources} onOpen={() => setShowSources(true)} />
      {showSources && <SourcesPanel sources={sources} onClose={() => setShowSources(false)} />}

      {/* Tiles — count the rows the table's filters and search leave; click to filter, again to clear */}
      <div className="flex flex-wrap gap-2">
        <Kpi label="STORES" value={stats.total.toLocaleString('en-IN')} sub={anyFilter ? 'click to clear every filter' : `of ${rows.length.toLocaleString('en-IN')}`}
          active={!cardFilter} onClick={clearAll} tip="Rows left by the table's filters and search — click to clear them all" />
        {tile('daily', 'DAILY', '6 days a week', 'text-green-700', 'Active, all six days ticked')}
        {tile('threex', '3× / WK', 'M/W/F · etc', 'text-cyan-700', 'Active, three days ticked')}
        {tile('twox', '2× / WK', 'T/Th · etc', 'text-indigo-700', 'Active, two days ticked')}
        {tile('onex', '1× / WK', 'single day', 'text-amber-700', 'Active, one day ticked')}
        {(stats.otherx > 0 || cardFilter === 'otherx') && tile('otherx', '4–5× / WK', 'four or five days', 'text-gray-700', 'Active, four or five days ticked')}
        {tile('noday', 'NO DAY', 'active, never gets a BDC', 'text-amber-700', 'Active but no day ticked — Generate BDC never picks these stores')}
        {tile('inactive', 'INACTIVE', 'no BDC', 'text-gray-500', 'Active unticked — no BDC on any day')}
        {tile('extra', 'EXTRA', 'not in store master', 'text-amber-700', `In ${T_SCHED} but not in ${T_MASTER}`)}
        {tile('missing', 'MISSING', 'needs a schedule', 'text-red-700', `In ${T_MASTER} but no row in ${T_SCHED} yet`)}
      </div>

      {loading && !rows.length ? (
        <div className="bg-white border border-gray-200 rounded-lg p-8 text-center text-gray-400">Loading…</div>
      ) : (
        <GhTable id="schedule" prefsPrefix={PREFS} exportPage={PAGE} csvName="BDC_Schedule"
          rows={tableRows} columns={columns} rowKey={r => r._id} bands={BANDS} stickyFirst wrapHeader
          filters={filters} onFilters={setFilters} search={search} onSearch={setSearch} totals={totals}
          defaultHidden={['op_dt', 'updated_by']}
          rowClass={r => (r._dirty ? 'bg-amber-50' : r.master_status === 'MISSING' ? 'bg-red-50/60' : r.master_status === 'EXTRA' ? 'bg-amber-50/50' : '')}
          emptyText={rows.length === 0 ? 'No schedules yet — click "Add Store" or import a CSV' : 'No stores match these filters'}
          maxHeight="64vh"
          toolbar={cardFilter ? (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-bold">
              Tile: {cardFilter.toUpperCase()} <X size={10} className="cursor-pointer" onClick={() => setCardFilter('')} aria-label="Clear the tile filter" />
            </span>
          ) : null} />
      )}

      <div className="text-[10px] text-gray-400">
        Showing {shownCount.toLocaleString('en-IN')} of {rows.length.toLocaleString('en-IN')} stores
        {dirtyRows.length > 0 && <span className="text-amber-600 font-semibold ml-2">· {dirtyRows.length} unsaved</span>}
      </div>

      {pendingSource.source === 'CSV_IMPORT' && (
        <div className="flex items-center gap-2 px-3 py-1.5 rounded border border-amber-300 bg-amber-50 text-amber-700">
          <Upload size={11} />
          <span>Next Save will be tagged as <b>CSV_IMPORT</b> ({pendingSource.note})</span>
          <span className="flex-1" />
          <button onClick={() => setPendingSource({ source: 'UI', note: null })} className="text-[10px] font-bold underline">Tag as UI instead</button>
        </div>
      )}

      {historyFor && (
        <div onClick={closeHistory} className="fixed inset-0 bg-black/40 z-50 flex justify-end">
          <div onClick={e => e.stopPropagation()} role="dialog" aria-label={`Change history of ${historyFor.st_cd}`}
            className="w-[900px] max-w-[96vw] h-screen bg-white shadow-2xl flex flex-col">
            <div className="flex items-center gap-2.5 px-4 py-3 border-b border-gray-200">
              <History size={14} className="text-indigo-600" />
              <div className="text-[13px] font-extrabold">Change history · <code>{historyFor.st_cd}</code></div>
              <span className="text-[10px] text-gray-400">ARS_STORE_BDC_SCHEDULE_AUDIT · {historyData.length} entries</span>
              <div className="flex-1" />
              <button onClick={closeHistory} aria-label="Close" className="text-gray-400 text-lg">×</button>
            </div>
            <div className="flex-1 overflow-auto p-3">
              {historyLoading ? <div className="p-8 text-center text-gray-400">Loading…</div> : (
                <GhTable id="history" displayFrom="schedule" prefsPrefix={PREFS} exportPage={PAGE} slim
                  csvName={`BDC_Schedule_History_${historyFor.st_cd}`} rows={historyData} rowKey={h => h.log_id}
                  emptyText="No audit entries yet for this store." maxHeight="80vh"
                  defaultSort={{ key: 'change_time', dir: 'desc' }}
                  columns={HISTORY_COLUMNS} />
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

const ACTION_TONE = { INSERT: 'bg-green-50 text-green-700', DELETE: 'bg-red-50 text-red-700' }
const HISTORY_COLUMNS = [
  { key: 'change_time', label: 'WHEN (IST)', tip: 'ARS_STORE_BDC_SCHEDULE_AUDIT · CHANGE_TIME',
    value: h => fmtDateTime(h.change_time, { label: false, fallback: '' }), sortValue: h => h.change_time || '' },
  { key: 'action', label: 'ACTION', render: h => <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${ACTION_TONE[h.action] || 'bg-sky-50 text-sky-700'}`}>{h.action}</span> },
  { key: 'source', label: 'SOURCE', tip: 'UI = typed on this page · CSV_IMPORT = from Import · API = another program' },
  { key: 'user', label: 'USER' },
  { key: 'field', label: 'FIELD', render: h => <span className="font-mono font-bold">{h.field}</span> },
  { key: 'old_value', label: 'OLD', render: h => <span className="text-gray-400 line-through">{h.old_value ?? ''}</span> },
  { key: 'new_value', label: 'NEW', render: h => <span className="font-semibold">{h.new_value ?? ''}</span> },
  { key: 'note', label: 'NOTE', wrap: true },
]

// ---------------------------------------------------------------------------
// One line under the header: where the two tables come from and their last change
function SourceStrip({ sources, onOpen }) {
  if (!sources) return null
  const s = sources.schedule || {}, m = sources.store_master || {}
  const up = m.last_upload
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-3 py-1.5 rounded-lg border border-gray-200 bg-white text-[10px] text-gray-600">
      <span><b className="text-indigo-700">Days + Active</b> · {T_SCHED} · last saved {fmtDateTime(s.last_change_at, { seconds: false })}{s.last_change_by ? ` by ${s.last_change_by}` : ''}</span>
      <span><b className="text-emerald-700">STORE NAME · HUB · RDC · ST STATUS · LISTING</b> · {T_MASTER} · {up
        ? <>last upload {fmtDateTime(up.at, { seconds: false })}{up.by ? ` by ${up.by}` : ''}</>
        : 'no upload in the log'}</span>
      <button onClick={onOpen} className="text-indigo-600 hover:underline">details</button>
    </div>
  )
}

// "Where this data comes from": one row per source, on the page's table (Table Standard: detail = parent table)
function SourcesPanel({ sources, onClose }) {
  const s = sources?.schedule || {}, m = sources?.store_master || {}
  const up = m.last_upload, ed = m.last_edit
  const when = (v) => (v ? fmtDateTime(v, { seconds: false, label: false, fallback: '' }) : '')
  const rows = [
    { k: 'sched', cols: 'ST_CD, MON–SAT, ACTIVE, SAVED',
      from: `${T_SCHED} (Rep_Data)`,
      by: 'This page: Save, Import CSV, Add Store, delete. Every change is logged in ARS_STORE_BDC_SCHEDULE_AUDIT (clock icon on a row).',
      now: `${(s.rows ?? 0).toLocaleString('en-IN')} stores · ${(s.active ?? 0).toLocaleString('en-IN')} active · ${(s.audit_rows ?? 0).toLocaleString('en-IN')} logged changes`,
      last: s.last_change_at ? `${when(s.last_change_at)}${s.last_change_by ? ` by ${s.last_change_by}` : ''}${s.last_audit_source ? ` (${s.last_audit_source})` : ''}` : '',
      used: 'Pending Allocation › Generate BDC takes the stores whose day is ticked and that are Active. Listing selects the same stores for its picking date.' },
    { k: 'master', cols: 'STORE NAME, HUB, RDC, ST STATUS, LISTING, OPENING DATE',
      from: `${T_MASTER} (Rep_Data)`,
      by: 'Data Management › Upload Data (whole file, Upsert) or Data Editor (one cell). Not changed on this page.',
      now: m.exists ? `${(m.rows ?? 0).toLocaleString('en-IN')} stores · ${m.hubs ?? 0} HUBs · ${m.rdcs ?? 0} RDCs${m.listed != null ? ` · ${m.listed} listed` : ''}` : 'table not found',
      last: [up ? `Upload ${when(up.at)}${up.by ? ` by ${up.by}` : ''}${up.note ? ` — ${up.note}` : ''}` : '',
             ed ? `Edit ${when(ed.at)}${ed.by ? ` by ${ed.by}` : ''}${ed.columns ? ` — ${String(ed.columns).replace(/[[\]"]/g, '')}` : ''}${ed.key ? ` of ${String(ed.key).replace('ST_CD=', '')}` : ''}` : '']
        .filter(Boolean).join(' · '),
      used: 'Information here (BDC stores are not picked by HUB or RDC). RDC = the store\'s own warehouse in Listing and Allocation.' },
    { k: 'hub', cols: 'HUB STORES',
      from: `Worked out on this page from ${T_MASTER}`,
      by: 'Counts the master rows with the same HUB (click a count to see those stores).',
      now: m.exists ? `${m.hubs ?? 0} HUBs` : '', last: '', used: 'Review only.' },
    { k: 'status', cols: 'STATUS (OK / EXTRA / MISSING)',
      from: `${T_SCHED} joined with ${T_MASTER} on ST_CD`,
      by: 'OK = in both · EXTRA = only in the schedule · MISSING = only in the master',
      now: m.exists ? `${m.extra ?? 0} extra · ${m.missing ?? 0} missing` : '', last: '', used: 'Review only.' },
    { k: 'derived', cols: 'PATTERN, DAYS / WK, CHECK',
      from: 'Worked out on this page', by: 'From MON–SAT and ACTIVE; CHECK lists things to look at on the row.',
      now: '', last: '', used: 'Review only.' },
  ]
  const cols = [
    { key: 'cols', label: 'COLUMNS ON THIS PAGE', wrap: true, render: r => <span className="font-semibold">{r.cols}</span> },
    { key: 'from', label: 'COMES FROM', wrap: true, render: r => <span className="font-mono text-[10px]">{r.from}</span> },
    { key: 'by', label: 'FILLED / CHANGED BY', wrap: true },
    { key: 'now', label: 'NOW', wrap: true },
    { key: 'last', label: 'LAST CHANGE (IST)', wrap: true },
    { key: 'used', label: 'USED FOR', wrap: true },
  ]
  return (
    <div className="bg-white border border-gray-200 rounded-lg p-2">
      <div className="flex items-center gap-2 mb-1.5 px-1">
        <Database size={12} className="text-indigo-600" />
        <span className="font-bold text-[12px]">Where this data comes from</span>
        <span className="text-[10px] text-gray-400">hover a column header in the table for its own source</span>
        <span className="flex-1" />
        <button onClick={onClose} aria-label="Close" className="text-gray-400"><X size={13} /></button>
      </div>
      {!sources ? <div className="p-3 text-gray-400">Could not read the sources.</div> : (
        <GhTable id="sources" displayFrom="schedule" prefsPrefix={PREFS} exportPage={PAGE} slim rows={rows} columns={cols}
          rowKey={r => r.k} csvName="BDC_Schedule_Sources" maxHeight="40vh" />
      )}
    </div>
  )
}
