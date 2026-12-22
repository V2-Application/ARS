/**
 * FA & CONS › MBQ Master — store × ref article MBQ (upload → approval), its store stock / DC pool / fill rate,
 * the per-row change history and the Change Review audit. Every table is the shared GhTable (Table Standard —
 * the same table everywhere in FA & CONS, user 2026-11-20): search, cascading column filters, sort, Columns,
 * Display, TOTAL row, Export. The stream / type buttons and the review tiles count the rows the column filters
 * and the search leave (5.7); a count opens its rows (7.7); every hover card is a table and a 0 has none (7.3).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { Upload, Download, FileDown, RefreshCw, Ban, X, Search } from 'lucide-react'
import toast from 'react-hot-toast'
import { faConsAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { FcModal, FcHeader, Segmented, LoadError, errText } from '@/components/facons/FcUi'
import { C } from '@/theme/colors'
import { fmtDateTime as istDateTime, todayIst } from '@/utils/istTime'
import { GhTable, Kpi, Fig, saveBlob } from '@/components/reports/GhTable'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'
import { passColumn, filterActive, matchGlobal, countChoices, exportCsv } from '@/components/facons/ColumnFilter'
import MbqRequestsPanel from '@/components/facons/MbqRequestsPanel'

const PAGE = 'PAGE_FA_MBQ_MASTER'
const PREFS = 'faConsMbq.table.'
const FILTERS = [
  { key: 'ALL', label: 'All' },
  { key: 'FA', label: 'FA' },
  { key: 'CONS', label: 'CONS' },
]
const TYPE_FILTERS = [
  { key: 'ALL', label: 'All types' },
  { key: 'CENTRAL', label: 'Central' },
  { key: 'LOCAL', label: 'Local' },
]

const NO_EXPORT = "Needs the 'Export' permission on MBQ Master (Settings → Roles)"
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
function fmtDate(iso) {
  if (!iso) return '—'
  const m = String(iso).slice(0, 10).match(/^(\d{4})-(\d{2})-(\d{2})$/)
  return m ? `${m[3]}-${MONTHS[+m[2] - 1]}-${m[1]}` : iso
}
const fmtDateTime = iso => istDateTime(iso, { seconds: false })

// ── shared cells ────────────────────────────────────────────────────────────
// INACTIVE = an MBQ made 0 and hidden (it is never deleted, user 2026-11-30); REACTIVATE = saved / uploaded again
const ACT_COLOR = { CREATE: C.green, UPDATE: C.amber, DELETE: C.red, INACTIVE: C.red, REACTIVATE: C.green, APPROVE: C.primary, REMARK: C.blue, UNCHANGED: C.textMuted, ERROR: C.red }
const ACT_LABEL = { CREATE: 'Created', UPDATE: 'Changed', DELETE: 'Deleted (old)', INACTIVE: 'Inactivated', REACTIVATE: 'Reactivated', APPROVE: 'Approved' }
const actCell = a => <b style={{ color: ACT_COLOR[a] || C.textSub }}>{a}</b>
const mq = v => (v == null || v === '' ? '—' : <Fig v={v} />)          // an MBQ figure, '—' when there is none
const fillColor = v => v == null ? C.textMuted : v >= 100 ? C.green : v >= 60 ? C.amber : C.red
const sumOf = (rows, keys) => Object.fromEntries(keys.map(k => [k, rows.reduce((n, r) => n + (+r[k] || 0), 0)]))
const at0 = e => { const b = e.currentTarget.getBoundingClientRect(); return { x: b.left, y: b.bottom, top: b.top } }

// a figure that opens its breakdown as a table on hover (Table Standard 7.3); 0 = plain, no hover
function HoverFig({ v, title, head, rows, foot }) {
  const [at, setAt] = useState(null)
  if (!v || !rows?.length) return <Fig v={v || 0} />
  return (
    <span className="cursor-help underline decoration-dotted underline-offset-2" onMouseEnter={e => setAt(at0(e))} onMouseLeave={() => setAt(null)}>
      <Fig v={v} />
      {at && <FloatCard at={at} width={260}><HoverTable title={title} head={head} rows={rows} foot={foot} align={['left', 'right']} /></FloatCard>}
    </span>
  )
}

// a cell whose detail opens as a table on hover; no card = plain text
function HoverCell({ card, children, width = 300 }) {
  const [at, setAt] = useState(null)
  if (!card) return children
  return (
    <span className="cursor-help underline decoration-dotted underline-offset-2" onMouseEnter={e => setAt(at0(e))} onMouseLeave={() => setAt(null)}>
      {children}
      {at && <FloatCard at={at} width={width}>{card}</FloatCard>}
    </span>
  )
}

// a remark that changed shows the new one (amber) with old / new on hover
function remarkCell(oldR, newR) {
  if ((oldR || '') === (newR || '')) return newR || '—'
  return (
    <HoverCell card={<HoverTable title="Remark (old → new)" rows={[['Old', oldR || '(blank)'], ['New', newR || '(blank)']]} />}>
      <span style={{ color: C.amber, fontWeight: 600 }}>{newR || '(cleared)'}</span>
    </HoverCell>
  )
}

// the change-history count of a row: click opens the full history, hover previews the last events (a table)
function HistBadge({ r, cache, onOpen }) {
  const key = `${r.st_cd}|${r.ref_art}`
  const [at, setAt] = useState(null)
  const [events, setEvents] = useState(null)
  const enter = (e) => {
    setAt(at0(e))
    if (cache.current[key]) { setEvents(cache.current[key]); return }
    setEvents(null)
    faConsAPI.mbqHistory(r.st_cd, r.ref_art)
      .then(({ data }) => { cache.current[key] = data.data?.items || []; setEvents(cache.current[key]) })
      .catch(() => setEvents('error'))                  // said in the card, not cached: the next hover tries again
  }
  const ev = Array.isArray(events) ? events : []
  return (
    <span onMouseEnter={enter} onMouseLeave={() => setAt(null)}>
      <button onClick={() => { setAt(null); onOpen() }} aria-label={`Change history of ${r.st_cd} / ${r.ref_art}`}
        style={{ background: C.primaryLt, color: C.primary, border: 'none', borderRadius: 999, minWidth: 22, height: 18, fontSize: 11, fontWeight: 700, cursor: 'pointer', padding: '0 6px', lineHeight: '18px' }}>
        {r.hist_count}
      </button>
      {at && (
        <FloatCard at={at} width={360}>
          <HoverTable title={`Change history · ${r.st_cd} / ${r.ref_art}`} head={['When', 'Action', 'MBQ old → new', 'By']} align={['left', 'left', 'right', 'left']}
            rows={ev.slice(0, 6).map(e => [fmtDateTime(e.changed_at), actCell(e.action),
              e.old_mbq !== e.new_mbq ? `${e.old_mbq ?? '—'} → ${e.new_mbq ?? '—'}` : (e.new_mbq ?? '—'), e.changed_by || '—'])}
            note={events === null ? 'Loading…' : events === 'error' ? 'The history could not be loaded — move away and back to try again.'
              : !ev.length ? 'No change events.' : ev.length > 6 ? `+${ev.length - 6} more — click to open` : 'Click to open the full history'} />
        </FloatCard>
      )}
    </span>
  )
}

// ── MBQ Master table ────────────────────────────────────────────────────────
// Remarks & Approved-By are intentionally NOT table columns — they are tracked as events and shown in the
// per-row Change History (the count badge).
const num = (key, label, extra) => ({ key, label, align: 'right', ...extra })
const MBQ_COLS = [
  { key: 'st_cd', label: 'STORE', cls: 'font-mono' },
  { key: 'site_name', label: 'STORE NAME' },
  { key: 'rdc', label: 'RDC' },
  { key: 'hub', label: 'HUB' },
  { key: 'op_dt', label: 'OP DATE', value: r => (r.op_dt ? fmtDate(r.op_dt) : ''), sortValue: r => r.op_dt, render: r => fmtDate(r.op_dt) },
  { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' },
  { key: 'ref_art_desc', label: 'REF ART DESC' },
  { key: 'div', label: 'DIV' },
  { key: 'sub_div', label: 'SUB_DIV' },
  { key: 'maj_cat', label: 'MAJ_CAT' },
  { key: 'sz', label: 'SZ' },
  num('mbq_q', 'MBQ_Q', {
    tip: 'MBQ 0 = send nothing to this store for this ref; all of its stock counts as EXCESS',
    render: r => (+r.mbq_q === 0
      ? <span><Fig v={0} /> <span className="text-[9px] font-semibold text-amber-700 bg-amber-50 border border-amber-200 rounded px-1">send nothing</span></span>
      : <Fig v={r.mbq_q} />),
  }),
  num('stock', 'STORE STK', {
    tip: 'Stock in the active store SLOCs — hover for the SLOC-wise breakup',
    render: r => (
      <b style={r.stock ? undefined : { color: C.textMuted }}>
        <HoverFig v={r.stock} title={`${r.st_cd} / ${r.ref_art} · SLOC-wise stock`} head={['SLOC', 'Qty']}
          rows={Object.entries(r.sloc || {}).map(([k, q]) => [<span key={k} className="font-mono">{k}</span>, <Fig key={`q${k}`} v={q} />])}
          foot={[['Total', <Fig key="t" v={r.stock} />],
            ...(r.fill_rate_pct != null ? [['Fill %', <span key="f" style={{ color: fillColor(r.fill_rate_pct) }}>{r.fill_rate_pct}%</span>]] : [])]} />
      </b>
    ),
  }),
  num('dc_stock', 'DC POOL'),
  num('balance', 'BALANCE', { tip: 'MBQ − store stock, when the store has less than the MBQ' }),
  // user 2026-12-01: "add excess qty column based on mbq" — the store stock above the MBQ (MBQ 0 = all of it)
  num('excess', 'EXCESS', {
    tip: 'Store stock − MBQ, when the store has more than the MBQ (MBQ 0 = all of its stock). Open pending is not counted.',
    render: r => (+r.excess > 0 ? <b style={{ color: C.amber }}><Fig v={r.excess} /></b> : <Fig v={0} />),
  }),
  num('fill_rate_pct', 'FILL %', {
    render: r => (r.fill_rate_pct == null ? <span style={{ color: C.textMuted }}>—</span>
      : <b style={{ color: fillColor(r.fill_rate_pct) }}>{r.fill_rate_pct}%</b>),
  }),
]
const valOf = (c, r) => (c.value ? c.value(r) : r[c.key])
const typeOf = r => r.source_type || 'CENTRAL'

// ── Change history (one store × ref) ────────────────────────────────────────
const HIST_COLS = [
  { key: 'changed_at', label: 'WHEN (IST)', value: r => fmtDateTime(r.changed_at), sortValue: r => r.changed_at },
  { key: 'action', label: 'ACTION', render: r => actCell(r.action) },
  { key: 'mbq', label: 'MBQ', align: 'right', value: r => r.new_mbq,
    render: r => (r.old_mbq !== r.new_mbq ? <><span style={{ color: C.textMuted }}>{mq(r.old_mbq)}</span> → <b>{mq(r.new_mbq)}</b></> : mq(r.new_mbq)) },
  { key: 'remarks', label: 'REMARK', wrap: true, value: r => r.new_remarks, render: r => remarkCell(r.old_remarks, r.new_remarks) },
  { key: 'changed_by', label: 'BY', cls: 'font-semibold' },
  { key: 'source', label: 'SOURCE' },
]

function HistoryModal({ row, onClose }) {
  const [events, setEvents] = useState(null)
  const [err, setErr] = useState(null)
  const load = () => {
    setErr(null); setEvents(null)
    faConsAPI.mbqHistory(row.st_cd, row.ref_art).then(({ data }) => setEvents(data.data?.items || [])).catch(e => { setErr(errText(e)); setEvents([]) })
  }
  useEffect(load, [row])   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <FcModal width={760} onClose={onClose} bodyClass="p-4 space-y-2"
      title={<>Change history · <span className="font-mono">{row.st_cd}</span> / <span className="font-mono">{row.ref_art}</span></>}>
      {err !== null && <LoadError what="The change history" why={err} onRetry={load} />}
      <GhTable id="history" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="mbq" slim rows={events || []} columns={HIST_COLS} rowKey={r => r.id}
        maxHeight="60vh" csvName={`facons_mbq_${row.st_cd}_${row.ref_art}_history`}
        emptyText={events === null ? 'Loading…' : err !== null ? 'Not loaded' : 'No change events recorded.'} />
    </FcModal>
  )
}

// ── Upload preview ──────────────────────────────────────────────────────────
const PREVIEW_COLS = [
  { key: 'row', label: 'ROW', align: 'right', render: r => <span style={{ color: C.textMuted }}>{r.row}</span> },
  { key: 'st_cd', label: 'STORE', cls: 'font-mono' },
  { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono', render: r => (
    <>{r.ref_art}{r.dup && <span style={{ marginLeft: 6, fontSize: 9, fontWeight: 700, color: C.amber, border: `1px solid ${C.amberBd}`, background: C.card, borderRadius: 4, padding: '0 4px' }}>DUP</span>}</>) },
  { key: 'stream', label: 'STREAM' },
  { key: 'action', label: 'ACTION', render: r => actCell(r.action) },
  { key: 'old_mbq', label: 'OLD MBQ', align: 'right', render: r => <span style={{ color: C.textMuted }}>{mq(r.old_mbq)}</span> },
  { key: 'new_mbq', label: 'NEW MBQ', align: 'right', render: r => (r.zero
    ? <span><b>0</b> <span className="text-[9px] font-semibold text-amber-700">send nothing</span></span> : <b>{mq(r.new_mbq)}</b>) },
  { key: 'error', label: 'PROBLEM', wrap: true, render: r => <span style={{ color: C.red }}>{r.error || ''}</span> },
]

// ── Change Review ───────────────────────────────────────────────────────────
// On-demand audit of MBQ changes for a single date or a date range. Reads
// ARS_FACONS_MBQ_HIST (read-only) via /fa-cons/mbq/change-review.

// IST calendar date (not toISOString, which is UTC and is a day behind 00:00–05:30 IST).
function daysAgo(n) { return todayIst(Date.now() - n * 86400000) }

// the tiles' figures over the events the column filters and the search leave (same sums as the server's)
function summarize(items) {
  const k = a => items.filter(r => r.action === a).length
  return {
    total: items.length, created: k('CREATE'), updated: k('UPDATE'), deleted: k('DELETE'), approved: k('APPROVE'),
    inactivated: k('INACTIVE'), reactivated: k('REACTIVATE'),
    stores: new Set(items.map(r => r.st_cd)).size, ref_arts: new Set(items.map(r => r.ref_art)).size,
    net_delta: items.reduce((n, r) => n + ((+r.new_mbq || 0) - (+r.old_mbq || 0)), 0),
  }
}

function ChangeReviewPanel() {
  const can = useAuthStore(s => s.can)
  const canExport = can('PAGE_FA_MBQ_MASTER', 'EXPORT')
  const [dateMode, setDateMode] = useState('range')     // 'date' | 'range'
  const [from, setFrom] = useState(daysAgo(7))
  const [to, setTo] = useState(daysAgo(0))
  const [onDate, setOnDate] = useState(daysAgo(0))
  const [stream, setStream] = useState('')
  const [sessionId, setSessionId] = useState('')       // selected upload batch (session-wise review)
  const [sessions, setSessions] = useState([])
  const [cardFilter, setCardFilter] = useState(null)   // client-side action filter set by clicking a summary card
  const [rf, setRf] = useState({})                     // the table's column filters (page-held: the tiles count with them)
  const [rq, setRq] = useState('')                     // the table's search
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(false)
  const [ran, setRan] = useState(false)

  // server query params. A selected `session_id` scopes to one upload batch (and the
  // backend ignores the date window). `action` is applied CLIENT-side via cardFilter so
  // the summary cards always show full counts; export mirrors the visible card filter.
  const baseParams = (over = {}) => {
    const sid = over.session_id !== undefined ? over.session_id : sessionId
    const strm = over.stream !== undefined ? over.stream : stream
    const p = {}
    if (strm) p.stream = strm
    if (sid) { p.session_id = sid; return p }
    const df = dateMode === 'date' ? onDate : from
    const dt = dateMode === 'date' ? onDate : to
    if (df) p.date_from = df
    if (dt) p.date_to = dt
    return p
  }
  const run = async (over = {}) => {
    setLoading(true)
    try {
      const { data: res } = await faConsAPI.mbqChangeReview(baseParams(over))
      setData(res.data); setRan(true)
    } catch (e) { toast.error(e.response?.data?.detail || 'Change review failed') }
    finally { setLoading(false) }
  }
  const [sessErr, setSessErr] = useState(null)         // the upload list failed: said next to its box
  const loadSessions = async () => {
    try { const { data: res } = await faConsAPI.mbqSessions({ limit: 50 }); setSessions(res.data?.items || []); setSessErr(null) }
    catch (e) { setSessErr(errText(e) || 'error') }
  }
  const onExport = async () => {
    try { saveBlob(await faConsAPI.mbqChangeReviewExport({ ...baseParams(), ...(cardFilter ? { action: cardFilter } : {}) }), 'mbq_change_review.xlsx') }
    catch { toast.error('Export failed') }
  }
  useEffect(() => { run(); loadSessions() /* initial */ /* eslint-disable-next-line */ }, [])

  const selectSession = (v) => { setSessionId(v); setCardFilter(null); setRq(''); setRf({}); run({ session_id: v }) }
  const selRef = useRef(selectSession)
  selRef.current = selectSession                       // the Session cell calls the current one (fresh stream / dates)
  // Refresh = reload latest data AND show ALL changes (drop session + stream + card + search + column filters)
  const refresh = () => { setSessionId(''); setCardFilter(null); setRq(''); setRf({}); setStream(''); loadSessions(); run({ stream: '', session_id: '' }) }
  // Clear filters = drop the active view filters instantly
  const clearFilters = () => { setSessionId(''); setCardFilter(null); setRq(''); setRf({}); setStream(''); run({ stream: '', session_id: '' }) }
  const colFiltered = Object.values(rf).some(filterActive)
  const anyFilter = !!cardFilter || !!rq.trim() || colFiltered || !!stream || !!sessionId

  const sessLabel = (s) => {
    const dt = fmtDateTime(s.created_at)
    const chg = (s.n_created || 0) + (s.n_updated || 0)
    const who = s.created_by ? ` · ${s.created_by}` : ''
    const why = s.reason ? ` · ${s.reason.length > 28 ? s.reason.slice(0, 28) + '…' : s.reason}` : ''
    return `#${s.id} · ${dt}${who}${why} (${chg}Δ)`
  }

  const applyPreset = (kind) => {
    if (kind === 'today') { setDateMode('date'); setOnDate(daysAgo(0)) }
    else if (kind === 'yday') { setDateMode('date'); setOnDate(daysAgo(1)) }
    else if (kind === '7') { setDateMode('range'); setFrom(daysAgo(7)); setTo(daysAgo(0)) }
    else if (kind === '30') { setDateMode('range'); setFrom(daysAgo(30)); setTo(daysAgo(0)) }
  }

  const columns = useMemo(() => [
    { key: 'changed_at', label: 'WHEN (IST)', value: r => fmtDateTime(r.changed_at), sortValue: r => r.changed_at },
    { key: 'st_cd', label: 'STORE', cls: 'font-mono' },
    { key: 'ref_art', label: 'REF ARTICLE', cls: 'font-mono' },
    { key: 'stream', label: 'STREAM' },
    { key: 'action', label: 'ACTION', render: r => actCell(r.action) },
    { key: 'mbq', label: 'MBQ (OLD → NEW)', align: 'right', value: r => r.new_mbq, render: r => (
      (r.action === 'UPDATE' || r.action === 'INACTIVE' || r.action === 'REACTIVATE') && r.old_mbq !== r.new_mbq
        ? <><span style={{ color: C.textMuted }}>{mq(r.old_mbq)}</span> → <b>{mq(r.new_mbq)}</b></>
        : r.action === 'DELETE' ? <span style={{ color: C.textMuted }}>{mq(r.old_mbq)} → —</span>
          : <b>{mq(r.new_mbq)}</b>) },
    { key: 'remarks', label: 'REMARKS (OLD → NEW)', wrap: true, value: r => r.new_remarks, render: r => remarkCell(r.old_remarks, r.new_remarks) },
    { key: 'reason', label: 'REASON', wrap: true },
    { key: 'changed_by', label: 'BY', cls: 'font-semibold' },
    { key: 'source', label: 'SOURCE' },
    { key: 'session_id', label: 'SESSION', render: r => (r.session_id
      ? <button onClick={() => selRef.current(String(r.session_id))} title="Review only this upload session"
          style={{ background: 'none', border: 'none', cursor: 'pointer', color: C.primary, fontWeight: 700, fontFamily: 'monospace', padding: 0 }}>#{r.session_id}</button>
      : '—') },
  ], [])

  const items = useMemo(() => data?.items || [], [data])
  const shownRows = useMemo(() => (cardFilter ? items.filter(r => r.action === cardFilter) : items), [items, cardFilter])
  // tiles (5.7): the events the column filters and the search leave; none on = the server's full counts
  const narrowed = colFiltered || !!rq.trim()
  const others = useMemo(() => {
    if (!narrowed) return items
    const on = columns.filter(c => filterActive(rf[c.key]))
    return items.filter(r => on.every(c => passColumn(rf[c.key], valOf(c, r))) && (!rq.trim() || matchGlobal(rq, columns.map(c => valOf(c, r)))))
  }, [items, columns, rf, rq, narrowed])
  const s = data?.summary || {}
  const T = narrowed ? summarize(others) : s
  const net = T.net_delta ?? 0
  // click a card: the action cards toggle a client-side action filter; the others
  // (Total / Stores / Ref articles / Net Δ) clear it → "show all".
  const onCard = (act) => setCardFilter(cur => (act && cur === act) ? null : (act || null))
  // [label, value, tone, actionKey|null] — actionKey drives the client-side filter
  const tiles = [['Total events', T.total ?? 0, 'text-gray-900', null], ['Created', T.created ?? 0, 'text-green-700', 'CREATE'],
    ['Changed', T.updated ?? 0, 'text-amber-600', 'UPDATE'], ['Inactivated', T.inactivated ?? 0, 'text-red-600', 'INACTIVE'],
    ...(T.reactivated || cardFilter === 'REACTIVATE' ? [['Reactivated', T.reactivated ?? 0, 'text-green-700', 'REACTIVATE']] : []),
    ...(T.deleted || cardFilter === 'DELETE' ? [['Deleted (old)', T.deleted ?? 0, 'text-red-600', 'DELETE']] : []),
    ...(T.approved || cardFilter === 'APPROVE' ? [['Approved', T.approved ?? 0, 'text-primary-700', 'APPROVE']] : []),
    ['Stores', T.stores ?? 0, 'text-blue-700', null], ['Ref articles', T.ref_arts ?? 0, 'text-blue-700', null]]
  const lbl = { fontSize: 10, fontWeight: 700, color: C.textMuted, textTransform: 'uppercase', letterSpacing: '.03em' }

  return (
    <>
      <div className="card" style={{ padding: 12 }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 12 }}>
          <div>
            <div style={lbl}>Mode</div>
            <Segmented className="mt-1" value={dateMode} onChange={setDateMode}
              options={[{ key: 'date', label: 'On date' }, { key: 'range', label: 'Date range' }]} />
          </div>
          {dateMode === 'date' ? (
            <div><div style={lbl}>Date</div><input type="date" value={onDate} onChange={e => setOnDate(e.target.value)} className="input !py-1 !text-[11px] mt-1" /></div>
          ) : (
            <>
              <div><div style={lbl}>From</div><input type="date" value={from} onChange={e => setFrom(e.target.value)} className="input !py-1 !text-[11px] mt-1" /></div>
              <div><div style={lbl}>To</div><input type="date" value={to} onChange={e => setTo(e.target.value)} className="input !py-1 !text-[11px] mt-1" /></div>
            </>
          )}
          <div>
            <div style={lbl}>Stream</div>
            <select value={stream} onChange={e => setStream(e.target.value)} className="input !py-1 !text-[11px] mt-1">
              <option value="">All</option><option value="FA">FA</option><option value="CONS">CONS</option>
            </select>
          </div>
          <div>
            <div style={lbl}>Upload session</div>
            <select value={sessionId} onChange={e => selectSession(e.target.value)} className="input !py-1 !text-[11px] mt-1" style={{ maxWidth: 300 }} title="Review the changes made by one upload batch">
              <option value="">All uploads (by date)</option>
              {sessions.map(s => <option key={s.id} value={s.id}>{sessLabel(s)}</option>)}
            </select>
            {sessErr !== null && <div className="text-[10px] text-amber-800 mt-0.5">The upload list could not be loaded · <button onClick={loadSessions} className="font-semibold text-primary-700 hover:underline">Try again</button></div>}
          </div>
          <button onClick={() => run()} className="btn-primary btn-sm flex items-center gap-1.5"><Search size={14} /> Run review</button>
          <button onClick={refresh} title="Reload latest data and show all changes" className="btn-secondary btn-sm flex items-center gap-1.5"><RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh</button>
          <button onClick={onExport} disabled={!shownRows.length || !canExport} title={canExport ? undefined : NO_EXPORT}
            className="btn-secondary btn-sm flex items-center gap-1.5"><FileDown size={14} /> Export</button>
          <div className="flex items-center gap-1 ml-auto">
            {[['today', 'Today'], ['yday', 'Yesterday'], ['7', '7 days'], ['30', '30 days']].map(([k, t]) => (
              <button key={k} onClick={() => applyPreset(k)} className="btn-secondary btn-sm !py-1 !px-2 !text-[10px]">{t}</button>
            ))}
          </div>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {tiles.map(([k, v, tone, act]) => {
          const active = !!act && cardFilter === act
          return (
            <Kpi key={k} label={`${k}${active ? ' ▾' : ''}`} value={<Fig v={v} />} tone={tone} active={active}
              tip={act ? `Show only ${k.toLowerCase()}${active ? ' (click to clear)' : ''}` : 'Show all changes'}
              sub={k === 'Total events' && narrowed ? `left by the filters${s.capped ? ` (of the first ${s.shown})` : ''}` : undefined}
              onClick={act ? (v || active ? () => onCard(act) : undefined) : () => onCard(null)} />
          )
        })}
        <Kpi label="Net MBQ Δ" value={<>{net > 0 ? '+' : ''}<Fig v={net} /></>} tone={net >= 0 ? 'text-green-700' : 'text-red-600'}
          tip="Show all changes" onClick={() => onCard(null)} />
      </div>

      {anyFilter && (
        <div className="flex flex-wrap items-center gap-2">
          {cardFilter && (
            <span className="inline-flex items-center gap-1 text-[11px] font-semibold" style={{ padding: '2px 8px', borderRadius: 999, background: C.primaryLt, color: C.primary }}>
              {ACT_LABEL[cardFilter] || cardFilter}
              <button onClick={() => setCardFilter(null)} aria-label="Show every action" style={{ background: 'none', border: 'none', cursor: 'pointer', display: 'inline-flex' }}><X size={11} color={C.primary} /></button>
            </span>
          )}
          <button onClick={clearFilters} className="btn-secondary btn-sm flex items-center gap-1.5"><X size={13} /> Clear filters</button>
        </div>
      )}

      <GhTable id="review" prefsPrefix={PREFS} exportPage={PAGE} rows={shownRows} columns={columns} rowKey={r => r.id}
        csvName="facons_mbq_change_review" filters={rf} onFilters={setRf} search={rq} onSearch={setRq} stickyFirst
        defaultSort={{ key: 'changed_at', dir: 'desc' }}
        toolbar={s.capped ? <span className="text-[11px] text-amber-700">capped at {s.shown} events — narrow the dates or pick a session</span> : null}
        emptyText={loading ? 'Loading…' : ran ? 'No MBQ changes in this period.' : 'Choose a date or range and Run review.'} />
    </>
  )
}

