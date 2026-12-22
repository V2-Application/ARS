/**
 * Reports › CONT% Plan — upload plans from a file (backend services/cont_plan.py
 * template / read_upload / check_upload / commit_upload). Works like a Data Management
 * upload: only what is in the file changes, nothing is deleted.
 *
 *   1 Download  the live plans of the MAJ_CATs picked (search, click, paste a list, or All)
 *               exactly as the plan table holds them: wide (a column per value, CONT in %),
 *               long (VALUE, CONT_PCT) or the table's own columns (CONT as 0.30); wide / long
 *               rows carry their GRID; over a million rows it comes as Plans 1, Plans 2 …
 *               Box 1's grid is for the download only.
 *   2 Check     the filled file (every Plans sheet, up to 200 MB) is read and checked, nothing
 *               written. A blank cell keeps today's value, '-' sets 0%, a number sets it. Each
 *               plan: Ready / Made 100% / No change (left out) / Skipped (store code not 4
 *               letters) / Error with why. Its grid is its own: from the file (GRID column, the
 *               table layout's value column, a template's name), or chosen — a file of another
 *               grid is refused. The screen lists problems first (1,000 at most); the full
 *               check downloads as Excel.
 *               Source (2026-12-04): a file, or a Get Data job's table (Get Data › Sync Jobs loads
 *               a Snowflake table / view into Rep_Data; "Run the job now" fetches it fresh) — read
 *               exactly like a file. Blank cell (2026-12-04): keeps today's value, or sets 0% (the
 *               row is the whole plan; a row with no number at all is left alone). The No change
 *               tile lists its plans with why; DIFF / MAX MOVE show the difference of each change.
 *               Source "Monthly plan (Get Data)" (2026-12-04, through Get Data 2026-12-07): a grid's
 *               monthly plan as its Get Data job loaded it from Snowflake (CONT% Plan › Monthly plans),
 *               one month — each row the whole plan (a value it does not list → 0%); only the user's
 *               data scope is read.
 *   3 Draft     the plans that change (up to 5,000; a monthly plan up to a whole grid) go into a
 *               new draft request; the maker submits it and it is approved like any other
 * Full screen (2026-12-04): the window takes the whole screen (button or Esc to leave it).
 * Access: Upload plans (UPLOAD) — the backend checks it on the template and the upload; running a
 * Get Data job needs Get Data › Sync Jobs › Run (the Get Data API checks it).
 */
// access: export-open — the template and check downloads sit behind can(PAGE, 'UPLOAD') (the page opens this window only then)
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { X, Upload, Download, Loader2, FileSpreadsheet, ListChecks, Search, Maximize2, Minimize2, Database, Play, RefreshCw, Snowflake } from 'lucide-react'
import toast from 'react-hot-toast'
import { contPlanAPI, getDataAPI, saveBlob } from '../services/api'
import { GhTable, Kpi, fmt } from '@/components/reports/GhTable'
import { fmtDateTime, fmtAgo } from '../utils/istTime'

const PAGE = 'PAGE_CONT_PLAN'
const PREFS = 'contPlan.table.'
const ROW_TONE = {
  READY: 'bg-emerald-50 text-emerald-800', FIXED: 'bg-sky-50 text-sky-800', SAME: 'bg-gray-100 text-gray-500',
  SKIPPED: 'bg-amber-50 text-amber-800', ERROR: 'bg-rose-50 text-rose-800',
}
const ROW_TEXT = { READY: 'Ready', FIXED: 'Made 100%', SAME: 'No change', SKIPPED: 'Skipped', ERROR: 'Error' }
const FIX_TEXT = {
  none: 'No — a plan not 100% is an error',
  proportional: 'Yes — proportionally (0.01% steps)',
  largest: 'Yes — the difference on its biggest value',
}
const LAYOUT_TEXT = {
  wide: ['Wide (recommended)', 'a column per value, CONT in % — one row per store × MAJ_CAT, easiest to edit in Excel'],
  long: ['Long', 'one row per value: VALUE, CONT_PCT — suits a Snowflake / Get Data table'],
  table: ['Same as the table', 'the plan table\'s own columns, CONT as 0.30'],
}
const BLANK_TEXT = {
  keep: 'Keeps today\'s value',
  zero: 'Sets 0% — the row is the whole plan',
}
const SRC_TEXT = { file: 'A file', sf: 'Monthly plan (Get Data)', gd: 'A Get Data job' }
const monthLabel = (iso) => {
  const [y, m] = String(iso || '').split('-').map(Number)
  return y && m ? `${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][m - 1]}-${y}` : String(iso || '')
}

/* Source "Monthly plan (Get Data)": a grid's monthly plan as its Get Data job loaded it from Snowflake (CONT% Plan ›
   Monthly plans), one month — the month's column of the wide table */
