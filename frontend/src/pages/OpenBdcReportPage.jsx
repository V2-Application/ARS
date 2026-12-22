/**
 * OpenBdcReportPage — every BDC line sent to SAP and what came back (ARS_BDC_HISTORY).
 *
 * Default view STATUS = OPEN (sent, waiting for DO). Two shared tables (GhTable):
 *   - BDC NOs: one row per BDC NO — lines, stores, units, DO, what is still open, lines closed by hand,
 *     re-download of the SAP file; a BDC NO click shows its lines below;
 *   - Lines: one row per SRC RDC × store × article in a BDC (capped at 20,000 — CSV has all).
 *
 * Close open BDC (2026-11-27, right PAGE_PEND_OPEN_BDC.CLOSE): tick BDC NOs (all their open lines)
 * and / or lines → checked first (POST /pend-alc/bdc-close dry run: lines, units, BDC NOs, the
 * pending it frees) → remarks → the lines turn CANCELLED (CLOSED PARTIAL where a DO came short).
 * The pending is not touched: the next Generate BDC sends it again with the other lines.
 * Undo from Operations Log (BDC CLOSE).
 */
import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useSearchParams, Link } from 'react-router-dom'
import { pendAlcAPI } from '@/services/api'
import ScopeNote from '@/components/rls/ScopeNote'
import useAuthStore from '@/store/authStore'
import { fmtDateTime, fmtDate, todayIst } from '@/utils/istTime'
import { GhTable, Kpi, Fig } from '@/components/reports/GhTable'
import { passColumn, matchGlobal } from '@/components/facons/ColumnFilter'
import { promptDialog } from '@/components/ui/ConfirmDialog'
import toast from 'react-hot-toast'
import { AlertTriangle, RefreshCw, Download, FileDown, Search, XCircle, X } from 'lucide-react'

const PAGE = 'PAGE_PEND_OPEN_BDC'
const PREFS = 'openBdc.table.'
const LINE_CAP = 20000

const STATUS_OPTIONS = [
  { value: 'OPEN',           label: 'OPEN',           on: 'bg-amber-500 border-amber-500 text-white' },
  { value: 'CLOSED_PARTIAL', label: 'CLOSED PARTIAL', on: 'bg-amber-700 border-amber-700 text-white' },
  { value: 'CONFIRMED',      label: 'CONFIRMED',      on: 'bg-green-600 border-green-600 text-white' },
  { value: 'CANCELLED',      label: 'CANCELLED',      on: 'bg-red-600 border-red-600 text-white' },
  { value: '',               label: 'ALL',            on: 'bg-slate-600 border-slate-600 text-white' },
]
const BADGE = {
  OPEN: 'bg-amber-50 text-amber-700', PARTIAL: 'bg-sky-50 text-sky-700', CLOSED_PARTIAL: 'bg-amber-100 text-amber-800',
  CONFIRMED: 'bg-green-50 text-green-700', CANCELLED: 'bg-red-50 text-red-700', MIXED: 'bg-slate-100 text-slate-600',
}

const n0 = (v) => Number(v || 0).toLocaleString('en-IN', { maximumFractionDigits: 0 })
const fmtDt = (s) => (s ? fmtDateTime(s, { seconds: false, label: false }) : '')
const errText = (e, fb) => e?.response?.data?.detail || e?.message || fb

