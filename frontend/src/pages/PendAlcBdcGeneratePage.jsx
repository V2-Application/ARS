/**
 * PendAlcBdcGeneratePage — Pending Allocation › Generate BDC (2026-11-23).
 *
 * One run = one BDC type:
 *   FRESH — pending with ALLOC_TYPE FRESH or blank; file: Serial No, BDC DATE, BDC NO, VENDOR,
 *           MATERIAL NO, BDC-QTY, RECEIVING STORE, Picking Date, Remark
 *   GRT   — pending with ALLOC_TYPE GRT; file (PTL format): Serial No, BDC DATE, BDC NO, VENDOR,
 *           MATERIAL NO, QUANTITY, RECEIVING STORE, BIN (bins from the BIN2BIN session; blank when none)
 *   FA / CONS — pending with ALLOC_TYPE FA / CONS (the FA & CONS module's lines, central pending
 *           2026-11-30); same file as FRESH; stores checked against the FA & CONS Store Master
 *           (ACTIVE 1) instead of LISTING
 * Separate BDC (2026-11-26): pending of a MAJ_CAT on BDC Hold › Separate BDC (liquid / damage-prone)
 * goes in a BDC of its own — per SRC RDC a second BDC NO and file (…_<SRC>_SEPARATE_…), FRESH and GRT.
 * Any BDC date (Sunday too). The store list starts from the BDC Schedule for that weekday;
 * stores can be added (typed / pasted) or removed. Every store is checked against the store
 * master (VW_MASTER_STORE): LISTING other than 1 → skipped, shown here, no BDC for it.
 * One Generate BDC runs at a time (any server); each run is saved fully or not at all.
 * Backend: app/services/bdc_generate_service.py · spec: docs/manual/pendalc.md › 5. Create BDC.
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { pendAlcAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { todayIst, fmtDate } from '@/utils/istTime'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { passColumn, matchGlobal } from '@/components/facons/ColumnFilter'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import MultiPick from '@/components/ui/MultiPick'
import {
  FileDown, RefreshCw, CalendarDays, Plus, Minus, X, AlertTriangle, CheckCircle2, Download, Trash2,
} from 'lucide-react'

const PAGE = 'PAGE_PEND_BDC_GENERATE'
const PREFS = 'pendAlcBdcGenerate.table.'
const POLL_ERROR_TOLERANCE = 5        // a transient 502/504 must not fail a run that already saved
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
const weekdayOf = (d) => (d ? WEEKDAYS[new Date(d).getUTCDay()] : '')   // 'YYYY-MM-DD' parses as UTC midnight
const TYPES = {
  FRESH: { label: 'FRESH', tip: 'Pending with ALLOC_TYPE FRESH or blank.\nFile: Serial No, BDC DATE, BDC NO, VENDOR, MATERIAL NO, BDC-QTY, RECEIVING STORE, Picking Date, Remark' },
  GRT:   { label: 'GRT',   tip: 'Pending with ALLOC_TYPE GRT.\nFile (PTL format): Serial No, BDC DATE, BDC NO, VENDOR, MATERIAL NO, QUANTITY, RECEIVING STORE, BIN\nBIN = the bin of the BIN2BIN session the line came from; blank when the line has none' },
  FA:    { label: 'FA',    tip: 'Pending with ALLOC_TYPE FA (the FA & CONS module).\nFile: as FRESH (Serial No, BDC DATE, BDC NO, VENDOR, MATERIAL NO, BDC-QTY, RECEIVING STORE, Picking Date, Remark)\nStores: ACTIVE 1 on the FA & CONS Store Master (not LISTING)' },
  CONS:  { label: 'CONS',  tip: 'Pending with ALLOC_TYPE CONS (the FA & CONS module).\nFile: as FRESH (Serial No, BDC DATE, BDC NO, VENDOR, MATERIAL NO, BDC-QTY, RECEIVING STORE, Picking Date, Remark)\nStores: ACTIVE 1 on the FA & CONS Store Master (not LISTING)' },
}
const isFaCons = (t) => t === 'FA' || t === 'CONS'
const splitCodes = (txt) => String(txt || '').split(/[\s,;]+/).map(s => s.trim().toUpperCase()).filter(Boolean)
const uniq = (a) => [...new Set(a)]
const n0 = (v) => Math.round(v || 0).toLocaleString('en-IN')
const SUMS = ['lines', 'units', 'held_units', 'open_bdc_units']
const SEP_SUMS = ['sep_lines', 'sep_units', 'sep_held_units', 'sep_open_bdc_units']   // the part in the separate BDC
const PART_TONE = { MAIN: 'bg-gray-100 text-gray-600', SEPARATE: 'bg-fuchsia-50 text-fuchsia-700' }
const partBadge = (p) => <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${PART_TONE[p] || ''}`}>{p}</span>

// Header box of the TICK column: ticks / unticks every LISTED store the table shows
// (after its filters and search); SKIP stores can never be ticked.
function TickAll({ shownRef, unticked, setUnticked, disabled }) {
  const shown = (shownRef.current || []).filter(r => r.status === 'OK')
  const n = shown.filter(r => !unticked.has(r.st_cd)).length
  const all = shown.length > 0 && n === shown.length
  return (
    <input type="checkbox" checked={all} disabled={disabled || !shown.length}
      ref={el => { if (el) el.indeterminate = n > 0 && !all }}
      aria-label="Tick or untick every shown listed store"
      title={all ? `Untick the ${shown.length} shown store(s) — leave them out of this BDC` : `Tick the ${shown.length} shown listed store(s)`}
      onChange={() => setUnticked(prev => {
        const next = new Set(prev)
        shown.forEach(r => (all ? next.add(r.st_cd) : next.delete(r.st_cd)))
        return next
      })}
      onClick={e => e.stopPropagation()} className="accent-indigo-600" />
  )
}

const splitList = (s) => String(s || '').split(',').map(x => x.trim()).filter(Boolean)

// WHY SKIPPED / HELD text of a store row
function whyText(r) {
  if (r.status !== 'OK') return r.reason || ''
  const bits = (r.held_why || []).map(h => {
    const keys = h.keys || []
    const shown = keys.slice(0, 3).join(', ') + (keys.length > 3 ? ` +${keys.length - 3} more` : '')
    return `Held ${n0(h.units)} u (${h.lines} line${h.lines === 1 ? '' : 's'}): ${h.label}${shown ? ' — ' + shown : ''}`
  })
  if (r.open_bdc_units > 0) bits.push(`In open BDC ${n0(r.open_bdc_units)} u (waiting for DO)`)
  return bits.join('; ')
}

const STATUS_TONE = {
  SEND: 'bg-green-50 text-green-700', HELD: 'bg-amber-50 text-amber-800', 'IN OPEN BDC': 'bg-sky-50 text-sky-700',
}

// One store's article lines for this BDC type and picks — what Generate BDC does with each
// (SEND / HELD + why / IN OPEN BDC + BDC NO). Same table component as the page.
function StoreLinesWindow({ store, status: status0, atype, srcRdc, majCat, majBody, onClose }) {
  const [rows, setRows] = useState(null)
  const [err, setErr] = useState('')
  const [status, setStatus] = useState(status0 || '')
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')
  useEffect(() => {
    let live = true
    pendAlcAPI.bdcStoreLines({ st_cd: store.st_cd, alloc_type: atype, src_rdc: srcRdc, ...majBody })
      .then(({ data }) => { if (live) setRows(data?.data || []) })
      .catch(e => { if (live) setErr(e.response?.data?.detail || 'Could not read the lines') })
    return () => { live = false }
  }, [store.st_cd, atype, srcRdc, majCat, majBody.maj_cat_out.length])   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const esc = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [onClose])

  const cols = useMemo(() => [
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse = the BDC file (VENDOR)', render: r => <span className="font-mono font-bold">{r.src_rdc}</span> },
    { key: 'material_no', label: 'MATERIAL NO', tip: 'Article number as in the BDC file (no leading zeros)', render: r => <span className="font-mono">{r.material_no}</span> },
    { key: 'maj_cat', label: 'MAJ_CAT', tip: 'Category of the article' },
    { key: 'gen_art_number', label: 'GEN_ART', tip: 'Generic article' },
    { key: 'clr', label: 'CLR', tip: 'Colour' },
    { key: 'status', label: 'STATUS', tip: 'SEND = goes into this BDC\nHELD = a dispatch control keeps it back\nIN OPEN BDC = already sent, waiting for DO',
      render: r => <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${STATUS_TONE[r.status] || ''}`}>{r.status}</span> },
    { key: 'bdc_file', label: 'BDC', tip: 'MAIN = the SRC RDC\'s BDC\nSEPARATE = its separate BDC — the MAJ_CAT is on BDC Hold › Separate BDC (liquid / damage-prone)',
      render: r => partBadge(r.bdc_file) },
    { key: 'held_by', label: 'HELD BY', tip: 'The dispatch control that holds the line: article hold / division delete / store × MAJ_CAT' },
    { key: 'held_key', label: 'HELD ON', tip: 'What the control matched: GEN_ART / CLR, the division, or the MAJ_CAT' },
    { key: 'open_bdc_no', label: 'OPEN BDC NO', tip: 'The open BDC the line is in (waiting for DO) — click to see it on the Open BDC Report, where a line SAP will not make a DO for can be closed',
      render: r => (r.open_bdc_no
        ? <Link to={`/pend-alc/open-bdc?allocation_no=${encodeURIComponent(r.open_bdc_no)}&st_cd=${encodeURIComponent(store.st_cd)}`}
            className="font-mono text-indigo-700 hover:underline" title={`Open ${r.open_bdc_no} for ${store.st_cd} on the Open BDC Report`}>{r.open_bdc_no}</Link>
        : '') , value: r => r.open_bdc_no || '' },
    { key: 'pend_qty', label: 'PEND', align: 'right', tip: 'Open pending = ALLOC − DO (what the BDC sends for a SEND line)' },
    { key: 'alloc_qty', label: 'ALLOC', align: 'right', tip: 'Allocated (all open sessions of the line)' },
    { key: 'do_qty', label: 'DO', align: 'right', tip: 'DO received so far' },
    { key: 'sessions', label: 'SESSIONS', align: 'right', tip: 'Open allocation sessions the line adds up' },
    { key: 'modes', label: 'MODE', tip: 'How the pending came (TBL / RL / TBC / MANUAL / 1SZ / BIN2BIN …)' },
    { key: 'first_approved_at', label: 'APPROVED (IST)', tip: 'Oldest approval of the line', value: r => (r.first_approved_at ? fmtDate(r.first_approved_at, { fallback: '' }) : ''),
      sortValue: r => r.first_approved_at || '' },
  ], [])
  // chip counts come from the rows the table's filters + search leave (filters cascade)
  const passRows = useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    let out = (rows || []).filter(r => cols.every(c => passColumn(filters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, cols.map(c => val(c, r))))
    return out
  }, [rows, cols, filters, search])
  // SEPARATE = SEND lines that go in the separate BDC
  const inChip = (k) => (r) => (!k ? true : k === 'SEPARATE' ? r.status === 'SEND' && r.bdc_file === 'SEPARATE' : r.status === k)
  const chip = (k, label) => {
    const set = passRows.filter(inChip(k))
    const units = set.reduce((s, r) => s + (r.pend_qty || 0), 0)
    return (
      <button key={k || 'all'} onClick={() => setStatus(k)} disabled={!set.length && status !== k}
        className={`px-2.5 py-1 rounded-full text-[10px] font-bold border disabled:opacity-40 ${status === k ? 'bg-indigo-600 text-white border-indigo-600' : 'bg-white text-gray-700 border-gray-200 hover:border-indigo-300'}`}>
        {label} · {set.length} lines · {n0(units)} u
      </button>
    )
  }
  const shown = (rows || []).filter(inChip(status))
  return (
    <div className="fixed inset-0 z-[70] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-[1400px] max-h-[90vh] flex flex-col" onClick={e => e.stopPropagation()}
        role="dialog" aria-label={`${store.st_cd} article lines`}>
        <div className="flex items-center gap-2 px-4 py-3 border-b border-gray-100 flex-wrap">
          <span className="font-mono font-extrabold text-[13px]">{store.st_cd}</span>
          <span className="text-[12px] font-bold text-gray-700">{store.st_nm || ''}</span>
          <span className="text-[10px] text-gray-500">{atype} pending · {store.schedule} · {store.status === 'OK' ? 'listed' : 'SKIP — ' + (store.reason || '')}
            {srcRdc.length ? ` · SRC RDC ${srcRdc.join(', ')}` : ''}{majCat.length ? ` · ${majCat.length} MAJ_CAT ${majBody.maj_cat_out.length ? 'left out' : 'picked'}` : ''}</span>
          <div className="flex-1" />
          <button onClick={onClose} aria-label="Close" className="text-gray-400 hover:text-gray-700"><X size={15} /></button>
        </div>
        <div className="px-4 py-2 flex flex-wrap gap-1.5 border-b border-gray-100">
          {chip('', 'ALL')}{chip('SEND', 'SEND')}{chip('SEPARATE', 'SEND · SEPARATE BDC')}{chip('HELD', 'HELD')}{chip('IN OPEN BDC', 'IN OPEN BDC')}
        </div>
        <div className="px-4 py-3 overflow-auto">
          {err ? <div className="p-6 text-center text-red-700">{err}</div>
            : rows == null ? <div className="p-8 text-center text-gray-400">Loading the lines…</div>
              : (
                <GhTable id="store_lines" displayFrom="stores" prefsPrefix={PREFS} exportPage={PAGE}
                  csvName={`BDC_${atype}_${store.st_cd}_lines`} rows={shown} columns={cols} stickyFirst wrapHeader
                  rowKey={r => `${r.src_rdc}|${r.article_number}|${r.maj_cat}`} maxHeight="62vh"
                  filters={filters} onFilters={setFilters} search={search} onSearch={setSearch}
                  defaultHidden={['gen_art_number', 'clr', 'modes']}
                  rowClass={r => (r.status === 'HELD' ? 'bg-amber-50/60' : r.status === 'IN OPEN BDC' ? 'bg-sky-50/50' : r.bdc_file === 'SEPARATE' ? 'bg-fuchsia-50/40' : '')}
                  totals={sh => ({ pend_qty: sh.reduce((s, r) => s + r.pend_qty, 0),
                    alloc_qty: sh.reduce((s, r) => s + r.alloc_qty, 0), do_qty: sh.reduce((s, r) => s + r.do_qty, 0) })}
                  emptyText={rows.length ? 'No lines match these filters' : `No open ${atype} pending for ${store.st_cd}`} />
              )}
        </div>
      </div>
    </div>
  )
}

function defaultDate() {
  // tomorrow (IST); a Sunday moves to Monday — pick Sunday by hand when needed
  let t = Date.now() + 86400000
  while (new Date(todayIst(t)).getUTCDay() === 0) t += 86400000
  return todayIst(t)
}

export default function PendAlcBdcGeneratePage() {
  const can = useAuthStore(s => s.can)
  const canRun = can(PAGE, 'RUN')
  const [sp] = useSearchParams()

  const [atype, setAtype] = useState('FRESH')
  const [bdcDate, setBdcDate] = useState(defaultDate)
  const [srcRdc, setSrcRdc] = useState(() => splitList(sp.get('src_rdc')))   // [] = all
  const [majCat, setMajCat] = useState(() => splitList(sp.get('maj_cat')))
  const [majMode, setMajMode] = useState(() => (sp.get('maj_cat_out') ? 'OUT' : 'IN'))   // IN = only these, OUT = leave these out
  const majBody = majMode === 'OUT' ? { maj_cat: [], maj_cat_out: majCat } : { maj_cat: majCat, maj_cat_out: [] }

  const [stores, setStores] = useState([])          // the list the BDC is made for
  const [listFrom, setListFrom] = useState('')       // 'schedule' | 'typed' — a typed list is kept when the date changes
  const [schedInfo, setSchedInfo] = useState(null)   // { weekday, n }
  const [schedStores, setSchedStores] = useState([]) // ticked for the date's weekday in BDC Schedule → PLANNED
  const [unticked, setUnticked] = useState(() => new Set())   // on the list but left out of this BDC
  const shownRef = useRef([])                        // the store rows the table shows (TICK header)
  const [typed, setTyped] = useState('')

  const [check, setCheck] = useState(null)           // /bdc-generate/check answer
  const [checking, setChecking] = useState(false)
  const [checkErr, setCheckErr] = useState('')
  const checkSeq = useRef(0)

  const [running, setRunning] = useState(false)
  const [job, setJob] = useState(null)               // { id, status, progress }
  const [result, setResult] = useState(null)         // completed job result
  const [runErr, setRunErr] = useState('')

  const [cardFilter, setCardFilter] = useState('')   // '' | ok | skip | lines | nolines
  const [openStore, setOpenStore] = useState(null)   // { row, status } — the store's article lines window
  // a figure > 0 opens the store's lines with that status; 0 is plain (Table Standard 7.7)
  const figLink = (r, k, status, what) => (r[k] > 0
    ? <button onClick={() => setOpenStore({ row: r, status })} title={`Open ${r.st_cd}: ${what}`}
        className="text-indigo-700 hover:underline tabular-nums"><Fig v={r[k]} /></button>
    : <span className="tabular-nums"><Fig v={r[k] || 0} /></span>)
  const [filters, setFilters] = useState({})
  const [search, setSearch] = useState('')

  // ── the schedule for the date ────────────────────────────────────────────
  const loadSchedule = useCallback(async (d, { replace = true } = {}) => {
    if (!d) return
    try {
      const { data } = await pendAlcAPI.scheduleStoresFor(d)
      const list = (data?.stores || []).map(s => String(s).trim().toUpperCase())
      setSchedInfo({ weekday: data?.weekday || weekdayOf(d), n: list.length })
      setSchedStores(list)
      if (replace) { setStores(list); setListFrom('schedule'); setUnticked(new Set()) }
      return list
    } catch (e) {
      toast.error(e.response?.data?.detail || 'Could not read the BDC schedule')
      return []
    }
  }, [])

  useEffect(() => {          // a new date reloads the scheduled stores, unless the list was typed
    if (listFrom === 'typed') {
      loadSchedule(bdcDate, { replace: false })
    } else {
      loadSchedule(bdcDate)
    }
  }, [bdcDate])   // eslint-disable-line react-hooks/exhaustive-deps

  // ── check the list (store master + what the BDC takes) ───────────────────
  const runCheck = useCallback(async () => {
    const seq = ++checkSeq.current      // an empty list still asks: the pickers then list every store's values
    setChecking(true)
    try {
      const { data } = await pendAlcAPI.bdcCheck({ stores, alloc_type: atype,
        src_rdc: srcRdc, ...majBody })
      if (seq === checkSeq.current) { setCheck(data); setCheckErr('') }
    } catch (e) {
      if (seq === checkSeq.current) { setCheck(null); setCheckErr(e.response?.data?.detail || 'Check failed') }
    } finally {
      if (seq === checkSeq.current) setChecking(false)
    }
  }, [stores, atype, srcRdc, majCat])

  useEffect(() => {
    const t = setTimeout(runCheck, 350)
    return () => clearTimeout(t)
  }, [runCheck])

  // ── list edits ──────────────────────────────────────────────────────────
  const addTyped = () => {
    const codes = splitCodes(typed)
    if (!codes.length) return
    const bad = codes.filter(c => !/^[A-Z0-9_]{1,20}$/.test(c))
    if (bad.length) { toast.error(`Not a store code: ${bad.slice(0, 5).join(', ')}`); return }
    const next = uniq([...stores, ...codes])
    toast.success(`${next.length - stores.length} store(s) added`)
    setStores(next); setListFrom('typed'); setTyped('')
    setUnticked(prev => { const s = new Set(prev); codes.forEach(c => s.delete(c)); return s })   // added = ticked
  }
  const toggleTick = (st) => setUnticked(prev => {
    const s = new Set(prev)
    if (s.has(st)) s.delete(st); else s.add(st)
    return s
  })
  const removeTyped = () => {
    const codes = new Set(splitCodes(typed))
    if (!codes.size) return
    const next = stores.filter(s => !codes.has(s))
    toast.success(`${stores.length - next.length} store(s) removed`)
    setStores(next); setListFrom('typed'); setTyped('')
  }
  const removeOne = (st) => { setStores(p => p.filter(s => s !== st)); setListFrom('typed') }
  const removeSkipped = () => {
    const skip = new Set((check?.stores || []).filter(r => r.status !== 'OK').map(r => r.st_cd))
    setStores(p => p.filter(s => !skip.has(s))); setListFrom('typed')
  }
  const clearList = () => { setStores([]); setListFrom('typed') }

  // ── generate ────────────────────────────────────────────────────────────
  const schedSet = useMemo(() => new Set(schedStores), [schedStores])
  const rows = useMemo(() => (check?.stores || []).filter(r => stores.includes(r.st_cd)).map(r => ({
    ...r, _key: r.st_cd,
    schedule: schedSet.has(r.st_cd) ? 'PLANNED' : 'ADHOC',
    _ticked: r.status === 'OK' && !unticked.has(r.st_cd),
  })), [check, stores, schedSet, unticked])
  const tickedSet = useMemo(() => new Set(rows.filter(r => r._ticked).map(r => r.st_cd)), [rows])
  // what this BDC sends: the ticked stores only
  const tot = useMemo(() => {
    const t = Object.fromEntries([...SUMS, ...SEP_SUMS].map(k => [k, 0]))
    rows.filter(r => r._ticked).forEach(r => [...SUMS, ...SEP_SUMS].forEach(k => { t[k] += r[k] || 0 }))
    return t
  }, [rows])
  // the files: per SRC RDC its MAIN BDC and, for Separate BDC MAJ_CATs, its SEPARATE BDC
  const bySrc = useMemo(() => {
    const m = {}
    const add = (p, part, get) => {
      const key = `${p.src_rdc}|${part}`
      const g = m[key] || (m[key] = { _key: key, src_rdc: p.src_rdc, part, stores: 0, ...Object.fromEntries(SUMS.map(k => [k, 0])) })
      SUMS.forEach(k => { g[k] += get(k) })
      if (get('lines') > 0) g.stores += 1
    }
    ;(check?.pairs || []).filter(p => tickedSet.has(p.st_cd)).forEach(p => {
      add(p, 'MAIN', k => (p[k] || 0) - (p[`sep_${k}`] || 0))
      if (SEP_SUMS.some(k => p[k] > 0)) add(p, 'SEPARATE', k => p[`sep_${k}`] || 0)
    })
    return Object.values(m).filter(g => SUMS.some(k => g[k] > 0))
      .sort((a, b) => a.src_rdc.localeCompare(b.src_rdc) || a.part.localeCompare(b.part))
  }, [check, tickedSet])
  const okWithLines = rows.filter(r => r._ticked && r.lines > 0).length
  const vals = check?.values || { src_rdc: [], maj_cat: [] }
  const busy = check?.busy || ''

  // access: export-open — the ZIP is the BDC this user just generated; the download API
  // itself needs Generate BDC (RUN), the same right that made it (BDC_ZIP in pend_alc.py).
  const download = async (jobId, name) => {
    const dl = await pendAlcAPI.asyncJobDownload(jobId)
    const url = URL.createObjectURL(new Blob([dl.data], { type: 'application/zip' }))
    const a = document.createElement('a')
    a.href = url; a.download = name || `ARS_BDC_${atype}_${bdcDate.replace(/-/g, '')}.zip`
    document.body.appendChild(a); a.click(); a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const generate = async () => {
    if (!check || !okWithLines) return
    const files = bySrc.filter(s => s.lines > 0)
    const sepFiles = files.filter(f => f.part === 'SEPARATE')
    const skipped = rows.filter(r => r.status !== 'OK').map(r => r.st_cd)
    const left = rows.filter(r => r.status === 'OK' && !r._ticked).length
    const ticked = rows.filter(r => r._ticked)
    const going = ticked.filter(r => r.lines > 0)          // ticked stores that have lines to send
    const planned = going.filter(r => r.schedule === 'PLANNED').length
    const notes = [
      `${going.length} store(s) with lines: ${planned} planned, ${going.length - planned} adhoc`,
      ...(left ? [`${left} listed store(s) unticked — left out of this BDC`] : []),
      ...(srcRdc.length ? [`SRC RDC only: ${srcRdc.join(', ')}`] : []),
      ...(majCat.length ? [majMode === 'OUT' ? `MAJ_CAT left out for every store: ${majCat.join(', ')}` : `MAJ_CAT only: ${majCat.join(', ')}`] : []),
      ...(sepFiles.length ? [`${sepFiles.length} separate BDC(s) — ${n0(tot.sep_units)} units of the liquid / damage-prone MAJ_CATs (BDC Hold › Separate BDC), each its own BDC NO and file`] : []),
      ...(tot.held_units ? [`${n0(tot.held_units)} units held by BDC Hold rules — not sent`] : []),
      ...(skipped.length ? [`${skipped.length} store(s) skipped (not listed in the store master) — no BDC for them`] : []),
    ]
    // in-page dialog (the browser's confirm box is not shown everywhere, e.g. the app's own browser)
    if (!await confirmDialog({
      title: `Generate ${atype} BDC dated ${fmtDate(bdcDate, { fallback: bdcDate })} (${weekdayOf(bdcDate)})?`,
      subtitle: `${n0(tot.lines)} lines · ${n0(tot.units)} units · ${files.length} file(s)`,
      body: (
        <table className="text-[11px] w-full border border-gray-200">
          <thead><tr className="bg-gray-50 text-gray-600">
            <th className="px-2 py-1 text-left">SRC RDC (file)</th><th className="px-2 py-1 text-left">BDC</th><th className="px-2 py-1 text-right">STORES</th>
            <th className="px-2 py-1 text-right">LINES</th><th className="px-2 py-1 text-right">UNITS</th>
          </tr></thead>
          <tbody>
            {files.map(f => (
              <tr key={f._key} className="border-t border-gray-100">
                <td className="px-2 py-1 font-mono font-bold">{f.src_rdc}</td><td className="px-2 py-1">{partBadge(f.part)}</td>
                <td className="px-2 py-1 text-right">{n0(f.stores)}</td>
                <td className="px-2 py-1 text-right">{n0(f.lines)}</td><td className="px-2 py-1 text-right">{n0(f.units)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ),
      bullets: notes,
      footnote: 'The lines stay in an open BDC until their DO comes — undo from Operations Log.',
      confirmLabel: `Generate ${atype} BDC`,
    })) return
    setRunning(true); setResult(null); setRunErr(''); setJob(null)
    try {
      // the ticked stores; the skipped ones go along so the result lists them with their reason
      const sendStores = [...ticked.map(r => r.st_cd), ...skipped]
      const start = await pendAlcAPI.bdcGenerateStart({ stores: sendStores, alloc_type: atype, bdc_date: bdcDate,
        src_rdc: srcRdc, ...majBody })
      const jobId = start.data?.job_id
      if (!jobId) throw new Error('The server gave no job id')
      setJob({ id: jobId, status: 'pending', progress: 'queued' })
      const final = await new Promise((resolve, reject) => {
        let errs = 0
        const timer = setInterval(async () => {
          try {
            const s = await pendAlcAPI.asyncJobStatus(jobId)
            errs = 0
            const j = s.data?.data
            if (!j) return
            setJob({ id: jobId, status: j.status, progress: j.progress })
            if (j.status === 'completed') { clearInterval(timer); resolve(j) }
            else if (j.status === 'failed') { clearInterval(timer); reject(new Error(j.error || 'Generate BDC failed')) }
          } catch (err) {
            if (++errs >= POLL_ERROR_TOLERANCE) { clearInterval(timer); reject(err) }
          }
        }, 2000)
      })
      const res = { ...(final.result || {}), job_id: jobId }
      setResult(res)
      await download(jobId, res.zip_name)
      toast.success(`${atype} BDC ready — ${res.file_count || res.rdc_count || 0} file(s)${res.separate_count ? ` (${res.separate_count} separate)` : ''}, ${(res.row_count || 0).toLocaleString('en-IN')} lines`)
      runCheck()
    } catch (e) {
      const m = e.response?.data?.detail || e.message || 'Generate BDC failed'
      setRunErr(m); toast.error(m.length > 160 ? m.slice(0, 160) + '…' : m)
      runCheck()
    } finally {
      setRunning(false)
    }
  }

  // ── table ───────────────────────────────────────────────────────────────
  const TILE = {
    ok: r => r.status === 'OK',
    skip: r => r.status !== 'OK',
    planned: r => r.schedule === 'PLANNED',
    adhoc: r => r.schedule === 'ADHOC',
    ticked: r => r._ticked,
    unticked: r => r.status === 'OK' && !r._ticked,
    lines: r => r.lines > 0,
    nolines: r => r.status === 'OK' && !r.lines,
  }
  const stats = useMemo(() => ({ all: rows.length,
    ...Object.fromEntries(Object.entries(TILE).map(([k, f]) => [k, rows.filter(f).length])) }),
  [rows])   // eslint-disable-line react-hooks/exhaustive-deps
  const shownRows = useMemo(() => (cardFilter && TILE[cardFilter] ? rows.filter(TILE[cardFilter]) : rows),
    [rows, cardFilter])   // eslint-disable-line react-hooks/exhaustive-deps

  const columns = useMemo(() => [
    { key: '_sel', label: 'TICK', nofilter: true, noexport: true,
      tip: 'Ticked = the store is in this BDC; untick to leave it out. The box in the header ticks / unticks every listed store shown. SKIP stores cannot be ticked.',
      head: <TickAll shownRef={shownRef} unticked={unticked} setUnticked={setUnticked} disabled={running} />,
      render: r => <input type="checkbox" checked={r._ticked} disabled={r.status !== 'OK' || running}
        onChange={() => toggleTick(r.st_cd)} aria-label={`Put ${r.st_cd} in this BDC`}
        title={r.status !== 'OK' ? 'Skipped — not listed, cannot get a BDC' : r._ticked ? 'In this BDC — untick to leave it out' : 'Left out — tick to put it in'}
        className="accent-indigo-600 disabled:opacity-30" /> },
    { key: 'st_cd', label: 'ST_CD', tip: 'The store (receiving store in the file) — click to see its article lines (send / held / in open BDC)',
      render: r => <button onClick={() => setOpenStore({ row: r, status: '' })} title={`Open ${r.st_cd}'s article lines`}
        className="font-mono font-bold text-indigo-700 hover:underline">{r.st_cd}</button> },
    { key: 'st_nm', label: 'STORE NAME', tip: 'Store name in the store master', value: r => r.st_nm || '' },
    { key: 'schedule', label: 'SCHEDULE', tip: `PLANNED = ticked for ${weekdayOf(bdcDate)} in BDC Schedule (Active)\nADHOC = added by hand for this BDC — not scheduled for ${weekdayOf(bdcDate)}`,
      render: r => (r.schedule === 'PLANNED'
        ? <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-indigo-50 text-indigo-700">PLANNED</span>
        : <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-amber-50 text-amber-700">ADHOC</span>) },
    { key: 'rdc', label: 'RDC', tip: "The store's own warehouse (store master)", value: r => r.rdc || '' },
    { key: 'hub', label: 'HUB', tip: 'Hub (store master)', value: r => r.hub || '' },
    { key: 'listing', label: isFaCons(atype) ? 'ACTIVE' : 'LISTING',
      tip: isFaCons(atype) ? 'ACTIVE on the FA & CONS Store Master — only 1 gets a FA / CONS BDC' : 'LISTING in the store master — only 1 gets a BDC',
      value: r => (r.listing == null ? '' : String(r.listing)) },
    { key: 'status', label: 'CHECK', tip: isFaCons(atype)
        ? 'OK = ACTIVE 1 on the FA & CONS Store Master, gets a BDC\nSKIP = set 0 or not on the FA & CONS Store Master — no BDC for it'
        : 'OK = listed (LISTING = 1 in VW_MASTER_STORE), gets a BDC\nSKIP = not listed or not in the store master — no BDC for it',
      render: r => (r.status === 'OK'
        ? <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-green-50 text-green-700">OK</span>
        : <span className="px-1.5 py-0.5 rounded text-[9px] font-bold bg-red-50 text-red-700">SKIP</span>) },
    { key: 'src_rdcs', label: 'SRC RDC', tip: 'Dispatch warehouse(s) its lines go out from — one BDC file each', value: r => (r.src_rdcs || []).join(', ') },
    { key: 'lines', label: 'LINES', align: 'right', tip: `${atype} lines this BDC takes for the store\n= store × article with open pending, no open BDC, not held\nClick to see them`,
      render: r => figLink(r, 'lines', 'SEND', 'the lines this BDC sends') },
    { key: 'units', label: 'UNITS', align: 'right', tip: `${atype} units this BDC takes for the store (sum of open pending)` },
    { key: 'sep_units', label: 'SEPARATE', align: 'right', tip: 'Of the units: the ones that go in the separate BDC (MAJ_CAT on BDC Hold › Separate BDC — liquid / damage-prone)\nClick to see the lines',
      render: r => figLink(r, 'sep_units', 'SEPARATE', 'the lines going in the separate BDC') },
    { key: 'held_units', label: 'HELD', align: 'right', tip: 'Units a dispatch control holds back (article hold / division delete / store × MAJ_CAT) — not sent\nClick to see the held lines and why',
      render: r => figLink(r, 'held_units', 'HELD', 'the held lines and why') },
    { key: 'open_bdc_units', label: 'IN OPEN BDC', align: 'right', tip: 'Units already in an open BDC waiting for DO — not sent again\nClick to see the lines and their BDC NO',
      render: r => figLink(r, 'open_bdc_units', 'IN OPEN BDC', 'the lines in an open BDC') },
    { key: '_rm', label: 'REMOVE', nofilter: true, noexport: true, tip: 'Take the store off this BDC list',
      render: r => <button onClick={() => removeOne(r.st_cd)} disabled={running} aria-label={`Remove ${r.st_cd} from the list`}
        className="text-gray-400 hover:text-red-600 disabled:opacity-30"><X size={12} /></button> },
    { key: 'reason', label: 'WHY SKIPPED / HELD', wrap: true, value: whyText,
      tip: 'SKIP: why the store gets no BDC (LISTING not 1 / not in the store master)\nHELD: units a dispatch control keeps back — the rule and what it matched: division delete (DIV), store × MAJ_CAT (MAJ_CAT), article hold (GEN_ART / CLR)\nIN OPEN BDC: units already sent, waiting for DO\nClick the store or the HELD figure to see the lines',
      render: r => {
        const t = whyText(r)
        if (!t) return ''
        return <span className={r.status !== 'OK' ? 'text-red-700' : r.held_units ? 'text-amber-800' : 'text-gray-600'}>{t}</span>
      } },
  // rows / filters / search / tile are deps so the TICK header box is drawn again when the shown rows change
  ], [atype, running, unticked, bdcDate, shownRows, filters, search])   // eslint-disable-line react-hooks/exhaustive-deps

  // the rows the table shows (tile + column filters + search) — what the TICK header box ticks
  const tableRows = useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    const cols = columns.filter(c => !c.nofilter)
    let out = shownRows.filter(r => cols.every(c => passColumn(filters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, cols.map(c => val(c, r))))
    return out
  }, [shownRows, columns, filters, search])
  shownRef.current = tableRows

  const totals = (shown) => ({
    _sel: `${shown.filter(r => r._ticked).length}`,
    st_cd: `${shown.length}`,
    lines: shown.reduce((s, r) => s + (r.lines || 0), 0),
    units: shown.reduce((s, r) => s + (r.units || 0), 0),
    sep_units: shown.reduce((s, r) => s + (r.sep_units || 0), 0),
    held_units: shown.reduce((s, r) => s + (r.held_units || 0), 0),
    open_bdc_units: shown.reduce((s, r) => s + (r.open_bdc_units || 0), 0),
  })

  const srcCols = [
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse = the file\'s VENDOR; one BDC file (and BDC NO) each',
      render: r => <span className="font-mono font-bold">{r.src_rdc}</span> },
    { key: 'part', label: 'BDC', tip: 'MAIN = the SRC RDC\'s BDC\nSEPARATE = a second BDC NO and file for its Separate BDC MAJ_CATs (liquid / damage-prone, BDC Hold › Separate BDC)',
      render: r => partBadge(r.part) },
    { key: 'stores', label: 'STORES', align: 'right', tip: 'Stores with lines from this warehouse' },
    { key: 'lines', label: 'LINES', align: 'right', tip: 'Lines in the file' },
    { key: 'units', label: 'UNITS', align: 'right', tip: 'Units in the file' },
    { key: 'held_units', label: 'HELD', align: 'right', tip: 'Held by a dispatch control — not sent' },
    { key: 'open_bdc_units', label: 'IN OPEN BDC', align: 'right', tip: 'Already in an open BDC — not sent again' },
  ]

  // until the first check answers, the tiles say '…' (not 0 — that reads as "nothing to send")
  const firstCheck = !check && !checkErr && stores.length > 0
  const tile = (k, label, sub, tone, tip) => (
    <Kpi key={k} label={label} value={firstCheck ? '…' : (stats[k] ?? 0).toLocaleString('en-IN')} sub={sub} tone={tone} tip={tip}
      active={cardFilter === k} onClick={stats[k] || cardFilter === k ? () => setCardFilter(p => (p === k ? '' : k)) : undefined} />
  )
  const wd = weekdayOf(bdcDate)
  const btn = 'inline-flex items-center gap-1 px-3 py-1 rounded border border-gray-200 bg-white text-gray-600 font-bold text-[10px] hover:border-indigo-300 disabled:opacity-50'

  return (
    <div className="p-4 space-y-3 text-[11px] text-gray-800 bg-gray-50 min-h-screen">
      {/* Header */}
      <div className="flex items-center gap-2.5 flex-wrap">
        <FileDown size={16} className="text-indigo-600" />
        <div>
          <div className="text-[13px] font-extrabold">Generate BDC</div>
          <div className="text-[10px] text-gray-400">
            Open pending → SAP BDC files, one per dispatch warehouse (SRC RDC) · liquid / damage-prone MAJ_CATs in a separate BDC · FRESH, GRT, FA and CONS apart · any date · stores checked against the store master (FA / CONS: the FA & CONS Store Master)
          </div>
        </div>
        <div className="flex-1" />
        <Link to="/pend-alc/schedule" className={btn}><CalendarDays size={11} /> BDC Schedule</Link>
        <Link to="/pend-alc/open-bdc" className={btn}>Open BDC Report</Link>
        <Link to="/pend-alc/bdc-hold?tab=SEPARATE_BDC" className={btn} title="The MAJ_CATs that go in a separate BDC (BDC Hold › Separate BDC)">Separate BDC list</Link>
        <button onClick={runCheck} disabled={checking || running} className={btn}>
          <RefreshCw size={11} className={checking ? 'animate-spin' : ''} /> Refresh
        </button>
      </div>

      {/* Settings */}
      <div className="bg-white border border-gray-200 rounded-lg p-3 flex flex-wrap gap-4 items-end">
        <div>
          <div className="text-[9px] font-bold text-gray-500 tracking-wide mb-1">BDC TYPE</div>
          <div className="inline-flex rounded border border-gray-200 overflow-hidden" role="group" aria-label="BDC type">
            {Object.entries(TYPES).map(([k, t]) => (
              <button key={k} onClick={() => setAtype(k)} disabled={running} title={t.tip} aria-pressed={atype === k}
                className={`px-4 py-1 text-[11px] font-bold ${atype === k ? 'bg-indigo-600 text-white' : 'bg-white text-gray-600 hover:bg-indigo-50'}`}>
                {t.label}
              </button>
            ))}
          </div>
        </div>
        <div>
          <label htmlFor="bdc-date" className="block text-[9px] font-bold text-gray-500 tracking-wide mb-1">BDC DATE</label>
          <div className="flex items-center gap-2">
            <input id="bdc-date" type="date" value={bdcDate} disabled={running}
              onChange={e => e.target.value && setBdcDate(e.target.value)}
              className="text-[11px] px-2 py-1 border border-gray-200 rounded" />
            <span className={`px-2 py-0.5 rounded text-[10px] font-bold ${wd === 'Sunday' ? 'bg-amber-50 text-amber-700' : 'bg-indigo-50 text-indigo-700'}`}>{wd}</span>
          </div>
        </div>
        <MultiPick id="bdc-src" label="SRC RDC (optional)" value={srcRdc} onChange={setSrcRdc} disabled={running}
          options={vals.src_rdc} width="min-w-[200px]" loading={!check && !checkErr}
          tip={`Only lines from the ticked dispatch warehouse(s) — none ticked = all. Search, tick one or several.\nChoices = warehouses with ${atype} pending to send for the listed stores on the list (every store when the list is empty), after the MAJ_CAT pick`} />
        <MultiPick id="bdc-mc" label="MAJ_CAT (optional)" value={majCat} onChange={setMajCat} disabled={running} alignRight
          mode={majMode} onMode={setMajMode}
          options={vals.maj_cat} width="min-w-[260px]" loading={!check && !checkErr}
          tip={`Only these: only the ticked MAJ_CAT(s). Leave out these: every MAJ_CAT except the ticked ones, for every store (this BDC only — a lasting hold is set on BDC Hold). None ticked = all.\nChoices = MAJ_CATs with ${atype} pending to send for the listed stores on the list (every store when the list is empty), after the SRC RDC pick`} />
        <div className="flex-1" />
        <div className="text-[10px] text-gray-500 max-w-md">
          The file prints the BDC DATE in <b>BDC DATE</b>{atype !== 'GRT' ? <> and <b>Picking Date</b></> : null}; each SRC RDC gets its own <b>BDC NO</b>,
          and a second one for its <b>separate BDC</b> (liquid / damage-prone MAJ_CATs).
        </div>
      </div>

      {/* Store list */}
      <div className="bg-white border border-gray-200 rounded-lg p-3 space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <div className="text-[11px] font-extrabold">STORES ({stores.length})</div>
          <span className="text-[10px] text-gray-500">
            {listFrom === 'schedule'
              ? (schedInfo?.n ? `From the BDC Schedule for ${schedInfo.weekday} — add or remove stores below`
                : `No stores are scheduled for ${schedInfo?.weekday || wd}${wd === 'Sunday' ? ' (the schedule has no Sunday)' : ''} — put the store list below`)
              : 'Your own list (a new date keeps it)'}
          </span>
          <div className="flex-1" />
          <button onClick={() => loadSchedule(bdcDate)} disabled={running} className={btn}
            title={`Replace the list with the stores ticked for ${wd} in BDC Schedule (Active only)`}>
            <CalendarDays size={11} /> Scheduled for {wd}{schedInfo ? ` (${schedInfo.n})` : ''}
          </button>
          {stats.skip > 0 && (
            <button onClick={removeSkipped} disabled={running} className={btn} title="Take every SKIP store off the list">
              <Minus size={11} /> Remove skipped ({stats.skip})
            </button>
          )}
          <button onClick={clearList} disabled={running || !stores.length} className={btn}><Trash2 size={11} /> Clear list</button>
        </div>
        <div className="flex flex-wrap gap-2 items-start">
          <textarea value={typed} onChange={e => setTyped(e.target.value)} disabled={running} rows={2}
            aria-label="Store codes to add or remove"
            placeholder="Type or paste store codes — comma, space or one per line (e.g. HB06, HB08, HL11)"
            className="flex-1 min-w-[280px] text-[11px] px-2 py-1 border border-gray-200 rounded font-mono" />
          <button onClick={addTyped} disabled={running || !typed.trim()}
            className="inline-flex items-center gap-1 px-3 py-1 rounded bg-indigo-600 text-white font-bold text-[10px] disabled:opacity-50">
            <Plus size={11} /> Add stores
          </button>
          <button onClick={removeTyped} disabled={running || !typed.trim()} className={btn}>
            <Minus size={11} /> Remove these
          </button>
        </div>
      </div>

      {busy && (
        <div className="flex items-start gap-2 p-2 rounded border border-amber-300 bg-amber-50 text-amber-800">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> <div>{busy}</div>
        </div>
      )}
      {checkErr && (
        <div className="flex items-start gap-2 p-2 rounded border border-red-300 bg-red-50 text-red-800">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> <div>{checkErr}</div>
        </div>
      )}
      {stats.skip > 0 && (
        <div className="flex items-start gap-2 p-2 rounded border border-red-200 bg-red-50 text-red-800">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
          <div><b>{stats.skip} store(s) are skipped</b> — {isFaCons(atype) ? 'set 0 or not on the FA & CONS Store Master' : 'not listed (LISTING other than 1) or not in the store master'}. No BDC is made for them:{' '}
            <span className="font-mono">{rows.filter(r => r.status !== 'OK').slice(0, 30).map(r => r.st_cd).join(', ')}{stats.skip > 30 ? ' …' : ''}</span>
          </div>
        </div>
      )}

      {/* Tiles */}
      <div className="flex flex-wrap gap-2">
        <Kpi label="STORES" value={(firstCheck ? stores.length : stats.all).toLocaleString('en-IN')}
          sub={firstCheck ? 'checking the stores…' : cardFilter ? 'click to show all' : 'on the list'}
          active={!cardFilter} onClick={() => setCardFilter('')} tip="Every store on the list" />
        {tile('planned', 'PLANNED', `scheduled for ${wd}`, 'text-indigo-700', `Ticked for ${wd} in BDC Schedule (Active)`)}
        {tile('adhoc', 'ADHOC', 'added by hand', 'text-amber-700', `Added for this BDC — not scheduled for ${wd}`)}
        {isFaCons(atype)
          ? tile('ok', 'ACTIVE', 'can get a BDC', 'text-green-700', 'ACTIVE 1 on the FA & CONS Store Master')
          : tile('ok', 'LISTED', 'can get a BDC', 'text-green-700', 'LISTING = 1 in the store master (VW_MASTER_STORE)')}
        {tile('skip', 'SKIPPED', 'no BDC', 'text-red-700', isFaCons(atype) ? 'Set 0, or not on the FA & CONS Store Master' : 'LISTING other than 1, or not in the store master')}
        {tile('ticked', 'TICKED', 'in this BDC', 'text-indigo-700', 'Listed stores ticked in the table — the BDC is made for these')}
        {tile('unticked', 'UNTICKED', 'left out', 'text-gray-500', 'Listed stores unticked in the table — left out of this BDC')}
        {tile('lines', `WITH ${atype} PENDING`, 'lines to send', 'text-indigo-700', `Stores with ${atype} lines to send (ticked or not)`)}
        {tile('nolines', 'NOTHING TO SEND', 'listed, no lines', 'text-gray-500', `Listed stores with no open ${atype} pending to send (none, all held, or all in an open BDC)`)}
        <Kpi label="LINES" value={firstCheck ? '…' : <Fig v={tot.lines || 0} />} sub={`${atype}, ticked stores`} tip="Lines this BDC takes (ticked stores only)" />
        <Kpi label="UNITS" value={firstCheck ? '…' : <Fig v={tot.units || 0} />} sub={`held ${n0(tot.held_units)} · in open BDC ${n0(tot.open_bdc_units)}`}
          tip="Units this BDC takes (ticked stores); held = dispatch control, in open BDC = waiting for DO (not sent again)" />
        <Kpi label="SEPARATE BDC" value={firstCheck ? '…' : <Fig v={tot.sep_units || 0} />} tone="text-fuchsia-700"
          sub={`${n0(tot.sep_lines)} lines · ${bySrc.filter(f => f.part === 'SEPARATE' && f.lines > 0).length} file(s)`}
          tip="Of the units: liquid / damage-prone MAJ_CATs (BDC Hold › Separate BDC) — they go in a BDC of their own per SRC RDC" />
      </div>

      {/* Per SRC RDC = the files */}
      {bySrc.length > 0 && (
        <div className="bg-white border border-gray-200 rounded-lg p-2">
          <div className="text-[10px] font-bold text-gray-500 mb-1">FILES — ONE PER SRC RDC (dispatch warehouse), + ONE SEPARATE FOR ITS LIQUID / DAMAGE-PRONE MAJ_CATS · ticked stores</div>
          <GhTable id="by_src" displayFrom="stores" prefsPrefix={PREFS} exportPage={PAGE} slim csvName={`BDC_${atype}_by_SRC_RDC`}
            rows={bySrc} columns={srcCols} rowKey={r => r._key} maxHeight="22vh"
            totals={shown => ({ stores: shown.reduce((s, r) => s + r.stores, 0),
              lines: shown.reduce((s, r) => s + r.lines, 0), units: shown.reduce((s, r) => s + r.units, 0),
              held_units: shown.reduce((s, r) => s + r.held_units, 0), open_bdc_units: shown.reduce((s, r) => s + r.open_bdc_units, 0) })} />
        </div>
      )}

      {openStore && (
        <StoreLinesWindow store={openStore.row} status={openStore.status} atype={atype}
          srcRdc={srcRdc} majCat={majCat} majBody={majBody} onClose={() => setOpenStore(null)} />
      )}

      {/* Stores table */}
      {!stores.length ? (
        <div className="bg-white border border-gray-200 rounded-lg p-8 text-center text-gray-400">
          No stores on the list — load the scheduled stores or type / paste store codes above.
        </div>
      ) : (
        <GhTable id="stores" prefsPrefix={PREFS} exportPage={PAGE} csvName={`BDC_${atype}_stores_${bdcDate}`}
          rows={shownRows} columns={columns} rowKey={r => r._key} stickyFirst wrapHeader
          filters={filters} onFilters={setFilters} search={search} onSearch={setSearch} totals={totals}
          defaultHidden={['hub']} maxHeight="52vh"
          rowClass={r => (r.status !== 'OK' ? 'bg-red-50/60' : !r.lines ? 'text-gray-400' : '')}
          emptyText={checking ? 'Checking the stores…' : 'No stores match these filters'}
          toolbar={cardFilter ? (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-indigo-50 text-indigo-700 text-[10px] font-bold">
              Tile: {cardFilter.toUpperCase()} <X size={10} className="cursor-pointer" onClick={() => setCardFilter('')} aria-label="Clear the tile filter" />
            </span>
          ) : null} />
      )}

      {/* Generate */}
      <div className="bg-white border border-gray-200 rounded-lg p-3 flex flex-wrap items-center gap-3">
        <button onClick={generate}
          disabled={!canRun || running || checking || !!busy || !okWithLines}
          title={!canRun ? "Needs the 'Generate BDC' right on Generate BDC (Settings → Roles)"
            : busy ? busy : !okWithLines ? `No ticked store has ${atype} pending to send` : undefined}
          className="inline-flex items-center gap-1.5 px-4 py-1.5 rounded bg-indigo-600 text-white font-bold text-[11px] disabled:opacity-50">
          <FileDown size={13} className={running ? 'animate-pulse' : ''} />
          {running ? 'Generating…' : firstCheck ? 'Checking the stores…' : `Generate ${atype} BDC — ${okWithLines} ticked store(s) with lines, ${n0(tot.lines)} lines`}
        </button>
        {running && job && (
          <span className="text-[10px] text-amber-700 font-bold">Running — {job.progress || job.status}…</span>
        )}
        <div className="flex-1" />
        <span className="text-[10px] text-gray-400">One Generate BDC runs at a time; a run is saved fully or not at all. Undo from Operations Log.</span>
      </div>

      {runErr && (
        <div className="flex items-start gap-2 p-2 rounded border border-red-300 bg-red-50 text-red-800">
          <AlertTriangle size={13} className="mt-0.5 shrink-0" /> <div><b>No BDC made.</b> {runErr}</div>
        </div>
      )}

      {result && (
        <div className="bg-green-50 border border-green-300 rounded-lg p-3 space-y-2">
          <div className="flex items-center gap-2">
            <CheckCircle2 size={14} className="text-green-700" />
            <div className="font-extrabold text-green-800">
              {result.alloc_type} BDC dated {result.file_date} — {result.file_count || result.rdc_count} file(s){result.separate_count ? ` (${result.separate_count} separate)` : ''}, {(result.row_count || 0).toLocaleString('en-IN')} lines,{' '}
              {(result.total_qty || 0).toLocaleString('en-IN')} units, {result.stores_used} store(s)
            </div>
            <div className="flex-1" />
            <button onClick={() => download(result.job_id, result.zip_name).catch(e => toast.error(e.response?.data?.detail || 'Download failed'))}
              className={btn}><Download size={11} /> Download again</button>
            {/* BDC Check (2026-11-30): these BDCs against SAP ZSTODO5's rules before the upload */}
            {(result.files || []).some(f => f.bdc_no) && (
              <Link to={`/pend-alc/bdc-check?bdc=${encodeURIComponent([...new Set((result.files || []).map(f => f.bdc_no).filter(Boolean))].join(','))}&run=1`}
                className={btn} title="Check these BDCs against SAP ZSTODO5's upload rules (store / article master, MAP, listing, pick-bin stock) before you upload them">
                Check these BDCs
              </Link>
            )}
          </div>
          <table className="text-[11px] border border-green-200 bg-white">
            <thead><tr className="bg-green-100 text-green-900">
              <th className="px-2 py-1 text-left">SRC RDC</th><th className="px-2 py-1 text-left">BDC</th><th className="px-2 py-1 text-left">BDC NO</th>
              <th className="px-2 py-1 text-right">LINES</th><th className="px-2 py-1 text-right">FILE ROWS</th>
              <th className="px-2 py-1 text-right">UNITS</th><th className="px-2 py-1 text-left">FILE</th>
              <th className="px-2 py-1 text-left">SEPARATE MAJ_CATS</th>
            </tr></thead>
            <tbody>
              {(result.files || []).map(f => (
                <tr key={f.file} className="border-t border-green-100">
                  <td className="px-2 py-1 font-mono font-bold">{f.src_rdc}</td>
                  <td className="px-2 py-1">{partBadge(f.part || 'MAIN')}</td>
                  <td className="px-2 py-1 font-mono">{f.bdc_no}</td>
                  <td className="px-2 py-1 text-right"><Fig v={f.lines} /></td>
                  <td className="px-2 py-1 text-right"><Fig v={f.rows} /></td>
                  <td className="px-2 py-1 text-right"><Fig v={f.units} /></td>
                  <td className="px-2 py-1 font-mono text-gray-500">{f.file}</td>
                  <td className="px-2 py-1 text-gray-600">{(f.maj_cats || []).join(', ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {result.alloc_type === 'GRT' && result.grt_no_bin_lines > 0 && (
            <div className="text-amber-800">{result.grt_no_bin_lines.toLocaleString('en-IN')} GRT file row(s) have no bin (BIN blank) — those lines did not come from a BIN2BIN session.</div>
          )}
          {(result.skipped_stores || []).length > 0 && (
            <div>
              <div className="font-bold text-red-700">{result.skipped_stores.length} store(s) skipped — no BDC made for them:</div>
              <table className="text-[11px] border border-red-200 bg-white mt-1">
                <thead><tr className="bg-red-50 text-red-800"><th className="px-2 py-1 text-left">ST_CD</th><th className="px-2 py-1 text-left">WHY</th></tr></thead>
                <tbody>
                  {result.skipped_stores.map(s => (
                    <tr key={s.st_cd} className="border-t border-red-100">
                      <td className="px-2 py-1 font-mono font-bold">{s.st_cd}</td><td className="px-2 py-1">{s.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