function SfSource({ links, grid, setGrid, months, month, setMonth, mcText, setMcText }) {
  const lk = (links || []).find(x => x.GRID === grid)
  const usable = (links || []).filter(x => x.GRID_OK && x.JOB)
  const j = lk?.JOB
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2 text-gray-600">
        <label className="flex items-center gap-1">Grid
          <select value={grid} onChange={e => setGrid(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1" aria-label="Grid of the monthly plan">
            <option value="">{links ? `Pick a grid (${usable.length} with a Get Data job)` : 'Reading the links…'}</option>
            {usable.map(x => <option key={x.GRID} value={x.GRID}>{x.GRID} — {x.JOB.TARGET_TABLE}</option>)}
          </select>
        </label>
        <label className="flex items-center gap-1">Month
          <select value={month} onChange={e => setMonth(e.target.value)} disabled={!months?.length} className="border border-gray-300 rounded px-1.5 py-1" aria-label="Month of the plan">
            {!months && <option value="">{grid ? 'Reading the months…' : '—'}</option>}
            {(months || []).map(x => <option key={x.MONTH} value={x.MONTH.slice(0, 7)}>{monthLabel(x.MONTH)}{x.NOW ? ' (this month)' : ''}{x.FILLED === 0 ? ' — no numbers' : ''}</option>)}
          </select>
        </label>
      </div>
      {j && (
        <table className="w-full text-[11px] border border-gray-200 rounded">
          <tbody className="divide-y divide-gray-100">
            <tr><td className="px-2 py-0.5 text-gray-500 w-28">Get Data job</td><td className="px-2 py-0.5"><b>{j.JOB_NAME}</b> (#{j.JOB_ID}) → <span className="font-mono">{j.TARGET_TABLE}</span></td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">Last load</td><td className="px-2 py-0.5">
              {j.LOAD_ID ? <>run #{j.LOAD_ID} · {fmtDateTime(j.LOADED_AT, { seconds: false })} ({fmtAgo(j.LOADED_AT)}) · {fmt(j.LOADED_ROWS)} rows</> : <span className="text-amber-700">never loaded — the Get Data job loads it on its schedule (Get Data › Sync Jobs)</span>}
              {j.RUNNING && <span className="text-sky-700"> · loading now (run #{j.RUN_NOW}) — the last load is read until it ends</span>}</td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">From Snowflake</td><td className="px-2 py-0.5 font-mono break-all">{j.SOURCE_OBJECT}</td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">Reads as</td><td className="px-2 py-0.5">This month only — a row per store × MAJ_CAT, Wide or Long as the table holds it, read from Rep_Data (seconds for a whole grid)</td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">After each load</td><td className="px-2 py-0.5">{lk.ON_LOAD ? lk.MODE_TEXT : 'Off — by hand only'}
              {lk.LAST_RUN ? ` · last update #${lk.LAST_RUN.RUN_ID} ${String(lk.LAST_RUN.STATUS).toLowerCase()}` : ''}</td></tr>
          </tbody>
        </table>
      )}
      {!usable.length && links && <div className="text-[11px] text-amber-700">No grid has a Get Data job for its monthly plan yet — an admin sets them up in CONT% Plan › Monthly plans.</div>}
      {lk && (
        <label className="flex items-center gap-1 text-gray-600">Only MAJ_CATs
          <input value={mcText} onChange={e => setMcText(e.target.value)} placeholder="blank = every MAJ_CAT of the month; paste a list to check a part"
            className="flex-1 border border-gray-300 rounded px-1.5 py-1" aria-label="Only these MAJ_CATs (monthly plan)" />
        </label>
      )}
      <div className="text-[11px] text-gray-500">Each row of the month is the <b>whole plan</b>: a value of today's plan the month does not list becomes 0%.</div>
    </div>
  )
}

/* a Get Data job's last load / run in one line */
const gdState = (j) => {
  if (!j) return ''
  if (j.LOCK_RUN_ID) return `running now (run #${j.LOCK_RUN_ID}${j.RUN_STEP ? ` · ${j.RUN_STEP}` : ''})`
  if (!j.LAST_RUN_AT) return 'never run'
  return `last run ${fmtDateTime(j.LAST_RUN_AT, { seconds: false })} (${fmtAgo(j.LAST_RUN_AT)}) · ${j.LAST_STATUS || '—'}`
    + (j.LAST_ROWS != null ? ` · ${fmt(j.LAST_ROWS)} rows` : '')
}

/* Source "A Get Data job": pick a job whose table holds plans, see what it holds, run it fresh, pick MAJ_CATs */
function GdSource({ jobs, loading, jobId, setJobId, mcText, setMcText, onReload }) {
  const j = (jobs || []).find(x => String(x.JOB_ID) === String(jobId))
  const [run, setRun] = useState(null)                  // the run this window started / follows
  const usable = (jobs || []).filter(x => x.SURE)
  const maybe = (jobs || []).filter(x => x.PLANS && !x.SURE)       // ST_CD + MAJ_CAT, wide, no GRID: may be stock etc.
  const other = (jobs || []).filter(x => !x.PLANS)
  useEffect(() => {                                      // a job already running: follow it
    setRun(j?.LOCK_RUN_ID ? { id: j.LOCK_RUN_ID, STATUS: 'running', STEP: j.RUN_STEP } : null)
  }, [jobId])                                            // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!run || run.STATUS !== 'running') return undefined
    const t = setTimeout(async () => {
      try {
        const d = (await getDataAPI.getRun(run.id)).data.data
        setRun({ id: run.id, ...d })
        if (d.STATUS !== 'running') {
          onReload()
          if (d.STATUS === 'success') toast.success(`Run #${run.id} done — ${fmt(d.ROWS_LOADED ?? d.TARGET_ROWS_AFTER)} rows loaded. Check it now.`, { duration: 6000 })
          else toast.error(`Run #${run.id} ${d.STATUS}${d.MESSAGE ? ` — ${d.MESSAGE}` : ''}`, { duration: 10000 })
        }
      } catch {
        setRun(r => ({ ...r }))                          // try again on the next tick
      }
    }, 3000)
    return () => clearTimeout(t)
  }, [run]) // eslint-disable-line react-hooks/exhaustive-deps
  const runNow = async () => {
    try {
      const r = await getDataAPI.runJob(j.JOB_ID)
      setRun({ id: r.data.data.run_id, STATUS: 'running', STEP: 'Queued' })
      toast.success(`${r.data.message} — fetching ${j.SOURCE_OBJECT} from Snowflake`)
    } catch (e) {
      toast.error(e?.response?.data?.detail || e.message || 'Could not start the job', { duration: 8000 })
    }
  }
  const running = run?.STATUS === 'running'
  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1 text-gray-600">
        <label className="flex items-center gap-1 flex-1 min-w-0">Job
          <select value={jobId} onChange={e => setJobId(e.target.value)} className="flex-1 min-w-0 border border-gray-300 rounded px-1.5 py-1" aria-label="Get Data job">
            <option value="">{loading ? 'Reading the Get Data jobs…' : `Pick a job (${usable.length} load a plan table)`}</option>
            {usable.length > 0 && <optgroup label="Plan tables (long, the table's layout, or wide with GRID)">
              {usable.map(x => <option key={x.JOB_ID} value={x.JOB_ID}>{x.JOB_NAME} — {x.TARGET_TABLE}{x.GRID ? ` · ${x.GRID}` : ''}</option>)}
            </optgroup>}
            {maybe.length > 0 && <optgroup label="Other tables with ST_CD + MAJ_CAT (read as wide — choose the grid)">
              {maybe.map(x => <option key={x.JOB_ID} value={x.JOB_ID}>{x.JOB_NAME} — {x.TARGET_TABLE} · {x.VALUE_COUNT} columns</option>)}
            </optgroup>}
            {other.length > 0 && <optgroup label="Not plan tables">
              {other.map(x => <option key={x.JOB_ID} value={x.JOB_ID} disabled>{x.JOB_NAME} — {x.WHY}</option>)}
            </optgroup>}
          </select>
        </label>
        <button type="button" onClick={onReload} title="Read the jobs again" className="p-1 rounded border border-gray-300 hover:bg-gray-50">
          <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
        </button>
      </div>
      {j && !j.SURE && (
        <div className="text-[11px] text-amber-700">This table has no GRID column and no VALUE / CONT columns — every other column is read as a value.
          Choose its grid below; a stock or other ST_CD × MAJ_CAT table shows up as errors ("is the file for another grid?").</div>
      )}
      {!loading && jobs && !usable.length && (
        <div className="text-[11px] text-amber-700">No Get Data job loads a table with ST_CD and MAJ_CAT yet — make one in Get Data › Sync Jobs
          (a Snowflake view of the new plans: wide, long or the plan table's columns), run it, then pick it here.</div>
      )}
      {j && (
        <table className="w-full text-[11px] border border-gray-200 rounded">
          <tbody className="divide-y divide-gray-100">
            <tr><td className="px-2 py-0.5 text-gray-500 w-28">Snowflake</td><td className="px-2 py-0.5 font-mono break-all">{j.SOURCE_OBJECT}</td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">Rep_Data table</td><td className="px-2 py-0.5 font-mono">{j.TARGET_TABLE}</td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">Reads as</td><td className="px-2 py-0.5">
              {LAYOUT_TEXT[j.LAYOUT]?.[0].replace(' (recommended)', '') || '—'}
              {j.GRID ? ` · grid ${j.GRID}` : j.GRID_COL ? ' · grid from its GRID column' : ' · grid: choose below'}
              {j.LAYOUT === 'wide' && j.VALUE_COUNT ? ` · ${fmt(j.VALUE_COUNT)} value columns (${j.VALUES.slice(0, 8).join(', ')}${j.VALUE_COUNT > 8 ? ' …' : ''})` : ''}
            </td></tr>
            <tr><td className="px-2 py-0.5 text-gray-500">Load</td><td className={`px-2 py-0.5 ${j.LAST_STATUS && j.LAST_STATUS !== 'success' && !j.LOCK_RUN_ID ? 'text-amber-700' : ''}`}>
              {running ? `running now — run #${run.id}${run.STEP ? ` · ${run.STEP}` : ''}${run.ROWS_LOADED ? ` · ${fmt(run.ROWS_LOADED)} rows` : ''}` : gdState(j)}
              {j.LAST_STATUS && j.LAST_STATUS !== 'success' && !running && <span> — the table holds the last good load</span>}
            </td></tr>
          </tbody>
        </table>
      )}
      {j && (
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" disabled={running} onClick={runNow}
            className="flex items-center gap-1 px-2 py-1 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-40">
            {running ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />} {running ? 'Fetching from Snowflake…' : 'Run the job now (fresh from Snowflake)'}
          </button>
          <span className="text-[11px] text-gray-400">or check what it last loaded</span>
        </div>
      )}
      {j && (
        <label className="flex items-center gap-1 text-gray-600">Only MAJ_CATs
          <input value={mcText} onChange={e => setMcText(e.target.value)} placeholder="blank = every MAJ_CAT in the table; paste a list to check a part"
            className="flex-1 border border-gray-300 rounded px-1.5 py-1" aria-label="Only these MAJ_CATs" />
        </label>
      )}
    </div>
  )
}

/* the detail of an error that came back as a blob (the template / check downloads) */
const blobDetail = async (e) => {
  try { return JSON.parse(await e.response.data.text()).detail } catch { return null }
}

/* the grid a template's file name says: cont_plan_<GRID>_… (the longest grid name that fits) */
const gridOfName = (name, grids) => {
  const n = String(name || '').toUpperCase()
  return grids.map(x => x.GRID).filter(gn => n.startsWith(`CONT_PLAN_${gn}_`) || n.startsWith(`CONT_PLAN_${gn}.`))
    .sort((a, b) => b.length - a.length)[0] || ''
}

/* MAJ_CATs of a grid: type to search, click to tick, paste a list (Excel column, commas), or All */
function MajCatPicker({ grid, value, onChange, onTotal }) {
  const [list, setList] = useState(null)
  const [q, setQ] = useState('')
  const [open, setOpen] = useState(false)
  const [notFound, setNotFound] = useState([])
  const box = useRef(null)
  useEffect(() => {
    setList(null)
    setNotFound([])
    onTotal(0)
    contPlanAPI.majcats(grid).then(r => {
      const l = r.data.data
      setList(l)
      onTotal(l.length)
      const k = new Set(l.map(m => m.MAJ_CAT))
      onChange(v => v.filter(x => k.has(x)))           // keep what this grid has
    }).catch(() => setList([]))
  }, [grid])                                           // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!open) return undefined
    const off = (e) => { if (box.current && !box.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', off)
    return () => document.removeEventListener('mousedown', off)
  }, [open])
  const known = useMemo(() => new Set((list || []).map(m => m.MAJ_CAT)), [list])
  const sel = new Set(value)
  const shown = (list || []).filter(m => !q || m.MAJ_CAT.includes(q.trim().toUpperCase())).slice(0, 400)
  const all = !!list?.length && value.length === list.length
  const toggle = (m) => onChange(v => (v.includes(m) ? v.filter(x => x !== m) : [...v, m]))
  const paste = (txt) => {
    const codes = [...new Set(String(txt).toUpperCase().split(/[\s,;|]+/).map(s => s.trim()).filter(Boolean))]
    if (codes.length < 2) return false                 // one word: a search
    const good = codes.filter(c => known.has(c))
    onChange(v => [...new Set([...v, ...good])])
    setNotFound(codes.filter(c => !known.has(c)))
    setQ('')
    toast.success(`${good.length} MAJ_CAT${good.length === 1 ? '' : 's'} added from the paste`)
    return true
  }
  return (
    <div className="space-y-1 min-w-0" ref={box}>
      <div className="flex items-center gap-1">
        <div className="relative flex-1 min-w-[180px]">
          <Search size={12} className="absolute left-2 top-1.5 text-gray-400" />
          <input value={q} onChange={e => { setQ(e.target.value); setOpen(true) }} onFocus={() => setOpen(true)}
            onPaste={e => { if (paste(e.clipboardData.getData('text'))) e.preventDefault() }}
            onKeyDown={e => { if (e.key === 'Enter' && shown[0]) { e.preventDefault(); toggle(shown[0].MAJ_CAT); setQ('') } }}
            placeholder={list ? `Search, click or paste MAJ_CATs (${fmt(list.length)})` : 'Reading the MAJ_CATs…'}
            className="w-full border border-gray-300 rounded pl-6 pr-2 py-1" aria-label="MAJ_CATs to download" />
          {open && list && (
            <div className="absolute z-20 mt-1 w-full max-h-56 overflow-auto bg-white border border-gray-200 rounded shadow-lg">
              {shown.map(m => (
                <label key={m.MAJ_CAT} className={`flex items-center gap-1.5 px-2 py-1 cursor-pointer hover:bg-indigo-50 ${sel.has(m.MAJ_CAT) ? 'bg-indigo-50/60' : ''}`}>
                  <input type="checkbox" checked={sel.has(m.MAJ_CAT)} onChange={() => toggle(m.MAJ_CAT)} />
                  <span className="font-mono">{m.MAJ_CAT}</span>
                  <span className="ml-auto text-gray-400">{fmt(m.PLANS)} plans{m.NOT_100 ? ` · ${fmt(m.NOT_100)} not 100%` : ''}</span>
                </label>
              ))}
              {!shown.length && <div className="px-2 py-1.5 text-gray-400">No MAJ_CAT matches "{q}".</div>}
            </div>
          )}
        </div>
        <button type="button" disabled={!list?.length} onClick={() => onChange(all ? [] : list.map(m => m.MAJ_CAT))}
          className="px-2 py-1 rounded border border-gray-300 hover:bg-gray-50 whitespace-nowrap disabled:opacity-40">
          {all ? 'Clear all' : `All${list ? ` (${fmt(list.length)})` : ''}`}
        </button>
      </div>
      {value.length > 0 && (
        <div className="flex flex-wrap items-center gap-1">
          {all ? <span className="px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-800 font-semibold">All {fmt(value.length)} MAJ_CATs</span>
            : value.slice(0, 12).map(m => (
              <span key={m} className="flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-800 font-mono">
                {m}<button type="button" onClick={() => toggle(m)} aria-label={`Remove ${m}`}><X size={10} /></button>
              </span>
            ))}
          {!all && value.length > 12 && <span className="text-gray-500">+{fmt(value.length - 12)} more</span>}
          {!all && <button type="button" onClick={() => onChange([])} className="text-gray-500 hover:underline">clear</button>}
        </div>
      )}
      {notFound.length > 0 && <div className="text-[11px] text-amber-700">Not in {grid}: {notFound.slice(0, 10).join(', ')}{notFound.length > 10 ? ` +${notFound.length - 10}` : ''}</div>}
    </div>
  )
}

export default function UploadModal({ grids, grid: grid0, mc, onClose, onDone }) {
  const [dlGrid, setDlGrid] = useState(grid0 || grids[0]?.GRID || '')     // box 1: the file to download
  const [upGrid, setUpGrid] = useState('')                                 // box 2: '' = the grid the file says
  const [mcs, setMcs] = useState(mc ? [String(mc).toUpperCase()] : [])
  const [layout, setLayout] = useState('wide')
  const [file, setFile] = useState(null)
  const [fix, setFix] = useState('none')
  const [blank, setBlank] = useState('keep')
  const [allowNew, setAllowNew] = useState(false)
  const [allowUnlisted, setAllowUnlisted] = useState(false)
  const [busy, setBusy] = useState('')
  const [res, setRes] = useState(null)
  const [show, setShow] = useState('')
  const [full, setFull] = useState(false)
  const [src, setSrc] = useState('file')                 // file | sf (a Snowflake month) | gd (a Get Data job's table)
  const [jobs, setJobs] = useState(null)
  const [jobsBusy, setJobsBusy] = useState(false)
  const [jobId, setJobId] = useState('')
  const [mcText, setMcText] = useState('')
  const [links, setLinks] = useState(null)               // sf: the grid → view links
  const [sfGrid, setSfGrid] = useState('')
  const [months, setMonths] = useState(null)
  const [month, setMonth] = useState('')
  const job = (jobs || []).find(x => String(x.JOB_ID) === String(jobId))
  const nameGrid = src === 'gd' ? (job?.GRID || '') : src === 'sf' ? sfGrid : file ? gridOfName(file.name, grids) : ''
  const g = grids.find(x => x.GRID === (res?.grid || (src === 'sf' ? sfGrid : upGrid || nameGrid)))
  const [total, setTotal] = useState(0)

  useEffect(() => {
    const onKey = (e) => {
      if (e.key !== 'Escape') return
      e.stopPropagation()
      if (full) setFull(false); else onClose()          // full screen: Esc leaves it first
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [onClose, full])
  const loadJobs = useCallback(() => {
    setJobsBusy(true)
    contPlanAPI.gdJobs().then(r => setJobs(r.data.data))
      .catch(e => { setJobs([]); toast.error(e?.response?.data?.detail || 'Could not read the Get Data jobs', { duration: 8000 }) })
      .finally(() => setJobsBusy(false))
  }, [])
  useEffect(() => { if (src === 'gd' && jobs === null) loadJobs() }, [src, jobs, loadJobs])
  useEffect(() => {                                      // sf: the links once; the grid open on the page if it is linked
    if (src !== 'sf' || links !== null) return
    contPlanAPI.sfLinks().then(r => {
      const l = r.data.data.links
      setLinks(l)
      const ok = l.filter(x => x.GRID_OK && x.JOB)
      setSfGrid(s => s || (ok.find(x => x.GRID === grid0) || ok[0])?.GRID || '')
    }).catch(e => { setLinks([]); toast.error(e?.response?.data?.detail || 'Could not read the monthly plan links', { duration: 8000 }) })
  }, [src, links, grid0])
  useEffect(() => {                                      // sf: the months the grid's Get Data table holds, this month first choice
    if (src !== 'sf' || !sfGrid) return
    setMonths(null)
    contPlanAPI.sfMonths(sfGrid).then(r => {
      const now = r.data.data.now
      const ms = r.data.data.months.map(x => ({ ...x, NOW: x.MONTH === now }))
      setMonths(ms)
      setMonth((ms.find(x => x.NOW) || ms.find(x => x.MONTH >= now) || ms[0])?.MONTH.slice(0, 7) || '')
    }).catch(e => { setMonths([]); toast.error(e?.response?.data?.detail || 'Could not read the months of the monthly plan', { duration: 8000 }) })
  }, [src, sfGrid])
  useEffect(() => { if (src === 'sf') setAllowNew(true) }, [src])                 // a monthly plan names new vendors / sizes
  useEffect(() => { setRes(null); setShow('') }, [upGrid, file, fix, blank, allowNew, allowUnlisted, src, jobId, mcText, sfGrid, month])   // a draft is made from the check shown

  const download = async () => {
    if (!mcs.length) { toast.error('Pick one or more MAJ_CATs (or All)'); return }
    setBusy('tpl')
    try {
      const all = total > 0 && mcs.length === total
      saveBlob(await contPlanAPI.template(dlGrid, all ? '*' : mcs.join(','), layout), `cont_plan_${dlGrid}.xlsx`)
    } catch (e) {
      toast.error((await blobDetail(e)) || 'Could not make the file', { duration: 8000 })
    } finally {
      setBusy('')
    }
  }
  const pickFile = (f) => {
    setFile(f)
    setUpGrid('')                                        // a new file: its own grid again
  }
  const form = (commit) => {
    const fd = new FormData()
    if (src === 'gd') {
      fd.append('job_id', jobId)
      fd.append('maj_cat', mcText)
    } else if (src === 'sf') {
      fd.append('month', month)
      fd.append('maj_cat', mcText)
    } else {
      fd.append('file', file)
    }
    fd.append('grid', src === 'sf' ? sfGrid : commit && res ? res.grid : upGrid) // the draft goes to the grid the check used
    fd.append('fix', fix)
    if (src !== 'sf') fd.append('blank', blank)          // a Snowflake row is the whole plan (blank = 0%)
    fd.append('allow_new', allowNew ? 'true' : 'false')
    fd.append('allow_unlisted', allowUnlisted ? 'true' : 'false')
    fd.append('commit', commit ? 'true' : 'false')
    return fd
  }
  const send = async (commit) => {
    setBusy(commit ? 'commit' : 'check')
    try {
      const r = await (src === 'gd' ? contPlanAPI.uploadGd : src === 'sf' ? contPlanAPI.uploadSf : contPlanAPI.upload)(form(commit))
      toast.success(r.data.message, { duration: 6000 })
      if (commit && r.data.data.request) { onDone(r.data.data.request); return }
      setRes(r.data.data)
      setShow('')
    } catch (e) {
      toast.error(e?.response?.data?.detail || (src === 'gd' ? 'Could not read the job\'s table' : src === 'sf' ? 'Could not read the month from Snowflake' : 'Could not read the file'), { duration: 8000 })
    } finally {
      setBusy('')
    }
  }
  const report = async () => {
    const fd = form(false)
    fd.set('grid', res.grid)
    fd.append('report', 'true')
    setBusy('report')
    try {
      saveBlob(await (src === 'gd' ? contPlanAPI.uploadGdReport : src === 'sf' ? contPlanAPI.uploadSfReport : contPlanAPI.uploadReport)(fd),
        `cont_plan_check_${res.grid}.xlsx`)
    } catch (e) {
      toast.error((await blobDetail(e)) || 'Could not make the check file', { duration: 8000 })
    } finally {
      setBusy('')
    }
  }

  const sm = res?.summary
  const changed = sm ? sm.CHANGED : 0
  const tooMany = sm ? changed > sm.MAX_PLANS : false
  const canCheck = src === 'gd' ? !!job?.PLANS && !job?.LOCK_RUN_ID : src === 'sf' ? !!sfGrid && !!month : !!file
  // '' = the plans to look at (no-change plans aside); CHANGED = Ready + Made 100%; a status = its plans
  const rows = useMemo(() => (res?.rows || []).filter(r => (
    show === '' ? r.STATUS !== 'SAME' : show === 'CHANGED' ? (r.STATUS === 'READY' || r.STATUS === 'FIXED')
      : show === 'DATED' ? !!r.DATED : r.STATUS === show
  )), [res, show])
  const pctCell = (v, ok) => (v == null ? '' : <span className={ok ? 'text-emerald-700' : 'text-rose-700 font-semibold'}>{v}%</span>)
  const cols = [
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold text-gray-800">{r.ST_CD}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'STATUS', label: 'STATUS', value: r => ROW_TEXT[r.STATUS],
      render: r => <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold whitespace-nowrap ${ROW_TONE[r.STATUS]}`}>{ROW_TEXT[r.STATUS]}</span> },
    ...(g?.SIZE ? [] : [
      { key: 'TOTAL_TODAY', label: 'TOTAL TODAY', align: 'right', value: r => r.TOTAL_TODAY,
        render: r => pctCell(r.TOTAL_TODAY, Math.abs((r.TOTAL_TODAY ?? 100) - 100) < 0.05) },
      { key: 'TOTAL', label: 'TOTAL AFTER', align: 'right', value: r => r.TOTAL,
        render: r => pctCell(r.TOTAL, Math.abs((r.TOTAL ?? 100) - 100) < 0.05) },
    ]),
    { key: 'MOVED', label: 'VALUES MOVED', align: 'right', value: r => r.MOVED, render: r => (r.MOVED ? r.MOVED : '') },
    { key: 'MAX_MOVE', label: 'MAX MOVE (PTS)', align: 'right', value: r => r.MAX_MOVE, render: r => (r.MAX_MOVE ? r.MAX_MOVE : '') },
    { key: 'CHANGES', label: 'CHANGES (TODAY → AFTER, %)', w: 320,
      render: r => <span className="font-mono text-[11px]">{r.CHANGES || '—'}</span> },
    { key: 'DIFF', label: 'DIFFERENCE (AFTER − TODAY, PTS)', w: 260,
      render: r => <span className="font-mono text-[11px]">{r.DIFF || '—'}</span> },
    { key: 'NOTE', label: 'NOTE', w: 340 },
  ]
  // a count opens its rows; 0 opens nothing (Table Standard 7.7)
  const kpi = (k, label, tone, sub) => {
    const n = k === 'CHANGED' ? changed : sm[k]
    return (
      <Kpi label={label} value={fmt(n)} tone={tone} sub={sub}
        active={show === k} onClick={n > 0 ? () => setShow(s => (s === k ? '' : k)) : undefined} />
    )
  }
  const what = src === 'gd' ? 'job\'s table' : src === 'sf' ? 'month' : 'file'

  return (
    <div className={`fixed inset-0 z-[80] bg-black/30 flex items-center justify-center ${full ? '' : 'p-4'}`} onClick={onClose}>
      <div className={`bg-white shadow-2xl w-full flex flex-col ${full ? 'h-full max-w-none rounded-none' : 'max-w-6xl max-h-[92vh] rounded-lg'}`}
        onClick={e => e.stopPropagation()}>
        <div className="flex flex-wrap items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <Upload size={15} className="text-indigo-600" />
          <span className="font-semibold text-gray-800 text-sm">Upload plans</span>
          <span className="text-gray-500">The plans a file (or a grid's monthly plan, or a Get Data job's table) changes become a draft request — nothing changes until it is submitted and approved.</span>
          <div className="flex-1" />
          <button onClick={() => setFull(f => !f)} title={full ? 'Leave full screen (Esc)' : 'Full screen'}
            className="flex items-center gap-1 px-2 py-1 rounded border border-gray-300 hover:bg-gray-50 text-gray-600">
            {full ? <Minimize2 size={12} /> : <Maximize2 size={12} />} {full ? 'Exit full screen' : 'Full screen'}
          </button>
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="px-4 py-3 overflow-auto space-y-3 text-xs flex-1 min-h-0">
          <div className="grid gap-3 md:grid-cols-2">
            <div className="rounded border border-gray-200 p-3 space-y-2">
              <div className="font-semibold text-gray-700">1 · Download the plans <span className="font-normal text-gray-400">(only for downloading)</span></div>
              <label className="flex items-center gap-1 text-gray-600">Grid to download
                <select value={dlGrid} onChange={e => setDlGrid(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1">
                  {grids.map(x => <option key={x.GRID} value={x.GRID}>{x.GRID}</option>)}
                </select>
              </label>
              <MajCatPicker grid={dlGrid} value={mcs} onChange={setMcs} onTotal={setTotal} />
              <div className="space-y-0.5 text-gray-700">
                {Object.entries(LAYOUT_TEXT).map(([k, [t, d]]) => (
                  <label key={k} className="flex items-center gap-1"><input type="radio" checked={layout === k} onChange={() => setLayout(k)} />
                    <b className="font-semibold">{t}</b> <span className="text-gray-500">— {d}</span></label>
                ))}
              </div>
              <button disabled={!!busy || !dlGrid || !mcs.length} onClick={download}
                className="flex items-center gap-1 px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-40">
                {busy === 'tpl' ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />} Download {dlGrid} plans
              </button>
              <p className="text-[11px] text-gray-500">Exactly what the plan table holds (CO and every store). Over a million rows the file comes as sheets Plans 1, Plans 2 … — upload it as it is.</p>
              <p className="text-[11px] text-gray-500"><b>Which layout to upload?</b> Any of the three — ARS reads the layout from the columns. Use <b>Wide</b> for Excel edits;
                a Snowflake view behind a Get Data job is easiest as <b>Long</b> (ST_CD, MAJ_CAT, VALUE, CONT_PCT, and GRID) or the plan table's own columns.
                The monthly CONT plans in Snowflake need no file: pick <b>Monthly plan (Get Data)</b> in box 2 — loaded by a Get Data job per grid, a whole grid in seconds.</p>
            </div>
            <div className="rounded border border-gray-200 p-3 space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-gray-700">2 · Check the new plans from</span>
                <div className="inline-flex rounded border border-gray-300 overflow-hidden" role="radiogroup" aria-label="Source of the new plans">
                  {Object.entries(SRC_TEXT).map(([k, t]) => (
                    <button key={k} type="button" role="radio" aria-checked={src === k} onClick={() => { setSrc(k); setUpGrid('') }}
                      className={`flex items-center gap-1 px-2 py-1 ${src === k ? 'bg-indigo-600 text-white' : 'bg-white text-gray-700 hover:bg-gray-50'}`}>
                      {k === 'gd' ? <Database size={12} /> : k === 'sf' ? <Snowflake size={12} /> : <FileSpreadsheet size={12} />} {t}
                    </button>
                  ))}
                </div>
              </div>
              {src === 'file' && (
                <label className="flex items-center gap-2 text-gray-600">
                  <FileSpreadsheet size={14} className="text-gray-400" />
                  <input type="file" accept=".xlsx,.xlsm,.xls,.csv" onChange={e => pickFile(e.target.files?.[0] || null)} className="text-xs" aria-label="Filled plan file" />
                </label>
              )}
              {src === 'sf' && (
                <SfSource links={links} grid={sfGrid} setGrid={setSfGrid} months={months} month={month} setMonth={setMonth}
                  mcText={mcText} setMcText={setMcText} />
              )}
              {src === 'gd' && (
                <GdSource jobs={jobs} loading={jobsBusy} jobId={jobId} setJobId={(v) => { setJobId(v); setUpGrid('') }}
                  mcText={mcText} setMcText={setMcText} onReload={loadJobs} />
              )}
              {src !== 'sf' && <label className="flex flex-wrap items-center gap-1 text-gray-600">Grid of the {src === 'gd' ? 'table' : 'file'}
                <select value={upGrid} onChange={e => setUpGrid(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1" aria-label="Grid of this file">
                  <option value="">From the {src === 'gd' ? 'table' : 'file'}{nameGrid ? ` — ${nameGrid}` : ''}</option>
                  {grids.map(x => <option key={x.GRID} value={x.GRID}>{x.GRID}</option>)}
                </select>
                <span className="text-[11px] text-gray-400">
                  {src === 'gd' ? (job?.GRID ? `its ${g?.VALUE_COL || job.GRID} column says ${job.GRID}` : job?.GRID_COL ? 'read from its GRID column' : 'choose when the table has no GRID column')
                    : !file ? 'read from the file (GRID column, the table layout\'s value column, or the file name)'
                      : nameGrid ? `the file name says ${nameGrid}`
                        : 'the file name does not say — its columns are used, else choose'}
                </span>
              </label>}
              {src !== 'sf' && <label className="flex flex-wrap items-center gap-1 text-gray-600">A blank cell (a value not given)
                <select value={blank} onChange={e => setBlank(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1" aria-label="A blank cell">
                  {Object.entries(BLANK_TEXT).map(([k, t]) => <option key={k} value={k}>{t}</option>)}
                </select>
                {blank === 'zero' && <span className="text-[11px] text-amber-700">every value of today's plan the row leaves blank becomes 0%</span>}
              </label>}
              <label className="flex items-center gap-1 text-gray-600">Make a plan 100% when it is not
                <select value={fix} onChange={e => setFix(e.target.value)} className="border border-gray-300 rounded px-1.5 py-1">
                  {Object.entries(FIX_TEXT).map(([k, t]) => <option key={k} value={k}>{t}</option>)}
                </select>
              </label>
              <label className="flex items-center gap-1.5 text-gray-700"><input type="checkbox" checked={allowNew} onChange={e => setAllowNew(e.target.checked)} />
                Allow values the plan table does not have yet for the MAJ_CAT (e.g. a new FIT)</label>
              <label className="flex items-center gap-1.5 text-gray-700"><input type="checkbox" checked={allowUnlisted} onChange={e => setAllowUnlisted(e.target.checked)} />
                Allow stores not in the store master</label>
              <button disabled={!!busy || !canCheck} onClick={() => send(false)}
                className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-40">
                {busy === 'check' ? <Loader2 size={12} className="animate-spin" /> : <ListChecks size={12} />} Check {src === 'gd' ? 'the job\'s table' : src === 'sf' ? `${monthLabel(month) || 'the month'} of the monthly plan` : 'file'}
              </button>
              <ul className="text-[11px] text-gray-500 list-disc pl-4 space-y-0.5">
                {src === 'sf'
                  ? <li>The month is read from the grid's Get Data table (its last load from Snowflake) and each row is the <b>whole plan</b>: a value it does not list becomes 0%.
                    To have it done on its own after every Get Data load, an admin switches on <i>After each Get Data load</i> in the grid's Settings (CONT% Plan › Monthly plans).</li>
                  : <li>Change only what you need: a <b>blank</b> cell {blank === 'zero' ? <><b>sets 0%</b> (chosen above)</> : 'keeps today\'s value'}, <b>-</b> or <b>0</b> sets it to 0%, a number sets it.
                    {blank === 'keep' && <> To make the values you leave blank 0%, choose <i>A blank cell → Sets 0%</i> (a row with no number at all is still left alone).</>}</li>}
                <li>Plans (store × MAJ_CAT) not in the {what}{blank === 'keep' && src !== 'sf' ? ', and values not in it,' : ''} stay as they are — an upload never deletes.</li>
                <li>Checked: store code 4 letters (else skipped), store in the store master (or ticked), values of this grid, 0–100%, and each changed plan adds up to 100%{g?.SIZE ? ' (a size curve per size set)' : ''}.</li>
                <li>Dated changes: a plan whose dated change is <b>running</b> is left out (a change for good waits until it ends — or end it early);
                  one <b>not started yet</b> goes in, and the dated change holds over it on its dates, then this new plan comes back.</li>
                <li>Up to 200 MB; every Plans sheet is read. ST_NM, SUB_DIV and the upload time are filled by ARS.</li>
              </ul>
            </div>
          </div>

          {res && (
            <>
              <div className="rounded border border-indigo-200 bg-indigo-50/60 px-3 py-1.5 text-indigo-900">
                Checked <b>{res.file}</b> ({fmt(sm.FILE_ROWS)} rows, {res.layout === 'table' ? 'the table\'s layout' : res.layout}, {res.unit === '%' ? 'CONT in %' : 'CONT as fractions'}) against grid <b>{res.grid}</b> ({res.table}) — grid {res.grid_from};
                {' '}a blank cell {res.blank === 'zero' ? <b>set to 0%</b> : 'kept today\'s value'}.
                {res.sf && <> Read {fmt(res.sf.PLANS)} plans ({fmt(res.sf.ROWS)} rows, {fmt(res.sf.VALUES)} values) from {res.sf.TABLE}
                  {res.sf.LOAD_ID ? ` (Get Data run #${res.sf.LOAD_ID}, loaded ${String(res.sf.LOADED_AT || '').slice(0, 16)} IST)` : ''} in {res.sf.SECONDS} s
                  {res.sf.UPDATED ? `, newest change in Snowflake ${String(res.sf.UPDATED).slice(0, 16)}` : ''}{res.sf.LOADING ? '; a new load is running — this is the last one' : ''}{res.sf.OUT_OF_SCOPE ? `; ${fmt(res.sf.OUT_OF_SCOPE)} plans outside your data scope left out` : ''}.</>}
              </div>
              <div className="flex flex-wrap gap-2">
                <Kpi label={`Plans in the ${what}`} value={fmt(sm.PLANS)} active={!show} onClick={() => setShow('')} tip="The plans to look at — no-change plans aside" />
                {kpi('CHANGED', 'Change', tooMany ? 'text-rose-700' : 'text-emerald-700', `go into the draft (at most ${fmt(sm.MAX_PLANS)})`)}
                {kpi('READY', 'Ready', 'text-emerald-700', '100% after the change')}
                {kpi('FIXED', 'Made 100%', 'text-sky-700', fix === 'none' ? 'fix is off' : `fixed ${fix}`)}
                {kpi('SAME', 'No change', 'text-gray-500', sm.SAME ? 'left out — click to see why' : 'left out')}
                {kpi('SKIPPED', 'Skipped', sm.SKIPPED ? 'text-amber-700' : 'text-gray-500', 'store code not 4 letters')}
                {kpi('ERROR', 'Errors', sm.ERROR ? 'text-rose-700' : 'text-emerald-700', `left out — fix the ${what}`)}
                {sm.DATED != null && kpi('DATED', 'In a dated change', sm.DATED ? 'text-amber-700' : 'text-gray-500',
                  'running: waits (error) · not started: it holds over them')}
              </div>
              {res.file_errors.length > 0 && (
                <div className="rounded border border-rose-200 bg-rose-50 text-rose-800 px-3 py-2 space-y-0.5">
                  <b>{fmt(res.file_errors_total)} cell{res.file_errors_total === 1 ? '' : 's'} not read</b>
                  {res.file_errors.slice(0, 12).map((x, i) => <div key={i}>{x.where} — {x.error}</div>)}
                  {res.file_errors_total > 12 && <div>… and {fmt(res.file_errors_total - 12)} more (in the full check)</div>}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-2 text-gray-600">
                <span>{show === 'SAME'
                  ? `Plans with no change and why${res.same_shown < sm.SAME ? ` — the first ${fmt(res.same_shown)} of ${fmt(sm.SAME)}` : ''} (every plan is in the full check).`
                  : res.rows_shown < sm.PLANS - sm.SAME
                    ? `Showing the first ${fmt(res.rows_shown)} of ${fmt(sm.PLANS - sm.SAME)} plans to look at (problems first).`
                    : 'Plans to look at — problems first; the No change tile lists the plans left as they are.'}</span>
                <button disabled={!!busy} onClick={report} className="flex items-center gap-1 px-2 py-1 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-40">
                  {busy === 'report' ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />} Download the full check
                </button>
              </div>
              <GhTable id="upload.check" prefsPrefix={PREFS} exportPage={PAGE} wrapHeader compact rows={rows} columns={cols}
                rowKey={r => `${r.ST_CD}|${r.MAJ_CAT}`} maxHeight={full ? 'calc(100vh - 330px)' : '42vh'} csvName={`cont_plan_upload_check_${res.grid}`}
                rowClass={r => (r.STATUS === 'ERROR' ? 'bg-rose-50/40' : '')} emptyText={`The ${what} changes nothing.`} />
              <div className="flex flex-wrap items-center gap-2">
                <button disabled={!!busy || !changed || tooMany} onClick={() => send(true)}
                  className="flex items-center gap-1.5 px-3 py-2 rounded bg-emerald-600 text-white font-semibold hover:bg-emerald-700 disabled:opacity-40">
                  {busy === 'commit' ? <Loader2 size={13} className="animate-spin" /> : <Upload size={13} />} Make a draft request with {fmt(changed)} plan{changed === 1 ? '' : 's'}
                </button>
                <span className={tooMany ? 'text-rose-700 font-semibold' : 'text-gray-500'}>
                  {tooMany ? `${fmt(changed)} plans change — a request holds at most ${fmt(sm.MAX_PLANS)}. ${src === 'file' ? 'Split the file by MAJ_CAT and upload each part.' : 'Pick some MAJ_CATs (Only MAJ_CATs) and check each part.'}`
                    : changed ? 'Plans with errors, skipped or with no change are left out. You check the draft and submit it — for good or for a period.'
                      : `No plan changes — fix the ${what} and check it again.`}
                </span>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