export default function FaConsMbqMasterPage() {
  const can = useAuthStore(s => s.can)
  const canUpload = can('PAGE_FA_MBQ_MASTER', 'UPLOAD')
  const canDelete = can('PAGE_FA_MBQ_MASTER', 'DELETE')
  const canExport = can('PAGE_FA_MBQ_MASTER', 'EXPORT')
  const [mode, setMode] = useState('mbq')              // 'mbq' | 'review'
  const [filter, setFilter] = useState('ALL')
  const [typeFilter, setTypeFilter] = useState('ALL')   // source_type: ALL | CENTRAL | LOCAL
  const [rows, setRows] = useState([])
  const [summary, setSummary] = useState(null)
  const [loading, setLoading] = useState(false)
  const [filters, setFilters] = useState({})           // the table's column filters (page-held: the buttons count with them)
  const [search, setSearch] = useState('')             // the table's search
  const [histRow, setHistRow] = useState(null)
  const [preview, setPreview] = useState(null)         // { file, data, message } upload confirm
  const [reqKey, setReqKey] = useState(0)              // reload the upload-requests panel
  const [uploadReason, setUploadReason] = useState('') // batch change reason (stamped on events)
  const [committing, setCommitting] = useState(false)
  const [delRow, setDelRow] = useState(null)           // MBQ row pending delete (needs a reason)
  const [delReason, setDelReason] = useState('')
  const [deleting, setDeleting] = useState(false)
  const fileRef = useRef()
  const histCache = useRef({})                          // { 'st_cd|ref_art': events[] } — hover previews

  // every row once (FA + CONS); the stream buttons filter on the page — a stream click no longer reads the
  // server again (2026-12-01 review follow-up)
  const [loadErr, setLoadErr] = useState(null)
  const load = async () => {
    setLoading(true)
    try {
      const { data } = await faConsAPI.listMbq()
      histCache.current = {}
      setRows(data.data?.items || []); setSummary(data.data?.summary || null); setLoadErr(null)
    } catch (e) { setLoadErr(errText(e) || 'error'); toast.error(errText(e) || 'Failed to load MBQ master') }
    finally { setLoading(false) }
  }
  useEffect(() => { load() /* eslint-disable-next-line */ }, [])

  // Step 1: dry-run preview — NO write. Opens a confirm dialog.
  const onUpload = async (e) => {
    const file = e.target.files?.[0]; if (!file) return
    const fd = new FormData(); fd.append('file', file)
    try {
      const { data } = await faConsAPI.uploadMbq(fd, { dryRun: true })
      setUploadReason('')
      setPreview({ file, data: data.data, message: data.message })
    } catch (e) { toast.error(e.response?.data?.detail || 'Upload preview failed') }
    finally { if (fileRef.current) fileRef.current.value = '' }
  }
  // Step 2: commit the reviewed file (dry_run=false).
  const onConfirmUpload = async () => {
    if (!preview) return
    if (!uploadReason.trim()) { toast.error('Reason for this change is mandatory'); return }
    setCommitting(true)
    const fd = new FormData(); fd.append('file', preview.file)
    try {
      const { data } = await faConsAPI.uploadMbq(fd, { dryRun: false, reason: uploadReason.trim() || undefined })
      toast[data.success ? 'success' : 'error'](data.message || 'Sent for approval')
      if (data.data?.errors?.length) data.data.errors.slice(0, 5).forEach(x => toast.error(x))
      setPreview(null); setReqKey(k => k + 1)
      if (data.data?.direct) load()      // an admin's own upload is written at once (no request)
    } catch (e) { toast.error(e.response?.data?.detail || 'Upload failed') }
    finally { setCommitting(false) }
  }
  const onTemplate = async () => { try { saveBlob(await faConsAPI.templateMbq(), 'facons_mbq_template.xlsx') } catch { toast.error('Template failed') } }
  const onExport = async () => { try { saveBlob(await faConsAPI.exportMbq(filter === 'ALL' ? undefined : filter), 'facons_mbq.xlsx') } catch { toast.error('Export failed') } }
  // an MBQ row is never deleted: it is made inactive — MBQ_Q 0, off this page, kept in the history (user 2026-11-30)
  const onDelete = (r) => { setDelReason(''); setDelRow(r) }   // open confirm modal (reason mandatory)
  const onConfirmDelete = async () => {
    if (!delRow) return
    if (!delReason.trim()) { toast.error('A reason is mandatory'); return }
    setDeleting(true)
    try {
      const res = await faConsAPI.removeMbq(delRow.id, delReason.trim())
      toast.success(res?.data?.message || 'Made inactive'); setDelRow(null); load()
    } catch (e) { toast.error(e.response?.data?.detail || 'Inactivate failed') }
    finally { setDeleting(false) }
  }

  const columns = useMemo(() => [...MBQ_COLS, {
    key: 'act', label: '', nofilter: true, noexport: true, render: r => (
      <span className="inline-flex items-center gap-2">
        {r.hist_count > 0 && <HistBadge r={r} cache={histCache} onOpen={() => setHistRow(r)} />}
        {canDelete && <button title="Inactivate (MBQ_Q 0, history kept)" aria-label={`Inactivate MBQ ${r.st_cd} / ${r.ref_art}`} onClick={() => onDelete(r)}
          style={{ background: 'none', border: 'none', cursor: 'pointer', display: 'inline-flex' }}><Ban size={13} color={C.textMuted} /></button>}
      </span>) }], [canDelete])   // eslint-disable-line react-hooks/exhaustive-deps

  // the buttons count the rows the table's column filters and search leave (Table Standard 5.7), each
  // without its own choice: streams over the chosen type, types over the chosen stream
  const others = useMemo(() => {
    const on = MBQ_COLS.filter(c => filterActive(filters[c.key]))
    return rows.filter(r => on.every(c => passColumn(filters[c.key], valOf(c, r)))
      && (!search.trim() || matchGlobal(search, MBQ_COLS.map(c => valOf(c, r)))))
  }, [rows, filters, search])
  const inStream = r => filter === 'ALL' || r.stream === filter
  const inType = r => typeFilter === 'ALL' || typeOf(r) === typeFilter
  const typeCounts = useMemo(() => {
    const pool = others.filter(inStream)
    const m = countChoices(pool, typeOf)
    m.set('ALL', pool.length)
    return m
  }, [others, filter])   // eslint-disable-line react-hooks/exhaustive-deps
  const streamCounts = useMemo(() => {
    const pool = others.filter(inType)
    const m = countChoices(pool, r => r.stream)
    m.set('ALL', pool.length)
    return m
  }, [others, typeFilter])   // eslint-disable-line react-hooks/exhaustive-deps
  // tiles that open their rows (Table Standard 7.7): rows with stock above the MBQ, rows with MBQ 0 — counted over
  // the rows the stream / type buttons, column filters and search leave (5.7)
  const [tile, setTile] = useState(null)
  const TILE = { excess: r => +r.excess > 0, zero: r => +r.mbq_q === 0 }
  const tileBase = useMemo(() => others.filter(r => inStream(r) && inType(r)), [others, filter, typeFilter])   // eslint-disable-line react-hooks/exhaustive-deps
  const excessRows = tileBase.filter(TILE.excess)
  const zeroRows = tileBase.filter(TILE.zero)
  const typeRows = useMemo(() => rows.filter(r => inStream(r) && inType(r) && (!tile || TILE[tile](r))), [rows, filter, typeFilter, tile])   // eslint-disable-line react-hooks/exhaustive-deps
  const totals = shown => sumOf(shown, ['mbq_q', 'stock', 'dc_stock', 'balance', 'excess'])

  // the upload preview's rows: problem rows first
  const previewRows = useMemo(() => [...(preview?.data?.details || [])].map((x, i) => ({ ...x, _i: i }))
    .sort((a, b) => (a.action === 'ERROR' ? 0 : 1) - (b.action === 'ERROR' ? 0 : 1)), [preview])

  const bs = summary?.by_stream || {}
  const tiles = [['Rows', summary?.rows ?? 0], ['Fixed Assets (FA)', bs.FA ?? 0],
    ['Consumables (CONS)', bs.CONS ?? 0], ['Total MBQ', Math.round(summary?.total_mbq ?? 0)],
    ['Inactive (hidden)', summary?.inactive ?? 0]]   // MBQ_Q 0 rows kept for the history; not on this page

  return (
    <div className="p-4 space-y-4">
      <FcHeader title="MBQ Master"
        right={<Segmented big tone="dark" value={mode} onChange={setMode}
          options={[{ key: 'mbq', label: 'MBQ Master' }, { key: 'review', label: 'Change Review' }]} />}>
        {mode === 'mbq'
          ? <>Upload one sheet (<b>ST_CD · REF_ART · MBQ_Q</b>) — upsert; rows auto-segregate FA (DIV=FA) / CONS (DIV=CO); a store code is 4 characters. A row is never deleted — <Ban size={10} className="inline" /> makes it inactive (MBQ_Q 0, off this page, history kept); uploading it again makes it active. Stock &amp; fill-rate use the active store SLOCs — hover the Stock cell for the SLOC breakup. <b>EXCESS</b> = store stock above the MBQ; <b>MBQ 0</b> = send nothing, all of that store’s stock is excess (to send a ref again, upload its MBQ). Click a header to sort; filter any column.</>
          : <>On-demand audit of MBQ changes for a single date or a date range — created, changed, inactivated and reactivated MBQ rows with old → new values.</>}
      </FcHeader>

      {mode === 'review' && <ChangeReviewPanel />}

      {mode === 'mbq' && <>
      <MbqRequestsPanel refreshKey={reqKey} onApplied={() => load()} />
      <div className="flex flex-wrap gap-2">
        {tiles.map(([k, v]) => <Kpi key={k} label={k} value={<Fig v={v} />} />)}
        <Kpi label={`Excess${tile === 'excess' ? ' ▾' : ''}`} value={<Fig v={excessRows.reduce((n, r) => n + (+r.excess || 0), 0)} />}
          tone="text-amber-700" active={tile === 'excess'} sub={`${excessRows.length.toLocaleString('en-IN')} row(s) with stock above MBQ`}
          tip={tile === 'excess' ? 'Showing only these rows — click to show all' : 'Show only the rows with stock above the MBQ'}
          onClick={excessRows.length || tile === 'excess' ? () => setTile(t => (t === 'excess' ? null : 'excess')) : undefined} />
        <Kpi label={`MBQ 0${tile === 'zero' ? ' ▾' : ''}`} value={<Fig v={zeroRows.length} />} active={tile === 'zero'}
          sub="send nothing · stock = excess"
          tip={tile === 'zero' ? 'Showing only these rows — click to show all' : 'Show only the rows with MBQ 0'}
          onClick={zeroRows.length || tile === 'zero' ? () => setTile(t => (t === 'zero' ? null : 'zero')) : undefined} />
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Segmented big className="mr-1" title="Filter by stream" value={filter} onChange={setFilter}
          options={FILTERS.map(f => ({ ...f, count: streamCounts.get(f.key) || 0 }))} />
        <Segmented big tone="dark" className="mr-1" title="Filter by sourcing type" value={typeFilter} onChange={setTypeFilter}
          options={TYPE_FILTERS.map(f => ({ ...f, count: typeCounts.get(f.key) || 0 }))} />
        <button onClick={() => fileRef.current?.click()} disabled={!canUpload}
          title={canUpload ? undefined : "Needs the 'Upload' permission on MBQ Master (Settings → Roles)"}
          className="btn-primary btn-sm flex items-center gap-1.5"><Upload size={14} /> Upload MBQ</button>
        <input ref={fileRef} type="file" accept=".xlsx,.xls" onChange={onUpload} className="hidden" />
        <button onClick={onTemplate} className="btn-secondary btn-sm flex items-center gap-1.5"><Download size={14} /> Template</button>
        <button onClick={() => load()} className="btn-secondary btn-sm flex items-center gap-1.5"><RefreshCw size={14} className={loading ? 'animate-spin' : ''} /> Refresh</button>
      </div>
      {loadErr !== null && <LoadError what="The MBQ rows" why={loadErr === 'error' ? '' : loadErr} onRetry={() => load()} />}

      {/* one Export: the table's Export ▾ — CSV of what is shown, or the server's Excel file with every field */}
      <GhTable id="mbq" prefsPrefix={PREFS} exportPage={PAGE} rows={typeRows} columns={columns} rowKey={r => r.id} csvName="facons_mbq"
        filters={filters} onFilters={setFilters} search={search} onSearch={setSearch} stickyFirst compact totals={totals}
        exportExtra={[{ label: `Excel · every field (${filter === 'ALL' ? 'FA + CONS' : filter})`, onClick: onExport,
          title: 'The server’s Excel file: every MBQ field (remarks, reason, updated …) for the stream picked, not only the shown columns',
          note: 'Excel: every MBQ field from the server, for the stream picked.' }]}
        emptyText={loading ? 'Loading…' : loadErr !== null ? 'Not loaded' : 'No MBQ rows. Upload a sheet with ST_CD · REF_ART · MBQ_Q.'} />
      {!canExport && <div className="text-[10px] text-gray-400">{NO_EXPORT}.</div>}

      {histRow && <HistoryModal row={histRow} onClose={() => setHistRow(null)} />}

      {/* Inactivate confirmation — reason is mandatory (recorded on the INACTIVE event) */}
      {delRow && (
        <FcModal width={440} title="Inactivate MBQ" busy={deleting} onClose={() => setDelRow(null)}
          footer={<div className="flex justify-end gap-2">
            <button onClick={() => setDelRow(null)} disabled={deleting} className="btn-secondary btn-sm">Cancel</button>
            <button onClick={onConfirmDelete} disabled={deleting || !delReason.trim()} className="btn-primary btn-sm"
              style={{ background: C.red, borderColor: C.red }}>{deleting ? 'Saving…' : 'Inactivate'}</button>
          </div>}>
          <div style={{ fontSize: 12, color: C.textSub }}>
            Make MBQ for <b style={{ fontFamily: 'monospace' }}>{delRow.st_cd}</b> / <b style={{ fontFamily: 'monospace' }}>{delRow.ref_art}</b>
            {' '}(<b>{delRow.mbq_q}</b>, {delRow.stream}) inactive? MBQ_Q becomes <b>0</b> and the row leaves this page; it is not deleted —
            its history stays (Change Review). Saving or uploading it again makes it active.
          </div>
          <div>
            <label htmlFor="mbq-inact-reason" style={{ fontSize: 10, fontWeight: 700, color: delReason.trim() ? C.textMuted : C.red, textTransform: 'uppercase', letterSpacing: '.03em' }}>
              Reason <span style={{ color: C.red }}>*</span>
            </label>
            <input id="mbq-inact-reason" autoFocus value={delReason} onChange={e => setDelReason(e.target.value)} disabled={deleting}
              placeholder="e.g. store closed, ref discontinued…" maxLength={500}
              className="input !py-1 !text-[12px]" style={{ width: '100%', marginTop: 3, borderColor: delReason.trim() ? undefined : C.red }} />
          </div>
        </FcModal>
      )}

      {/* Upload confirmation — review before committing (safety) */}
      {preview && (() => {
        const d = preview.data || {}
        const cnt = [['New', d.created, C.green], ['Changed', d.updated, C.amber], ['Unchanged', d.unchanged, C.textMuted],
          ['Skipped', d.skipped, C.textMuted], ['Duplicates', d.duplicates, d.duplicates ? C.amber : C.textMuted],
          ['Errors', d.error_count, C.red], ['FA', d.fa, C.primary], ['CONS', d.cons, C.blue]]
        return (
          <FcModal width={780} busy={committing} onClose={() => setPreview(null)} bodyClass="p-3 space-y-3"
            title={<>Review upload · <span className="font-mono font-normal text-xs">{preview.file?.name}</span></>}
            footer={(() => {
                  const hasChanges = (d.created + d.updated) > 0
                  const needReason = hasChanges && !uploadReason.trim()
                  return (<>
                    <div style={{ marginBottom: 8 }}>
                      <label style={{ fontSize: 10, fontWeight: 700, color: needReason ? C.red : C.textMuted, textTransform: 'uppercase', letterSpacing: '.03em' }}>
                        Reason for this change <span style={{ color: C.red }}>*</span>
                        <span style={{ fontWeight: 400, textTransform: 'none', color: C.textMuted }}> — required; recorded against every changed row for Change Review</span>
                      </label>
                      <input value={uploadReason} onChange={e => setUploadReason(e.target.value)} disabled={committing}
                        placeholder="e.g. Q3 range refresh, HC10 store expansion…"
                        className="input !py-1 !text-[12px]" style={{ width: '100%', marginTop: 3, borderColor: needReason ? C.red : undefined }} maxLength={500} />
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                      <span style={{ fontSize: 11, color: d.duplicates ? C.amber : d.error_count ? C.red : C.textMuted }}>
                        {d.duplicates
                          ? `⚠ ${d.duplicates} duplicate store×ref key(s) in the sheet (${d.dup_rows} extra row(s)) — the last value wins; fix the sheet if unintended.`
                          : d.error_count ? `${d.error_count} row(s) have problems — fix the sheet and upload again`
                          : (d.details || []).some(x => x.zero) ? `${(d.details || []).filter(x => x.zero).length} row(s) set to MBQ 0 — Allocation sends nothing there and their store stock shows as EXCESS. ${d.direct ? 'Written at once (you may approve uploads).' : 'Nothing is written until someone with Approve uploads approves it.'}`
                          : d.direct ? (d.direct_why === 'approver' ? 'You hold Approve uploads: your upload is written at once, no second approval (Admins / Super Admins are told).'
                            : 'You are an admin: your upload is written at once, no approval needed.') : 'Nothing is written until someone with Approve uploads approves it.'}
                      </span>
                      <div style={{ display: 'flex', gap: 8 }}>
                        {canExport && <button onClick={() => exportCsv(`facons_mbq_upload_preview_${(preview.file?.name || 'sheet').replace(/\.[^.]+$/, '')}`,
                          [{ key: 'row', label: 'ROW' }, { key: 'st_cd', label: 'ST_CD' }, { key: 'ref_art', label: 'REF_ART' }, { key: 'stream', label: 'STREAM' },
                            { key: 'action', label: 'ACTION' }, { key: 'old_mbq', label: 'OLD_MBQ' }, { key: 'new_mbq', label: 'NEW_MBQ' }, { key: 'remarks', label: 'REMARKS' }, { key: 'error', label: 'PROBLEM' }],
                          d.details || [], (c, r) => r[c.key] ?? '')} className="btn-secondary btn-sm">Download preview</button>}
                        <button onClick={() => setPreview(null)} disabled={committing} className="btn-secondary btn-sm">Cancel</button>
                        <button onClick={onConfirmUpload} disabled={committing || !hasChanges || needReason || d.error_count > 0}
                          title={needReason ? 'Enter a reason for this change' : d.error_count ? 'Fix the problem rows first' : undefined} className="btn-primary btn-sm">
                          {committing ? (d.direct ? 'Saving…' : 'Sending…')
                            : d.direct ? `Save ${d.created + d.updated} change(s)` : `Send ${d.created + d.updated} change(s) for approval`}
                        </button>
                      </div>
                    </div>
                  </>)
                })()}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {cnt.map(([k, v, col]) => (
                <div key={k} style={{ padding: '6px 12px', borderRadius: 8, border: `1px solid ${C.cardBorder}`, minWidth: 78 }}>
                  <div style={{ fontSize: 9, textTransform: 'uppercase', letterSpacing: '.03em', color: C.textMuted }}>{k}</div>
                  <div style={{ fontSize: 18, fontWeight: 800, color: col }}>{v ?? 0}</div>
                </div>
              ))}
            </div>
            <GhTable id="uploadPreview" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="mbq" slim rows={previewRows} columns={PREVIEW_COLS}
              rowKey={r => r._i} rowClass={r => (r.action === 'ERROR' ? 'bg-red-50' : r.dup ? 'bg-amber-50' : '')} maxHeight="42vh"
              emptyText="No rows in the sheet" />
          </FcModal>
        )
      })()}
      </>}
    </div>
  )
}