function Badge({ value }) {
  return <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold whitespace-nowrap ${BADGE[value] || 'bg-slate-100 text-slate-600'}`}>
    {String(value || '—').replace('_', ' ')}</span>
}

function downloadBlob(blob, fname) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url; a.download = fname
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

// header tick box of a table: ticks / unticks every shown row that can be ticked
function TickAll({ shownRef, canTick, keyOf, ticked, setTicked, label }) {
  const shown = (shownRef.current || []).filter(canTick)
  const n = shown.filter(r => ticked.has(keyOf(r))).length
  const all = shown.length > 0 && n === shown.length
  return (
    <input type="checkbox" checked={all} disabled={!shown.length}
      ref={el => { if (el) el.indeterminate = n > 0 && !all }}
      aria-label={`Tick every shown ${label}`}
      title={all ? `Untick the ${shown.length} shown ${label}` : `Tick the ${shown.length} shown ${label} that are still open`}
      onChange={() => setTicked(prev => {
        const next = new Set(prev)
        shown.forEach(r => (all ? next.delete(keyOf(r)) : next.add(keyOf(r))))
        return next
      })}
      onClick={e => e.stopPropagation()} className="accent-red-600" />
  )
}

// the rows a GhTable shows after its column filters + search (what the header tick box ticks)
function useShown(rows, columns, filters, search) {
  return useMemo(() => {
    const val = (c, r) => (c.value ? c.value(r) : r[c.key])
    const cols = columns.filter(c => !c.nofilter)
    let out = rows.filter(r => cols.every(c => passColumn(filters[c.key], val(c, r))))
    if (search.trim()) out = out.filter(r => matchGlobal(search, cols.map(c => val(c, r))))
    return out
  }, [rows, columns, filters, search])
}

function ByBdcTable({ rows }) {
  const cell = 'px-1.5 py-0.5 border-b border-gray-100 text-[10.5px]'
  return (
    <table className="w-full border-collapse">
      <thead><tr className="bg-gray-50 text-[9px] text-gray-500">
        {['BDC NO', 'SRC RDC', 'TYPE', 'MADE', 'DAYS OPEN', 'LINES', 'UNITS', 'STORES'].map((h, i) => (
          <th key={h} className={`${cell} ${i >= 4 ? 'text-right' : 'text-left'}`}>{h}</th>))}
      </tr></thead>
      <tbody>
        {rows.map(b => (
          <tr key={b.allocation_number}>
            <td className={`${cell} font-mono font-bold`}>{b.allocation_number}</td>
            <td className={cell}>{b.src_rdc}</td>
            <td className={cell}>{b.alloc_type}</td>
            <td className={cell}>{fmtDate(b.bdc_date)}</td>
            <td className={`${cell} text-right`}>{b.days_open}</td>
            <td className={`${cell} text-right font-bold`}>{n0(b.lines)}</td>
            <td className={`${cell} text-right`}>{n0(b.units)}</td>
            <td className={`${cell} text-right`}>{n0(b.stores)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export default function OpenBdcReportPage() {
  const can = useAuthStore(s => s.can)
  const canExport = can(PAGE, 'EXPORT')
  const canClose = can(PAGE, 'CLOSE')
  const [sp] = useSearchParams()

  // filters: the draft (inputs) and what was applied (fetched)
  const init = {
    status: sp.get('status') ?? 'OPEN', allocNo: sp.get('allocation_no') || '',
    rdc: sp.get('src_rdc') || sp.get('rdc') || '', stCd: sp.get('st_cd') || '', article: sp.get('article') || '',
    dateFrom: sp.get('from') || '', dateTo: sp.get('to') || '',
  }
  const [draft, setDraft] = useState(init)
  const [applied, setApplied] = useState(init)
  const setD = (k, v) => setDraft(d => ({ ...d, [k]: v }))
  const apply = (patch = {}) => { const next = { ...draft, ...patch }; setDraft(next); setApplied(next) }

  const [rows, setRows] = useState([])
  const [total, setTotal] = useState(0)
  const [bdcs, setBdcs] = useState([])
  const [loading, setLoading] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [redownloading, setRedownloading] = useState({})
  const [busy, setBusy] = useState('')
  const [tickedBdc, setTickedBdc] = useState(() => new Set())
  const [tickedIds, setTickedIds] = useState(() => new Set())
  const [bFilters, setBFilters] = useState({})
  const [bSearch, setBSearch] = useState('')
  const [lFilters, setLFilters] = useState({})
  const [lSearch, setLSearch] = useState('')

  const params = useMemo(() => {
    const p = {}
    if (applied.status)   p.status        = applied.status
    if (applied.allocNo)  p.allocation_no = applied.allocNo.trim()
    if (applied.rdc)      p.rdc           = applied.rdc.trim()
    if (applied.stCd)     p.st_cd         = applied.stCd.trim()
    if (applied.article)  p.article       = applied.article.trim()
    if (applied.dateFrom) p.date_from     = applied.dateFrom
    if (applied.dateTo)   p.date_to       = applied.dateTo
    return p
  }, [applied])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const [rowsResp, bdcResp] = await Promise.all([
        pendAlcAPI.bdcHistory({ ...params, limit: LINE_CAP }),
        pendAlcAPI.bdcHistoryAllocations(params),
      ])
      setRows(rowsResp.data?.data || [])
      setTotal(rowsResp.data?.total ?? (rowsResp.data?.data || []).length)
      setBdcs(bdcResp.data?.data || [])
      setTickedBdc(new Set()); setTickedIds(new Set())
    } catch (e) {
      toast.error(errText(e, 'Failed to load BDC history'))
    } finally { setLoading(false) }
  }, [params])

  useEffect(() => { load() }, [load])

  const stats = useMemo(() => {
    let lines = 0, bdcSum = 0, doSum = 0, shortSum = 0, openLines = 0, openUnits = 0, hand = 0
    for (const a of bdcs) {
      lines += +a.lines || 0; bdcSum += +a.bdc_qty || 0; doSum += +a.do_qty || 0; shortSum += +a.short_qty || 0
      openLines += +a.open_lines || 0; openUnits += +a.open_units || 0; hand += +a.closed_by_hand || 0
    }
    return { lines, bdcSum, doSum, shortSum, openLines, openUnits, hand, bdcCount: bdcs.length }
  }, [bdcs])

  // ── tick + close ─────────────────────────────────────────────────────────
  const bdcShownRef = useRef([])
  const lineShownRef = useRef([])
  const bdcOpen = r => r.open_lines > 0
  const lineOpen = r => r.status === 'OPEN'
  const toggle = (set, k) => set(prev => { const n = new Set(prev); n.has(k) ? n.delete(k) : n.add(k); return n })
  const idsOutside = useMemo(() => rows.filter(r => tickedIds.has(r.id) && !tickedBdc.has(r.allocation_number)).length,
    [rows, tickedIds, tickedBdc])
  const nTicked = tickedBdc.size + idsOutside

  const closeOpen = async () => {
    const body = { allocation_numbers: [...tickedBdc],
      ids: rows.filter(r => tickedIds.has(r.id) && !tickedBdc.has(r.allocation_number)).map(r => r.id) }
    setBusy('check')
    let chk
    try {
      chk = (await pendAlcAPI.bdcClose({ ...body, dry_run: true })).data
    } catch (e) {
      toast.error(errText(e, 'Check failed')); setBusy(''); return
    }
    setBusy('')
    if (!chk?.lines) { toast('Nothing to close: the ticked lines are not open any more (a DO came, or closed already)'); load(); return }
    const remarks = await promptDialog({
      tone: 'danger',
      title: `Close ${n0(chk.lines)} open BDC line${chk.lines === 1 ? '' : 's'}?`,
      subtitle: `${n0(chk.bdc_count)} BDC NO(s) · ${n0(chk.stores)} store(s) · ${n0(chk.units)} units waiting for DO · oldest ${chk.max_days_open} day(s) open`,
      body: <ByBdcTable rows={chk.by_bdc || []} />,
      bullets: [
        'The lines turn CANCELLED (CLOSED PARTIAL where a DO came short) and stop blocking these store × articles.',
        `The pending is not touched: ${n0(chk.pending_units)} units on ${n0(chk.keys_with_pending)} store × article(s) go into the next Generate BDC with the other lines` +
          ((chk.pending_grt_units || chk.pending_fa_units || chk.pending_cons_units)
            ? ` (${[['FRESH', chk.pending_fresh_units], ['GRT', chk.pending_grt_units], ['FA', chk.pending_fa_units], ['CONS', chk.pending_cons_units]]
                .filter(([, v]) => v).map(([k, v]) => `${n0(v)} ${k}`).join(' · ')}).` : '.'),
        ...(chk.keys_without_pending ? [`${n0(chk.keys_without_pending)} line(s) have no pending left — they just close.`] : []),
        'Make sure SAP will not still make a DO for the old BDC NO (cancel it in SAP) — or the store may get the qty twice.',
        'To drop the pending itself, use Adhoc Close.',
      ],
      input: { label: 'Remarks', multiline: true, rows: 2,
               placeholder: 'Why — e.g. SAP gave no DO for these lines of 2627-DH24-005',
               hint: 'Saved on every closed line (CLOSE NOTE) and in the Operations Log' },
      confirmLabel: `Close ${n0(chk.lines)} line${chk.lines === 1 ? '' : 's'}`,
      footnote: 'Undo from Pending Allocation › Operations Log (BDC CLOSE)',
    })
    if (remarks === null) return
    setBusy('close')
    try {
      const { data } = await pendAlcAPI.bdcClose({ ...body, remarks, dry_run: false })
      toast.success(`Closed ${n0(data.closed_lines)} line(s) of ${n0((data.by_bdc || []).length)} BDC NO(s) — ` +
        `${n0(data.pending_units)} units go into the next BDC (Operations Log #${data.op_id})`, { duration: 7000 })
      load()
    } catch (e) {
      toast.error(errText(e, 'Close failed'))
    } finally { setBusy('') }
  }

  // ── export / re-download ─────────────────────────────────────────────────
  const handleExport = async () => {
    setExporting(true)
    try {
      const { data: blob } = await pendAlcAPI.bdcHistoryExport(params)
      downloadBlob(blob, `BDC_HISTORY_${(applied.status || 'ALL').toUpperCase()}_${todayIst().replace(/-/g, '')}.csv`)
      toast.success('CSV downloaded')
    } catch (e) {
      toast.error(errText(e, 'Export failed'))
    } finally { setExporting(false) }
  }
  const handleRedownload = async (alloc) => {
    setRedownloading(prev => ({ ...prev, [alloc]: true }))
    try {
      const { data: blob } = await pendAlcAPI.bdcHistoryRedownload(alloc)
      downloadBlob(blob, `ARS_BDC_${alloc}_redownload.xlsx`)
      toast.success(`Re-downloaded ${alloc}`)
    } catch (e) {
      toast.error(errText(e, 'Re-download failed'))
    } finally {
      setRedownloading(prev => { const n = { ...prev }; delete n[alloc]; return n })
    }
  }

  // ── BDC NO table ─────────────────────────────────────────────────────────
  const bdcCols = useMemo(() => [
    ...(canClose ? [{ key: '_sel', label: 'TICK', nofilter: true, noexport: true,
      tip: 'Tick a BDC NO to close all its OPEN lines (Close open BDC). Only BDC NOs with open lines can be ticked.',
      head: <TickAll shownRef={bdcShownRef} canTick={bdcOpen} keyOf={r => r.allocation_number}
        ticked={tickedBdc} setTicked={setTickedBdc} label="BDC NO(s)" />,
      render: r => <input type="checkbox" checked={tickedBdc.has(r.allocation_number)} disabled={!bdcOpen(r) || !!busy}
        onChange={() => toggle(setTickedBdc, r.allocation_number)} aria-label={`Tick ${r.allocation_number} to close its open lines`}
        title={bdcOpen(r) ? `Close the ${r.open_lines} open line(s) of ${r.allocation_number}` : 'No open lines'}
        className="accent-red-600 disabled:opacity-30" /> }] : []),
    { key: 'allocation_number', label: 'BDC NO', tip: 'The BDC NO (file) — click to show its lines in the table below',
      render: r => <button onClick={() => apply({ allocNo: r.allocation_number })} title={`Show the lines of ${r.allocation_number}`}
        className="font-mono font-bold text-indigo-700 hover:underline">{r.allocation_number}</button> },
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse (VENDOR in the file)' },
    { key: 'alloc_type', label: 'TYPE', tip: 'FRESH, GRT, FA or CONS (blank type = FRESH; FA / CONS = the FA & CONS module\'s lines)' },
    { key: 'file_date', label: 'BDC DATE', tip: 'The date printed in the file (BDC DATE / Picking Date)', value: r => r.file_date || '' },
    { key: 'first_date', label: 'MADE (IST)', tip: 'When the BDC was generated', value: r => fmtDt(r.first_date) },
    { key: 'days_open', label: 'DAYS', align: 'right', tip: 'Days since the BDC was generated' },
    { key: 'status', label: 'STATUS', tip: 'Status of its lines in this view (MIXED = several)', render: r => <Badge value={r.status} /> },
    { key: 'lines', label: 'LINES', align: 'right', tip: 'Lines of this BDC in this view — click to show them below',
      render: r => (r.lines > 0 ? <button onClick={() => apply({ allocNo: r.allocation_number })} className="hover:underline text-indigo-700"><Fig v={r.lines} /></button> : <Fig v={0} />) },
    { key: 'stores', label: 'STORES', align: 'right', tip: 'Stores in this BDC (this view)' },
    { key: 'bdc_qty', label: 'BDC QTY', align: 'right', tip: 'Units sent in the BDC' },
    { key: 'do_qty', label: 'DO RECVD', align: 'right', tip: 'DO recorded on the BDC lines. A line CONFIRMED because its pending closed by a DO keeps 0 here — the DO is on the pending row.' },
    { key: 'short_qty', label: 'SHORT', align: 'right', tip: 'BDC QTY − DO RECVD' },
    { key: 'open_lines', label: 'OPEN LINES', align: 'right', tip: 'Lines still OPEN — waiting for DO, they block the same store × article from the next BDC' },
    { key: 'open_units', label: 'OPEN UNITS', align: 'right', tip: 'Units of the OPEN lines' },
    { key: 'closed_by_hand', label: 'CLOSED BY HAND', align: 'right', tip: 'Lines closed on this page (Close open BDC)' },
    ...(canExport ? [{ key: '_dl', label: 'SAP FILE', nofilter: true, noexport: true, tip: 'Re-download the original SAP file of this BDC',
      render: r => <button onClick={() => handleRedownload(r.allocation_number)} disabled={!!redownloading[r.allocation_number]}
        title={`Re-download the SAP file of ${r.allocation_number}`} aria-label={`Re-download ${r.allocation_number}`}
        className="inline-flex items-center gap-1 px-1.5 py-0.5 border border-indigo-200 rounded text-[10px] text-indigo-700 hover:bg-indigo-50 disabled:opacity-50">
        <Download size={10} className={redownloading[r.allocation_number] ? 'animate-spin' : ''} />File</button> }] : []),
  // rows / filters / search / ticks are deps so the TICK header box is drawn again when they change
  ], [canClose, canExport, tickedBdc, busy, redownloading, bdcs, bFilters, bSearch])   // eslint-disable-line react-hooks/exhaustive-deps
  bdcShownRef.current = useShown(bdcs, bdcCols, bFilters, bSearch)

  // ── lines table ──────────────────────────────────────────────────────────
  const lineCols = useMemo(() => [
    ...(canClose ? [{ key: '_sel', label: 'TICK', nofilter: true, noexport: true,
      tip: 'Tick OPEN lines to close them (Close open BDC). The box in the header ticks every shown open line.',
      head: <TickAll shownRef={lineShownRef} canTick={lineOpen} keyOf={r => r.id}
        ticked={tickedIds} setTicked={setTickedIds} label="line(s)" />,
      render: r => <input type="checkbox" checked={tickedIds.has(r.id) || tickedBdc.has(r.allocation_number)}
        disabled={!lineOpen(r) || tickedBdc.has(r.allocation_number) || !!busy}
        onChange={() => toggle(setTickedIds, r.id)} aria-label={`Tick line ${r.id} to close it`}
        title={!lineOpen(r) ? 'Not open' : tickedBdc.has(r.allocation_number) ? 'Its BDC NO is ticked — all its open lines close' : 'Tick to close this line'}
        className="accent-red-600 disabled:opacity-30" /> }] : []),
    { key: 'bdc_date', label: 'MADE (IST)', tip: 'When the BDC was generated', value: r => fmtDt(r.bdc_date) },
    { key: 'allocation_number', label: 'BDC NO', render: r => <span className="font-mono">{r.allocation_number}</span>, value: r => r.allocation_number },
    { key: 'src_rdc', label: 'SRC RDC', tip: 'Dispatch warehouse (VENDOR in the file)', value: r => r.src_rdc ?? r.rdc },
    { key: 'rdc', label: 'STORE RDC', tip: "The receiving store's own warehouse" },
    { key: 'st_cd', label: 'ST_CD', tip: 'Receiving store' },
    { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span>, value: r => r.article_number },
    { key: 'maj_cat', label: 'MAJ_CAT' },
    { key: 'alloc_type', label: 'TYPE' },
    { key: 'bdc_qty', label: 'BDC QTY', align: 'right', tip: 'Units asked for in the BDC' },
    { key: 'do_received', label: 'DO RECVD', align: 'right', tip: 'DO recorded on this line. A line CONFIRMED because its pending closed by a DO keeps 0 here.' },
    { key: 'short_qty', label: 'SHORT', align: 'right', tip: 'BDC QTY − DO RECVD' },
    { key: 'status', label: 'STATUS', tip: 'OPEN = waiting for DO (blocks the store × article from the next BDC)\nCONFIRMED = DO covered it\nCLOSED PARTIAL = DO came short\nCANCELLED = closed (Close open BDC, adhoc close or a zero DO)',
      render: r => <Badge value={r.status} />, value: r => r.status },
    { key: 'days_open', label: 'DAYS', align: 'right', tip: 'Days since the BDC was generated' },
    { key: 'last_do_at', label: 'LAST DO (IST)', value: r => fmtDt(r.last_do_at) },
    { key: 'created_by', label: 'BY', tip: 'Who generated the BDC' },
    { key: 'closed_at', label: 'CLOSED (IST)', tip: 'When the line was closed on this page', value: r => fmtDt(r.closed_at) },
    { key: 'closed_by', label: 'CLOSED BY' },
    { key: 'close_note', label: 'CLOSE NOTE', tip: 'Remarks given at the close' },
  ], [canClose, tickedIds, tickedBdc, busy, rows, lFilters, lSearch])   // eslint-disable-line react-hooks/exhaustive-deps
  lineShownRef.current = useShown(rows, lineCols, lFilters, lSearch)

  const sum = (rs, k) => rs.reduce((s, r) => s + (+r[k] || 0), 0)
  const anyFilter = applied.allocNo || applied.rdc || applied.stCd || applied.article || applied.dateFrom || applied.dateTo
  const inp = 'border border-gray-200 rounded px-2 py-1 text-[11px]'

  return (
    <div className="p-4 space-y-3 text-[11px] text-slate-800 bg-slate-50 min-h-screen">
      {/* header */}
      <div className="flex flex-wrap items-center gap-2">
        <AlertTriangle size={16} className="text-amber-600" />
        <div>
          <div className="text-[13px] font-extrabold">Open BDC Report <ScopeNote className="ml-2" /></div>
          <div className="text-[10px] text-gray-500">
            BDC lines sent to SAP and what came back. OPEN = waiting for DO — an OPEN line keeps its store × article out
            of the next BDC. A line SAP will not make a DO for can be closed: tick it (or its BDC NO) and Close open BDC —
            its pending goes into the next BDC. <Link to="/pend-alc/generate-bdc" className="text-indigo-700 hover:underline">Generate BDC</Link>
          </div>
        </div>
        <div className="flex-1" />
        <button onClick={load} disabled={loading} className="inline-flex items-center gap-1 px-2.5 py-1 border border-gray-200 bg-white rounded font-semibold text-gray-600">
          <RefreshCw size={11} className={loading ? 'animate-spin' : ''} /> Refresh
        </button>
        {canExport && (
          <button onClick={handleExport} disabled={exporting || !total}
            className="inline-flex items-center gap-1 px-2.5 py-1 bg-indigo-600 text-white rounded font-semibold disabled:opacity-50">
            <FileDown size={11} /> {exporting ? 'Exporting…' : 'Export to CSV'}
          </button>
        )}
        {canClose && (
          <button onClick={closeOpen} disabled={!nTicked || !!busy || loading}
            title={nTicked ? 'Check the ticked BDC NOs / lines, then close them with remarks' : 'Tick BDC NOs or open lines first'}
            className="inline-flex items-center gap-1 px-2.5 py-1 bg-red-600 text-white rounded font-semibold disabled:opacity-40">
            <XCircle size={11} /> {busy === 'check' ? 'Checking…' : busy === 'close' ? 'Closing…' : 'Close open BDC'}
            {nTicked > 0 && <span className="ml-1 px-1 rounded bg-white/25">{tickedBdc.size ? `${tickedBdc.size} BDC` : ''}{tickedBdc.size && idsOutside ? ' + ' : ''}{idsOutside ? `${idsOutside} line${idsOutside === 1 ? '' : 's'}` : ''}</span>}
          </button>
        )}
      </div>

      {/* tiles */}
      <div className="flex flex-wrap gap-2">
        <Kpi label="LINES" value={loading ? '…' : n0(stats.lines)} sub={`${applied.status || 'ALL'} · this view`} />
        <Kpi label="BDC NOs" value={loading ? '…' : n0(stats.bdcCount)} />
        <Kpi label="OPEN LINES" value={loading ? '…' : n0(stats.openLines)} sub={`${n0(stats.openUnits)} units waiting for DO`} tone="text-amber-700"
          tip="OPEN lines in this view — they keep their store × article out of the next BDC" />
        <Kpi label="BDC QTY (SENT)" value={loading ? '…' : n0(stats.bdcSum)} tone="text-sky-700" />
        <Kpi label="DO RECEIVED" value={loading ? '…' : n0(stats.doSum)} tone="text-green-700"
          tip="DO recorded on the BDC lines. A line CONFIRMED because its pending closed by a DO keeps 0 here — the DO is on the pending row." />
        <Kpi label="SHORT (BDC − DO)" value={loading ? '…' : n0(stats.shortSum)} tone="text-red-700" />
        {stats.hand > 0 && <Kpi label="CLOSED BY HAND" value={n0(stats.hand)} tip="Lines closed on this page (Close open BDC)" />}
      </div>

      {/* filters */}
      <div className="bg-white border border-gray-200 rounded-lg p-2 flex flex-wrap items-center gap-2">
        <span className="font-semibold text-gray-500">Status:</span>
        {STATUS_OPTIONS.map(o => (
          <button key={o.value || 'all'} onClick={() => apply({ status: o.value })}
            className={`px-2.5 py-1 rounded border font-semibold text-[10px] ${applied.status === o.value ? o.on : 'bg-white border-gray-200 text-gray-500'}`}>
            {o.label}
          </button>
        ))}
        <span className="w-px h-4 bg-gray-200" />
        <form onSubmit={e => { e.preventDefault(); apply() }} className="flex flex-wrap items-center gap-2">
          <input value={draft.allocNo} onChange={e => setD('allocNo', e.target.value)} placeholder="BDC NO(s)" className={`${inp} w-36`} title="BDC NO — several with commas" />
          <input value={draft.rdc} onChange={e => setD('rdc', e.target.value)} placeholder="SRC RDC" className={`${inp} w-20`} title="Dispatch warehouse (SRC_RDC) — several with commas" />
          <input value={draft.stCd} onChange={e => setD('stCd', e.target.value)} placeholder="ST_CD" className={`${inp} w-24`} title="Store — several with commas" />
          <input value={draft.article} onChange={e => setD('article', e.target.value)} placeholder="Article" className={`${inp} w-32`} title="Article — several with commas" />
          <label className="text-gray-400">From</label>
          <input type="date" value={draft.dateFrom} onChange={e => setD('dateFrom', e.target.value)} className={inp} />
          <label className="text-gray-400">To</label>
          <input type="date" value={draft.dateTo} onChange={e => setD('dateTo', e.target.value)} className={inp} />
          <button type="submit" className="inline-flex items-center gap-1 px-2.5 py-1 bg-indigo-600 text-white rounded font-semibold"><Search size={11} /> Apply</button>
        </form>
        {anyFilter && (
          <button onClick={() => apply({ allocNo: '', rdc: '', stCd: '', article: '', dateFrom: '', dateTo: '' })}
            className="inline-flex items-center gap-1 px-2 py-1 border border-gray-200 rounded text-gray-500"><X size={10} /> Clear filters</button>
        )}
      </div>

      {/* BDC NOs */}
      <div className="text-[10px] font-bold tracking-wide text-gray-500 -mb-2">
        BDC NOs ({n0(bdcs.length)}){canClose ? ' — tick a BDC NO to close all its open lines' : ''}
      </div>
      <GhTable id="bdc_nos" prefsPrefix={PREFS} exportPage={PAGE} slim csvName={`BDC_NOS_${applied.status || 'ALL'}`}
        rows={bdcs} columns={bdcCols} rowKey={r => r.allocation_number} maxHeight="30vh"
        filters={bFilters} onFilters={setBFilters} search={bSearch} onSearch={setBSearch}
        defaultHidden={['first_date', 'stores']}
        rowClass={r => (tickedBdc.has(r.allocation_number) ? 'bg-red-50/60' : '')}
        totals={sh => ({ lines: sum(sh, 'lines'), bdc_qty: sum(sh, 'bdc_qty'), do_qty: sum(sh, 'do_qty'), short_qty: sum(sh, 'short_qty'),
          open_lines: sum(sh, 'open_lines'), open_units: sum(sh, 'open_units'), closed_by_hand: sum(sh, 'closed_by_hand') })}
        emptyText={loading ? 'Loading…' : 'No BDC matches these filters'} />

      {/* lines */}
      <div className="text-[10px] font-bold tracking-wide text-gray-500 -mb-2">
        LINES · {applied.status || 'ALL'}{applied.allocNo ? ` · ${applied.allocNo}` : ''}{applied.stCd ? ` · ${applied.stCd}` : ''} — showing {n0(rows.length)} of {n0(total)}
        {canClose ? ' — tick open lines to close just those' : ''}
      </div>
      <GhTable id="lines" prefsPrefix={PREFS} exportPage={PAGE} csvName={`BDC_LINES_${applied.status || 'ALL'}`}
        rows={rows} columns={lineCols} rowKey={r => r.id} stickyFirst wrapHeader maxHeight="52vh"
        filters={lFilters} onFilters={setLFilters} search={lSearch} onSearch={setLSearch}
        defaultHidden={['rdc', 'created_by', 'last_do_at']}
        rowClass={r => (tickedIds.has(r.id) || (tickedBdc.has(r.allocation_number) && r.status === 'OPEN') ? 'bg-red-50/60' : r.close_op_id ? 'text-gray-500' : '')}
        totals={sh => ({ bdc_qty: sum(sh, 'bdc_qty'), do_received: sum(sh, 'do_received'), short_qty: sum(sh, 'short_qty') })}
        toolbar={total > rows.length ? (
          <span className="text-[10px] text-amber-700">First {n0(LINE_CAP)} lines — narrow the filters, or Export to CSV for all {n0(total)}</span>
        ) : null}
        emptyText={loading ? 'Loading…' : 'No lines match these filters'} />
    </div>
  )
}
