/**
 * PendAlcBdcCheckPage — Pending Allocation › BDC Check (2026-11-30).
 *
 * A generated BDC checked against SAP ZSTODO5's upload rules before it goes to SAP (user: "data validation
 * part after generate bdc so that can check all issues related to that bdc and make report for all error
 * for correction/update"). ZSTODO5 stops the WHOLE file on one error, and drops / cuts lines with no pick-bin
 * stock without a message — so every line is checked and every problem listed with who fixes it.
 * Read only: Snowflake (store, article, MAP, hub, closing pick-bin stock) + SAP MARC (article extended at RDC /
 * hub / store). Rules: backend/app/services/bdc_check_service.py.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import toast from 'react-hot-toast'
import { ClipboardCheck, Download, Play, RefreshCw, X } from 'lucide-react'
import { pendAlcAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable, Fig, Kpi, saveBlob } from '@/components/reports/GhTable'
import { fmtDateTime } from '@/utils/istTime'

const PAGE = 'PAGE_PEND_BDC_CHECK'
const PREFS = 'pendAlcBdcCheck.table.'
const btn = 'inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-gray-300 rounded bg-white hover:bg-gray-50 disabled:opacity-50'
const btnPrimary = 'inline-flex items-center gap-1 px-3 py-1 text-xs font-bold rounded bg-indigo-600 text-white hover:bg-indigo-700 disabled:opacity-50'
const sum = keys => shown => Object.fromEntries(keys.map(k => [k, shown.reduce((t, r) => t + (Number(r[k]) || 0), 0)]))
const errText = (e, f) => (typeof e?.response?.data?.detail === 'string' ? e.response.data.detail : e?.message || f)

const VERDICT = {
  REJECTED: { text: 'WILL BE REJECTED', cls: 'bg-red-100 text-red-800 border-red-200', tip: 'ZSTODO5 stops the whole file: fix the errors (or take those lines out) before upload' },
  WARNINGS: { text: 'GOES THROUGH · WARNINGS', cls: 'bg-amber-100 text-amber-800 border-amber-200', tip: 'SAP takes the file, but drops / cuts some lines or a DO / TO can fail' },
  CLEAN: { text: 'CLEAN', cls: 'bg-green-100 text-green-800 border-green-200', tip: 'No problem found' },
}
const Verdict = ({ v }) => (v && VERDICT[v]
  ? <span title={VERDICT[v].tip} className={`inline-block px-1.5 py-0.5 rounded border text-[10px] font-bold ${VERDICT[v].cls}`}>{VERDICT[v].text}</span>
  : <span className="text-gray-400">—</span>)
const Level = ({ v }) => (
  <span className={`inline-block px-1.5 py-0.5 rounded text-[10px] font-bold ${v === 'ERROR' ? 'bg-red-100 text-red-800' : 'bg-amber-100 text-amber-800'}`}>{v}</span>)
// a count opens its rows (Table Standard 7.7); 0 is plain text
const CountLink = ({ v, onClick, title }) => (Number(v) > 0
  ? <button type="button" onClick={onClick} title={title} className="text-indigo-700 underline decoration-dotted"><Fig v={v} /></button>
  : <Fig v={v || 0} />)

const TABS = [
  ['issues', 'Every issue'],
  ['extend', 'Extend article (MARC)'],
  ['map', 'MAP'],
  ['article', 'Article master'],
  ['store', 'Store master'],
  ['stock', 'Pick-bin stock'],
]

export default function PendAlcBdcCheckPage() {
  const can = useAuthStore(s => s.can)
  const canRun = can(PAGE, 'RUN')
  const canExport = can(PAGE, 'EXPORT')
  const [sp, setSp] = useSearchParams()

  const [days, setDays] = useState(14)
  const [bdcs, setBdcs] = useState(null)
  const [checks, setChecks] = useState([])
  const [busyRun, setBusyRun] = useState(null)
  const [picked, setPicked] = useState(() => new Set((sp.get('bdc') || '').split(',').map(s => s.trim()).filter(Boolean)))
  const [withSap, setWithSap] = useState(true)
  const [starting, setStarting] = useState(false)
  const [runs, setRuns] = useState([])
  const [runId, setRunId] = useState(() => Number(sp.get('run_id')) || null)
  const [run, setRun] = useState(null)
  const [issues, setIssues] = useState(null)
  const [fix, setFix] = useState(null)
  const [tab, setTab] = useState('issues')
  const [focus, setFocus] = useState(null)       // { check?, bdc?, level?, label }
  const [downloading, setDownloading] = useState(false)
  const autoRan = useRef(false)
  const issuesFor = useRef(null)

  const loadBdcs = useCallback(async () => {
    try {
      const { data } = await pendAlcAPI.checkBdcs(days)
      setBdcs(data.data || [])
      setChecks(data.checks || [])
      setBusyRun(data.running || null)
    } catch (e) { toast.error(errText(e, 'BDC list failed')); setBdcs([]) }
  }, [days])
  const loadRuns = useCallback(async () => {
    try { const { data } = await pendAlcAPI.checkRuns(); setRuns(data.data || []) } catch { /* list only */ }
  }, [])
  useEffect(() => { loadBdcs() }, [loadBdcs])
  useEffect(() => { loadRuns() }, [loadRuns])

  // the open run: poll while it runs, then read its issues once
  useEffect(() => {
    if (!runId) { setRun(null); return undefined }
    let stop = false
    let timer
    const tick = async () => {
      try {
        const { data } = await pendAlcAPI.checkRun(runId)
        if (stop) return
        setRun(data.data)
        if (data.data.state === 'RUNNING') { timer = setTimeout(tick, 3000); return }
        loadRuns(); loadBdcs()
        if (data.data.state === 'DONE' && issuesFor.current !== runId) {
          issuesFor.current = runId
          setIssues(null); setFix(null)
          const r = await pendAlcAPI.checkIssues(runId)
          if (!stop) { setIssues(r.data.data.issues || []); setFix(r.data.data.fix || {}) }
        }
      } catch (e) { if (!stop) toast.error(errText(e, 'Check not found')) }
    }
    tick()
    return () => { stop = true; clearTimeout(timer) }
  }, [runId]) // eslint-disable-line react-hooks/exhaustive-deps

  const openRun = (id) => {
    issuesFor.current = null
    setIssues(null); setFix(null); setFocus(null); setTab('issues')
    setRunId(id)
    const n = new URLSearchParams(sp); n.delete('bdc'); n.delete('run'); n.set('run_id', String(id)); setSp(n, { replace: true })
  }

  const start = useCallback(async (nos) => {
    if (!nos.length) { toast.error('Tick at least one BDC'); return }
    setStarting(true)
    try {
      const { data } = await pendAlcAPI.checkStart({ bdc_nos: nos, with_sap: withSap })
      toast.success(`Check ${data.run_id} started — ${nos.length} BDC(s)`)
      openRun(data.run_id)
    } catch (e) { toast.error(errText(e, 'Check could not start')) } finally { setStarting(false) }
  }, [withSap]) // eslint-disable-line react-hooks/exhaustive-deps

  // ?bdc=A,B&run=1 (from Generate BDC): start once the list is in
  useEffect(() => {
    if (autoRan.current || !bdcs || sp.get('run') !== '1' || !canRun) return
    autoRan.current = true
    const nos = [...picked].filter(n => bdcs.some(b => b.bdc_no === n))
    const skip = [...picked].filter(n => !nos.includes(n))
    if (skip.length) {
      toast.error(`Not checked — not open (some lines DO'd, or closed on the Open BDC Report): ${skip.join(', ')}`)
      setPicked(new Set(nos))
    }
    if (nos.length) start(nos)
  }, [bdcs]) // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = (no) => setPicked(p => { const n = new Set(p); if (n.has(no)) n.delete(no); else n.add(no); return n })
  const tickLatest = () => {
    if (!bdcs?.length) return
    const d = String(bdcs[0].bdc_date || '').slice(0, 10)
    setPicked(new Set(bdcs.filter(b => String(b.bdc_date || '').slice(0, 10) === d).map(b => b.bdc_no)))
  }

  const download = async () => {
    setDownloading(true)
    try { saveBlob(await pendAlcAPI.checkExcel(run.run_id), `BDC_CHECK_${run.run_id}.xlsx`) }
    catch (e) { toast.error(errText(e, 'Report failed')) } finally { setDownloading(false) }
  }

  const s = run?.summary
  const perBdc = useMemo(() => Object.values(s?.per_bdc || {}), [s])
  const shownIssues = useMemo(() => (issues || []).filter(i =>
    (!focus?.check || i.check_code === focus.check) && (!focus?.bdc || i.bdc_no === focus.bdc)
    && (!focus?.level || i.level === focus.level)), [issues, focus])
  const show = (f) => { setFocus(f); setTab('issues') }

  const bdcCols = [
    { key: 'tick', label: '✓', nofilter: true, value: r => (picked.has(r.bdc_no) ? 1 : 0), tip: 'Tick the BDCs to check',
      render: r => <input type="checkbox" checked={picked.has(r.bdc_no)} onChange={() => toggle(r.bdc_no)} aria-label={`Tick ${r.bdc_no}`} /> },
    { key: 'bdc_no', label: 'BDC NO', render: r => <span className="font-mono font-bold">{r.bdc_no}</span> },
    { key: 'bdc_date', label: 'BDC DATE (IST)', value: r => r.bdc_date || '', render: r => fmtDateTime(r.bdc_date, { seconds: false }) },
    { key: 'src_rdc', label: 'SRC RDC' },
    { key: 'alloc_type', label: 'TYPE' },
    { key: 'lines', label: 'LINES', align: 'right' },
    { key: 'stores', label: 'STORES', align: 'right' },
    { key: 'articles', label: 'ARTICLES', align: 'right' },
    { key: 'qty', label: 'QTY', align: 'right' },
    { key: 'last_verdict', label: 'LAST CHECK', tip: 'Result of the last check of this BDC — click to open it',
      render: r => (r.last_run_id
        ? <button type="button" onClick={() => openRun(r.last_run_id)} className="text-left" title={`Open check ${r.last_run_id}`}>
            {r.last_state === 'DONE' ? <Verdict v={r.last_verdict} /> : <span className="text-[10px] text-gray-500">{r.last_state}</span>}
            <span className="ml-1 text-[10px] text-gray-500">#{r.last_run_id} · {fmtDateTime(r.last_at, { seconds: false })}</span>
          </button>
        : <span className="text-gray-400">not checked</span>) },
    { key: 'last_err_lines', label: 'ERR LINES', align: 'right', tip: 'Error lines in the last check' },
    { key: 'last_warn_lines', label: 'WARN LINES', align: 'right', tip: 'Warning lines in the last check' },
  ]

  const verdictCols = [
    { key: 'bdc_no', label: 'BDC NO', render: r => <span className="font-mono font-bold">{r.bdc_no}</span> },
    { key: 'src_rdc', label: 'SRC RDC' },
    { key: 'alloc_type', label: 'TYPE' },
    { key: 'verdict', label: 'RESULT', render: r => <Verdict v={r.verdict} /> },
    { key: 'lines', label: 'LINES', align: 'right' },
    { key: 'qty', label: 'QTY', align: 'right' },
    { key: 'err_lines', label: 'ERROR LINES', align: 'right', tip: 'Lines with at least one error — click to see them',
      render: r => <CountLink v={r.err_lines} title="Show these error lines" onClick={() => show({ bdc: r.bdc_no, level: 'ERROR', label: `${r.bdc_no} · errors` })} /> },
    { key: 'err_qty', label: 'ERROR QTY', align: 'right' },
    { key: 'warn_lines', label: 'WARNING LINES', align: 'right', tip: 'Lines with only warnings — click to see them',
      render: r => <CountLink v={r.warn_lines} title="Show these warning lines" onClick={() => show({ bdc: r.bdc_no, level: 'WARNING', label: `${r.bdc_no} · warnings` })} /> },
    { key: 'cut_qty', label: 'QTY SAP WILL CUT', align: 'right', tip: 'Pieces SAP drops / cuts for lack of pick-bin stock' },
  ]

  const issueCols = [
    { key: 'bdc_no', label: 'BDC NO', render: r => <span className="font-mono">{r.bdc_no}</span> },
    { key: 'src_rdc', label: 'SRC RDC' },
    { key: 'st_cd', label: 'STORE' },
    { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span> },
    { key: 'maj_cat', label: 'MAJ_CAT' },
    { key: 'qty', label: 'BDC QTY', align: 'right' },
    { key: 'level', label: 'LEVEL', render: r => <Level v={r.level} /> },
    { key: 'title', label: 'CHECK' },
    { key: 'message', label: 'MESSAGE', tip: 'What SAP / the check says' },
    { key: 'plant', label: 'PLANT' },
    { key: 'plant_role', label: 'PLANT TYPE' },
    { key: 'fix_by', label: 'WHO FIXES' },
    { key: 'stock_qty', label: 'PICK-BIN STOCK LEFT', align: 'right', tip: 'Closing pick-bin stock left for this line (stock checks only)' },
    { key: 'sap_qty', label: 'QTY SAP WILL TAKE', align: 'right', tip: 'What SAP takes after the stock cut (stock checks only)' },
  ]
  const fixCols = {
    extend: [
      { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span> },
      { key: 'plant', label: 'PLANT' }, { key: 'plant_role', label: 'PLANT TYPE' }, { key: 'issue', label: 'ISSUE' },
      { key: 'level', label: 'LEVEL', render: r => <Level v={r.level} /> }, { key: 'maj_cat', label: 'MAJ_CAT' },
      { key: 'store_count', label: 'STORES', align: 'right' }, { key: 'lines', label: 'BDC LINES', align: 'right' },
      { key: 'qty', label: 'BDC QTY', align: 'right' }, { key: 'bdcs', label: 'BDC NO' }, { key: 'stores', label: 'STORE LIST' },
    ],
    map: [
      { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span> },
      { key: 'plant', label: 'RDC' }, { key: 'issue', label: 'ISSUE' }, { key: 'level', label: 'LEVEL', render: r => <Level v={r.level} /> },
      { key: 'maj_cat', label: 'MAJ_CAT' }, { key: 'store_count', label: 'STORES', align: 'right' },
      { key: 'lines', label: 'BDC LINES', align: 'right' }, { key: 'qty', label: 'BDC QTY', align: 'right' }, { key: 'bdcs', label: 'BDC NO' },
    ],
    article: [
      { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span> },
      { key: 'issue', label: 'ISSUE' }, { key: 'level', label: 'LEVEL', render: r => <Level v={r.level} /> }, { key: 'maj_cat', label: 'MAJ_CAT' },
      { key: 'store_count', label: 'STORES', align: 'right' }, { key: 'lines', label: 'BDC LINES', align: 'right' },
      { key: 'qty', label: 'BDC QTY', align: 'right' }, { key: 'bdcs', label: 'BDC NO' },
    ],
    store: [
      { key: 'st_cd', label: 'STORE' }, { key: 'issue', label: 'ISSUE' }, { key: 'level', label: 'LEVEL', render: r => <Level v={r.level} /> },
      { key: 'lines', label: 'BDC LINES', align: 'right' }, { key: 'qty', label: 'BDC QTY', align: 'right' }, { key: 'bdcs', label: 'BDC NO' },
    ],
    stock: [
      { key: 'article_number', label: 'ARTICLE', render: r => <span className="font-mono">{r.article_number}</span> },
      { key: 'src_rdc', label: 'RDC' }, { key: 'maj_cat', label: 'MAJ_CAT' }, { key: 'store_count', label: 'STORES', align: 'right' },
      { key: 'lines', label: 'BDC LINES', align: 'right' }, { key: 'qty', label: 'BDC QTY', align: 'right' },
      { key: 'short_qty', label: 'QTY SAP WILL CUT', align: 'right' }, { key: 'bdcs', label: 'BDC NO' },
    ],
  }
  const runCols = [
    { key: 'run_id', label: 'CHECK', render: r => <button type="button" onClick={() => openRun(r.run_id)} className="text-indigo-700 underline decoration-dotted">#{r.run_id}</button> },
    { key: 'bdc_nos', label: 'BDC NO', value: r => (r.bdc_nos || []).join(', '), render: r => <span className="font-mono">{(r.bdc_nos || []).join(', ')}</span> },
    { key: 'state', label: 'STATE' },
    { key: 'created_by', label: 'BY' },
    { key: 'started_at', label: 'STARTED (IST)', value: r => r.started_at || '', render: r => fmtDateTime(r.started_at, { seconds: false }) },
    { key: 'finished_at', label: 'FINISHED (IST)', value: r => r.finished_at || '', render: r => fmtDateTime(r.finished_at, { seconds: false }) },
    { key: 'lines', label: 'LINES', align: 'right' },
    { key: 'err_lines', label: 'ERR LINES', align: 'right' },
    { key: 'warn_lines', label: 'WARN LINES', align: 'right' },
    { key: 'sap_checked', label: 'SAP LISTING', value: r => (r.sap_checked ? 'checked' : r.state === 'DONE' ? 'not checked' : ''), render: r => (r.sap_checked ? 'checked' : r.state === 'DONE' ? <span className="text-amber-700">not checked</span> : '') },
  ]

  const progress = run?.state === 'RUNNING' && run.total_steps ? Math.round(100 * (run.done_steps || 0) / run.total_steps) : null
  const fixCount = k => (fix?.[k] || []).length

  return (
    <div className="p-3 space-y-2 text-xs bg-slate-50 min-h-full">
      <div className="flex items-center gap-2 flex-wrap">
        <ClipboardCheck size={16} className="text-indigo-600" />
        <div className="text-sm font-extrabold text-gray-900">BDC Check</div>
        <div className="text-[11px] text-gray-500 min-w-0">
          A BDC against SAP ZSTODO5's upload rules before it goes to SAP — one error stops the whole file in SAP, and lines with no pick-bin stock are dropped without a message. Read only: nothing changes in SAP or ARS.
        </div>
      </div>

      {/* 1. pick the BDCs */}
      <div className="bg-white border border-gray-200 rounded-lg p-2 space-y-2">
        <div className="flex items-center gap-2 flex-wrap">
          <div className="font-bold text-gray-700" title="Only open BDCs: SAP has not DO'd any line and the BDC was not closed on the Open BDC Report. Lines cancelled in ARS after Generate (Adhoc Close) are still in the SAP file, so the BDC stays listed and those lines are checked too.">Open BDCs of the last</div>
          <select value={days} onChange={e => setDays(Number(e.target.value))} className="border border-gray-300 rounded px-1 py-0.5">
            {[3, 7, 14, 30, 60].map(d => <option key={d} value={d}>{d} days</option>)}
          </select>
          <button className={btn} onClick={loadBdcs}><RefreshCw size={11} /> Refresh</button>
          <button className={btn} onClick={tickLatest} disabled={!bdcs?.length} title="Tick every BDC of the newest BDC date">Tick latest day</button>
          {picked.size > 0 && <button className={btn} onClick={() => setPicked(new Set())}><X size={11} /> Clear {picked.size} ticked</button>}
          <div className="flex-1" />
          <label className="inline-flex items-center gap-1" title="Read MARC live from SAP: article extended at the RDC, the hub and the store (a few minutes for a big BDC). Off = only the Snowflake checks.">
            <input type="checkbox" checked={withSap} onChange={e => setWithSap(e.target.checked)} /> Check listing in SAP (MARC)
          </label>
          <button className={btnPrimary} disabled={!canRun || starting || !picked.size || !!busyRun}
            title={!canRun ? "Needs the 'Run check' right on BDC Check (Settings › Roles)" : busyRun ? `Check ${busyRun.run_id} is running — wait for it` : 'Check the ticked BDCs'}
            onClick={() => start([...picked])}>
            <Play size={11} /> {starting ? 'Starting…' : `Check ${picked.size || ''} BDC${picked.size === 1 ? '' : 's'}`}
          </button>
        </div>
        {busyRun && <div className="text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1">Check #{busyRun.run_id} is running ({busyRun.bdc_nos}, by {busyRun.created_by || '?'}) — <button className="underline" onClick={() => openRun(busyRun.run_id)}>open it</button>.</div>}
        <GhTable id="bdcs" prefsPrefix={PREFS} exportPage={PAGE} slim fit compact rows={bdcs || []} columns={bdcCols}
          rowKey={r => r.bdc_no} maxHeight="32vh" defaultSort={{ key: 'bdc_date', dir: 'desc' }}
          rowClass={r => (picked.has(r.bdc_no) ? 'bg-indigo-50' : '')}
          totals={sum(['lines', 'qty'])}
          emptyText={bdcs ? "No open BDC in these days (a BDC with DO'd lines or closed on the Open BDC Report is not listed)" : 'Reading…'} />
        <div className="text-[10px] text-gray-500">Only open BDCs: no line DO'd by SAP yet and not closed on the Open BDC Report. Lines cancelled in ARS after the BDC was made (e.g. Adhoc Close) are still in its SAP file, so they are checked too and their issues say so. A BDC with DO'd lines or closed on the Open BDC Report is not listed and cannot be checked.</div>
      </div>

      {/* 2. the check */}
      {runId && (
        <div className="bg-white border border-gray-200 rounded-lg p-2 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <div className="font-extrabold text-gray-900">Check #{runId}</div>
            {run && <div className="font-mono text-gray-700">{(run.bdc_nos || []).join(', ')}</div>}
            {run && <div className="text-gray-500">by {run.created_by || '?'} · started {fmtDateTime(run.started_at, { seconds: false })}{run.finished_at ? ` · finished ${fmtDateTime(run.finished_at, { seconds: false })}` : ''} (IST)</div>}
            <div className="flex-1" />
            {run?.state === 'DONE' && canExport && (
              <button className={btn} onClick={download} disabled={downloading}><Download size={11} /> {downloading ? 'Making report…' : 'Download report (Excel)'}</button>
            )}
            {run?.state === 'DONE' && canRun && (
              <button className={btn} onClick={() => start(run.bdc_nos)} disabled={starting || !!busyRun} title="Check the same BDCs again (after fixes)"><RefreshCw size={11} /> Check again</button>
            )}
            <button className={btn} onClick={() => { setRunId(null); const n = new URLSearchParams(sp); n.delete('run_id'); setSp(n, { replace: true }) }}><X size={11} /> Close</button>
          </div>

          {!run && <div className="text-gray-500">Reading…</div>}
          {run?.state === 'RUNNING' && (
            <div className="space-y-1">
              <div className="text-indigo-700 font-semibold">{run.step || 'Running'}{run.total_steps ? ` — ${run.done_steps || 0} of ${run.total_steps}` : ''}</div>
              <div className="h-2 bg-indigo-100 rounded overflow-hidden"><div className="h-2 bg-indigo-500 transition-all" style={{ width: `${progress ?? 15}%` }} /></div>
            </div>
          )}
          {run?.state === 'FAILED' && <div className="text-red-800 bg-red-50 border border-red-200 rounded px-2 py-1">The check failed: {run.error}</div>}

          {run?.state === 'DONE' && s && (
            <>
              <div className="text-[11px] text-gray-600">
                Pick-bin stock = closing snapshot <b>{s.stock_asof}</b> (today's picks / putaways are not in it) ·
                listing (MARC): {s.sap_checked ? <b>read live from SAP {s.sap_env}</b> : <b className="text-amber-700">{s.sap_note || 'not checked'}</b>}
              </div>
              <GhTable id="verdict" prefsPrefix={PREFS} exportPage={PAGE} slim fit compact rows={perBdc} columns={verdictCols}
                rowKey={r => r.bdc_no} maxHeight="24vh" totals={sum(['lines', 'qty', 'err_lines', 'err_qty', 'warn_lines', 'cut_qty'])} />
              <div className="flex flex-wrap gap-1.5">
                {(s.checks || []).map(c => (c.checked === false
                  ? <div key={c.code} title="SAP was not read in this check" className="bg-gray-50 border border-dashed border-gray-300 rounded-lg px-3 py-2 min-w-[140px]">
                      <div className="text-[11px] text-gray-500">{c.title}</div><div className="text-[11px] text-gray-400">not checked</div></div>
                  : c.lines > 0 && (
                    <Kpi key={c.code} label={c.title} value={<Fig v={c.lines} />} tone={c.level === 'ERROR' ? 'text-red-700' : 'text-amber-700'}
                      sub={<>lines · <Fig v={c.qty} /> pcs · {c.fix_by}</>} active={focus?.check === c.code}
                      tip={`${c.level}: ${(checks.find(x => x.code === c.code) || {}).sap_says || ''} — click to see these lines`}
                      onClick={() => show(focus?.check === c.code ? null : { check: c.code, label: c.title })} />)))}
                {(s.checks || []).every(c => !c.lines) && <div className="text-green-700 font-semibold">No problem found in these BDCs.</div>}
              </div>

              <div className="flex items-center gap-1 border-b border-gray-200">
                {TABS.map(([k, label]) => {
                  const n = k === 'issues' ? (issues || []).length : fixCount(k)
                  return (
                    <button key={k} onClick={() => setTab(k)}
                      className={`px-2.5 py-1 text-xs border-b-2 -mb-px ${tab === k ? 'border-indigo-600 text-indigo-700 font-bold' : 'border-transparent text-gray-600 hover:text-gray-900'}`}>
                      {label} <span className="text-gray-400">{n.toLocaleString('en-IN')}</span>
                    </button>
                  )
                })}
              </div>
              {issues == null && <div className="text-gray-500">Reading the issues…</div>}
              {issues != null && tab === 'issues' && (
                <>
                  {focus && (
                    <div className="flex items-center gap-2 text-indigo-800 bg-indigo-50 border border-indigo-200 rounded px-2 py-1">
                      Showing: <b>{focus.label}</b> ({shownIssues.length.toLocaleString('en-IN')} rows)
                      <button className="underline" onClick={() => setFocus(null)}>show all</button>
                    </div>
                  )}
                  <GhTable id="issues" prefsPrefix={PREFS} exportPage={PAGE} compact rows={shownIssues} columns={issueCols}
                    rowKey={r => r.id} maxHeight="60vh" csvName={canExport ? `BDC_CHECK_${runId}_issues` : undefined}
                    defaultHidden={['stock_qty', 'sap_qty']}
                    totals={shown => ({ ...sum(['qty'])(shown), bdc_no: `${shown.length.toLocaleString('en-IN')} rows` })}
                    emptyText="No issue" />
                </>
              )}
              {issues != null && tab !== 'issues' && (
                <GhTable id={`fix_${tab}`} prefsPrefix={PREFS} exportPage={PAGE} compact rows={fix?.[tab] || []} columns={fixCols[tab]}
                  rowKey={r => `${r.article_number || r.st_cd}|${r.plant || r.src_rdc || ''}|${r.check_code || ''}`} maxHeight="60vh"
                  csvName={canExport ? `BDC_CHECK_${runId}_${tab}` : undefined}
                  totals={sum(['store_count', 'lines', 'qty', 'short_qty'])} emptyText="Nothing to fix here" />
              )}
            </>
          )}
        </div>
      )}

      {/* 3. past checks */}
      <details className="bg-white border border-gray-200 rounded-lg p-2" open={!runId}>
        <summary className="cursor-pointer font-bold text-gray-700">Past checks ({runs.length})</summary>
        <div className="mt-2">
          <GhTable id="runs" prefsPrefix={PREFS} exportPage={PAGE} slim fit compact rows={runs} columns={runCols}
            rowKey={r => r.run_id} maxHeight="30vh" defaultSort={{ key: 'run_id', dir: 'desc' }} emptyText="No check yet" />
        </div>
      </details>
    </div>
  )
}
