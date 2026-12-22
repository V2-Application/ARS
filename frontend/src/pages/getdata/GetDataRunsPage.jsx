import { Fragment, useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { History, RefreshCw, Download, ChevronDown, ChevronRight, Copy, Square, Mail, AlertTriangle, Archive, ArrowLeft } from 'lucide-react'
import * as XLSX from 'xlsx'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { getDataAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import {
  fmtNum, fmtCompact, fmtIST, fmtDur, StatusPill, RunTypePill, MODE_LABEL, errText,
  istToday, istDaysAgo, useGetDataPerms, RunTimes, RunWarning, runWarning,
} from '@/components/getdata/gdUtils'

// Run History's category filter value for jobs without one (server: NO_CATEGORY)
const NO_CATEGORY = '__NONE__'
const secs = (ms) => (ms != null ? Math.round(ms / 1000) : null)

const PAGE = 200
// GD_RUN.MAIL_STATUS — the failure / recovered mail of a run (get_data_notify)
const MAIL_LABEL = { SENT: 'sent', FAILED: 'could not be sent', NOT_SENT: 'not sent' }
// (the mail note says which mail: "failure mail to …" or "resolved mail to …")

function Metric({ label, value, tone }) {
  return (
    <div className="bg-gray-50 rounded-lg px-4 py-2.5">
      <div className="text-xs text-gray-500">{label}</div>
      <div className={`text-xl font-semibold ${tone === 'bad' ? 'text-red-600' : 'text-gray-900'}`}>{value}</div>
    </div>
  )
}

export default function GetDataRunsPage() {
  const { canRun } = useGetDataPerms()
  const can = useAuthStore(s => s.can)
  const canExport = can('PAGE_GD_RUNS', 'EXPORT')     // Settings → Roles › Get Data › Run History
  const canJobs = can('PAGE_GD_SYNC_JOBS')            // back link only for users who can open Sync Jobs
  const [params] = useSearchParams()
  // ?run_id=&date= (links in the failure / resolved mails and the Failure Tracker) open that run
  const linkRun = Number(params.get('run_id')) || null
  const linkDate = /^\d{4}-\d{2}-\d{2}$/.test(params.get('date') || '') ? params.get('date') : null
  const [filters, setFilters] = useState({
    date_from: linkDate && linkDate < istDaysAgo(6) ? linkDate : istDaysAgo(6), date_to: istToday(),
    job_id: params.get('job_id') || '', run_type: params.get('run_type') || '',
    status: params.get('status') || '', category: params.get('category') || '',
  })
  const [jobs, setJobs] = useState([])
  const [data, setData] = useState({ items: [], total: 0, summary: {} })
  const [loading, setLoading] = useState(true)
  const [open, setOpen] = useState(linkRun)
  const scrolled = useRef(false)
  const timer = useRef(null)
  useEffect(() => {
    if (!linkRun || scrolled.current) return
    const el = document.getElementById(`gd-run-${linkRun}`)
    if (el) { el.scrollIntoView({ block: 'center' }); scrolled.current = true }
  }, [data, linkRun])

  const query = (extra = {}) => {
    const q = { limit: PAGE, ...extra }
    Object.entries(filters).forEach(([k, v]) => { if (v) q[k] = v })
    return q
  }

  const load = async (quiet = false) => {
    if (!quiet) setLoading(true)
    try {
      const { data: res } = await getDataAPI.listRuns(query())
      setData(res.data)
    } catch (e) {
      if (!quiet) toast.error(errText(e, 'Could not load run history'))
    } finally { setLoading(false) }
  }

  const loadMore = async () => {
    try {
      const { data: res } = await getDataAPI.listRuns(query({ offset: data.items.length }))
      setData(d => ({ ...res.data, items: [...d.items, ...res.data.items] }))
    } catch (e) { toast.error(errText(e)) }
  }

  useEffect(() => {
    getDataAPI.listJobs().then(({ data }) => setJobs(data.data.items || [])).catch(() => {})
  }, [])
  useEffect(() => { load() }, [filters])
  useEffect(() => {
    clearTimeout(timer.current)
    const busy = data.items.some(r => r.STATUS === 'running')
    timer.current = setTimeout(() => load(true), busy ? 4000 : 30000)
    return () => clearTimeout(timer.current)
  }, [data])

  const set = (k, v) => setFilters(f => ({ ...f, [k]: v }))
  const s = data.summary || {}
  // Category ↔ Job cascade (Table Standard 5.7): each list holds what the other one leaves.
  const inCat = (j, c) => (c === NO_CATEGORY ? !j.CATEGORY : j.CATEGORY === c)
  const jobChoices = filters.category ? jobs.filter(j => inCat(j, filters.category)) : jobs
  const catJobs = filters.job_id ? jobs.filter(j => String(j.JOB_ID) === String(filters.job_id)) : jobs
  const catChoices = [...new Set(catJobs.map(j => j.CATEGORY).filter(Boolean))].sort((a, b) => a.localeCompare(b))
  const anyCategory = jobs.some(j => j.CATEGORY)
  const noCatJobs = catJobs.filter(j => !j.CATEGORY).length

  const stop = async (r) => {
    if (!await confirmDialog({
      tone: 'danger', title: `Stop run #${r.RUN_ID} of "${r.JOB_NAME}"?`,
      body: `The load is cancelled and ${r.TARGET_TABLE} keeps the data it has now.`,
      footnote: 'A run that has already started to swap or merge into the table cannot be stopped and will finish.',
      confirmLabel: 'Stop the run', cancelLabel: 'Keep it running',
    })) return
    try {
      const { data: res } = await getDataAPI.stopRun(r.RUN_ID)
      toast.success(res.message || 'Stopping…')
    } catch (e) {
      toast.error(errText(e, 'Could not stop the run'))
    } finally { load(true) }
  }

  const exportXlsx = () => {
    const rows = data.items.map(r => ({
      'Run #': r.RUN_ID, Job: r.JOB_NAME, Trigger: r.RUN_TYPE, 'Run by': r.TRIGGERED_BY,
      Attempt: r.ATTEMPT, 'Full reload': r.FULL_RELOAD ? 'yes' : '', Status: r.STATUS,
      'Started (IST)': fmtIST(r.STARTED_AT, true), 'Completed (IST)': fmtIST(r.COMPLETED_AT, true),
      'Duration (s)': secs(r.DURATION_MS), 'Get Data (s)': secs(r.LOAD_MS), 'Archive (s)': secs(r.ARCHIVE_MS),
      'Waited for a slot (s)': secs(r.WAIT_MS), Category: r.CATEGORY || '',
      Mode: MODE_LABEL[r.LOAD_MODE] || r.LOAD_MODE, Loader: r.LOADER, Source: r.SOURCE_OBJECT, 'Local table': r.TARGET_TABLE,
      'Snowflake rows': r.SOURCE_ROWS, 'Rows loaded': r.ROWS_LOADED, Inserted: r.ROWS_INSERTED,
      Updated: r.ROWS_UPDATED, 'Table rows before': r.TARGET_ROWS_BEFORE, 'Table rows after': r.TARGET_ROWS_AFTER,
      'Watermark from': r.WATERMARK_FROM, 'Watermark to': r.WATERMARK_TO, 'Snowflake query id': r.SF_QUERY_ID,
      'Archived as': r.ARCHIVE_DATE || '', 'Archive rows': r.ARCHIVE_ROWS, Archive: r.ARCHIVE_STATUS || '',
      'Changes kept': r.HISTORY_ROWS, 'Change history': r.HISTORY_STATUS || '',
      Message: r.MESSAGE, 'Mail': r.MAIL_STATUS, 'Mail note': r.MAIL_NOTE,
    }))
    const ws = XLSX.utils.json_to_sheet(rows)
    const wb = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(wb, ws, 'Run history')
    XLSX.writeFile(wb, `GetData_RunHistory_${filters.date_from}_to_${filters.date_to}.xlsx`)
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between">
        <div>
          {canJobs && (
            <Link to="/get-data/snowflake/jobs"
              className="inline-flex items-center gap-1.5 mb-2 px-3 py-1.5 rounded-lg text-xs font-semibold border border-indigo-200 bg-indigo-50 text-indigo-600 hover:bg-indigo-100 transition-colors">
              <ArrowLeft size={13} /> Back to Sync Jobs
            </Link>
          )}
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2"><History size={24} /> Run History</h1>
          <p className="text-gray-500 text-sm mt-0.5">Every sync run — AUTO (scheduled) or MANUAL (Run now) — with the rows Snowflake returned and the rows that reached local SQL. Times in IST.</p>
        </div>
        <div className="flex gap-2">
          <button onClick={() => load()} className="btn-secondary"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh</button>
          {canExport && <button onClick={exportXlsx} disabled={!data.items.length} className="btn-secondary"><Download size={16} /> Export</button>}
        </div>
      </div>

      <div className="card p-3 flex flex-wrap items-end gap-3">
        <div>
          <label className="label">From</label>
          <input type="date" className="input" value={filters.date_from} max={filters.date_to} onChange={e => set('date_from', e.target.value)} />
        </div>
        <div>
          <label className="label">To</label>
          <input type="date" className="input" value={filters.date_to} min={filters.date_from} onChange={e => set('date_to', e.target.value)} />
        </div>
        {(anyCategory || filters.category) && (
          <div className="min-w-[150px]">
            <label className="label">Category</label>
            <select className="input" value={filters.category} onChange={e => {
              const c = e.target.value
              // a picked job outside the new category is let go
              const keep = !filters.job_id || !c || jobs.some(j => String(j.JOB_ID) === String(filters.job_id) && inCat(j, c))
              setFilters(f => ({ ...f, category: c, job_id: keep ? f.job_id : '' }))
            }}>
              <option value="">All categories</option>
              {catChoices.map(c => (
                <option key={c} value={c}>{c} ({catJobs.filter(j => j.CATEGORY === c).length})</option>
              ))}
              {noCatJobs > 0 && <option value={NO_CATEGORY}>No category ({noCatJobs})</option>}
            </select>
          </div>
        )}
        <div className="min-w-[180px]">
          <label className="label">Job</label>
          <select className="input" value={filters.job_id} onChange={e => set('job_id', e.target.value)}>
            <option value="">All jobs</option>
            {jobChoices.map(j => <option key={j.JOB_ID} value={j.JOB_ID}>{j.JOB_NAME}</option>)}
          </select>
        </div>
        <div>
          <label className="label">Trigger</label>
          <div className="flex border border-gray-300 rounded-md overflow-hidden text-xs">
            {[['', 'All'], ['AUTO', 'Auto'], ['MANUAL', 'Manual']].map(([k, l]) => (
              <button key={k} onClick={() => set('run_type', k)}
                className={`px-3 py-1 ${filters.run_type === k ? 'bg-primary-50 text-primary-700 font-semibold' : 'bg-white text-gray-600 hover:bg-gray-50'}`}>{l}</button>
            ))}
          </div>
        </div>
        <div>
          <label className="label">Status</label>
          <select className="input" value={filters.status} onChange={e => set('status', e.target.value)}>
            <option value="">All</option>
            <option value="success">Success</option>
            <option value="failed">Failed</option>
            <option value="running">Running</option>
            <option value="skipped">Skipped</option>
            <option value="stopped">Stopped</option>
          </select>
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-6 gap-3">
        <Metric label="Auto runs" value={fmtNum(s.auto_runs)} />
        <Metric label="Manual runs" value={fmtNum(s.manual_runs)} />
        <Metric label="Rows loaded" value={fmtCompact(s.rows_loaded)} />
        <Metric label="Failed" value={fmtNum(s.failed)} tone={s.failed ? 'bad' : undefined} />
        <Metric label="Skipped" value={fmtNum(s.skipped)} />
        <Metric label="Stopped" value={fmtNum(s.stopped)} />
      </div>

      {!loading && data.items.length === 0 ? (
        <div className="card p-12 text-center text-gray-500 text-sm">
          <History size={32} className="mx-auto mb-2 text-gray-300" /> No runs match these filters.
        </div>
      ) : (
        <div className="card p-0 overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-gray-50 text-gray-600 text-xs uppercase">
                <tr>
                  <th className="px-3 py-2 w-6" />
                  <th className="px-3 py-2 text-left">Run</th>
                  <th className="px-3 py-2 text-left">Job</th>
                  <th className="px-3 py-2 text-left">Trigger</th>
                  <th className="px-3 py-2 text-left">Started (IST)</th>
                  <th className="px-3 py-2 text-right">Time</th>
                  <th className="px-3 py-2 text-right">Snowflake rows</th>
                  <th className="px-3 py-2 text-right">Rows loaded</th>
                  <th className="px-3 py-2 text-left">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {data.items.map(r => {
                  const mismatch = r.STATUS !== 'running' && r.SOURCE_ROWS != null && r.ROWS_LOADED != null && r.SOURCE_ROWS !== r.ROWS_LOADED
                  const isOpen = open === r.RUN_ID
                  return (
                    <Fragment key={r.RUN_ID}>
                      <tr id={`gd-run-${r.RUN_ID}`} onClick={() => setOpen(isOpen ? null : r.RUN_ID)}
                        className={`hover:bg-gray-50 cursor-pointer align-top ${r.RUN_ID === linkRun ? 'bg-indigo-50/60 ring-1 ring-inset ring-indigo-200' : ''}`}>
                        <td className="px-3 py-2 text-gray-400">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                        <td className="px-3 py-2 font-mono text-xs">#{r.RUN_ID}</td>
                        <td className="px-3 py-2">
                          <div className="font-medium text-gray-900">
                            {r.JOB_NAME || `Job ${r.JOB_ID}`}
                            {r.CATEGORY && <span className="ml-1.5 text-[10px] font-normal px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-100">{r.CATEGORY}</span>}
                          </div>
                          <div className="text-xs font-mono text-gray-400">{r.TARGET_TABLE}</div>
                        </td>
                        <td className="px-3 py-2">
                          <RunTypePill type={r.RUN_TYPE} />
                          <div className="text-[11px] text-gray-500 mt-0.5">
                            {r.TRIGGERED_BY}{r.ATTEMPT > 1 ? ' · retry' : ''}{r.FULL_RELOAD ? ' · full reload' : ''}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-xs text-gray-600 whitespace-nowrap">{fmtIST(r.STARTED_AT)}</td>
                        <td className="px-3 py-2 text-xs text-gray-600 text-right whitespace-nowrap">
                          {r.STATUS === 'running' ? '—' : (
                            <RunTimes total={r.DURATION_MS} load={r.LOAD_MS} archive={r.ARCHIVE_MS} wait={r.WAIT_MS}
                              archiveFailed={r.ARCHIVE_STATUS === 'failed'} stacked />
                          )}
                        </td>
                        <td className="px-3 py-2 text-right font-mono text-xs">{fmtNum(r.SOURCE_ROWS)}</td>
                        <td className={`px-3 py-2 text-right font-mono text-xs ${mismatch ? 'text-red-600 font-semibold' : ''}`}>{fmtNum(r.ROWS_LOADED)}</td>
                        <td className="px-3 py-2">
                          <div className="flex items-center gap-1.5">
                            {r.STATUS === 'running' && r.STOP_REQUESTED_AT
                              ? <StatusPill status="stopped">stopping</StatusPill>
                              : <StatusPill status={r.STATUS} />}
                            {canRun && r.STATUS === 'running' && !r.STOP_REQUESTED_AT && (
                              <button onClick={(e) => { e.stopPropagation(); stop(r) }} title={`Stop run #${r.RUN_ID}`}
                                className="p-1 text-red-600 hover:bg-red-50 rounded"><Square size={12} fill="currentColor" /></button>
                            )}
                          </div>
                          {r.STATUS === 'running' && r.STEP && <div className="text-[11px] text-gray-500 mt-0.5">{r.STEP}</div>}
                          <RunWarning text={runWarning(r.STATUS, r.MESSAGE)} />
                        </td>
                      </tr>
                      {isOpen && (
                        <tr className="bg-gray-50/70">
                          <td />
                          <td colSpan={8} className="px-3 py-3"><RunDetail r={r} /></td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
          {data.items.length < data.total && (
            <div className="p-3 text-center border-t">
              <button onClick={loadMore} className="btn-secondary">Load more ({fmtNum(data.total - data.items.length)} left)</button>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

// ARCHIVE_DATE is a plain date (yyyy-mm-dd), not a UTC time
const fmtArchDate = (d) => (d ? new Date(`${String(d).slice(0, 10)}T00:00:00`).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' }) : '—')

function RunDetail({ r }) {
  const copy = (t) => { navigator.clipboard?.writeText(t); toast.success('Copied') }
  const rows = [
    ['Mode', MODE_LABEL[r.LOAD_MODE] || r.LOAD_MODE || '—'],
    ['Loader', r.LOADER === 'bulk' ? 'Bulk copy (bcp)' : r.LOADER === 'classic' ? 'Classic insert' : '—'],
    ['Source', r.SOURCE_OBJECT || '—'],
    ['Local table', r.TARGET_TABLE || '—'],
    ['Inserted · updated', r.ROWS_INSERTED != null ? `${fmtNum(r.ROWS_INSERTED)} · ${fmtNum(r.ROWS_UPDATED)}` : '—'],
    ['Table rows before → after', `${fmtNum(r.TARGET_ROWS_BEFORE)} → ${fmtNum(r.TARGET_ROWS_AFTER)}`],
    ['Watermark', r.WATERMARK_FROM || r.WATERMARK_TO ? `${r.WATERMARK_FROM || 'start'} → ${r.WATERMARK_TO || '—'}` : '—'],
    ['Completed (IST)', fmtIST(r.COMPLETED_AT, true)],
    ...(r.ARCHIVE_STATUS ? [['Archive', r.ARCHIVE_STATUS === 'done'
      ? `${fmtArchDate(r.ARCHIVE_DATE)} · ${fmtNum(r.ARCHIVE_ROWS)} rows`
      : 'failed — see the message']] : []),
    ...(r.HISTORY_STATUS ? [['Change history', r.HISTORY_STATUS === 'done'
      ? `${fmtNum(r.HISTORY_ROWS)} change${r.HISTORY_ROWS === 1 ? '' : 's'} kept` : 'failed — see the message']] : []),
  ]
  return (
    <div className="space-y-2 text-xs">
      {r.MESSAGE && (
        <div className={`rounded px-3 py-2 ${r.STATUS === 'failed' ? 'bg-red-50 text-red-700 border border-red-200'
          : r.STATUS === 'stopped' ? 'bg-orange-50 text-orange-800 border border-orange-200'
          : runWarning(r.STATUS, r.MESSAGE) ? 'bg-amber-50 text-amber-900 border border-amber-200'
          : 'bg-white border border-gray-200 text-gray-700'}`}>
          {r.MESSAGE}
        </div>
      )}
      <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-x-6 gap-y-1">
        {rows.map(([k, v]) => (
          <div key={k}><span className="text-gray-500">{k}: </span><span className="font-mono text-gray-800 break-all">{v}</span></div>
        ))}
        {(r.STATUS === 'failed' || /^resolved/.test(r.MAIL_NOTE || '')) && (
          <div className="sm:col-span-2 lg:col-span-4">
            <Link to={`/get-data/failures?run=${r.RUN_ID}`} onClick={e => e.stopPropagation()}
              className="inline-flex items-center gap-1 text-primary-700 hover:underline">
              <AlertTriangle size={12} /> {r.STATUS === 'failed' ? 'Open its incident in the Failure Tracker (reason, root cause, fix)' : 'Open the incident this run resolved'}
            </Link>
          </div>
        )}
        {r.MAIL_STATUS && (
          <div className="sm:col-span-2 lg:col-span-4 flex items-start gap-1.5">
            <Mail size={12} className="mt-0.5 text-gray-400 shrink-0" />
            <span className="text-gray-500">Mail: </span>
            <span className={`font-semibold ${r.MAIL_STATUS === 'SENT' ? 'text-green-700' : r.MAIL_STATUS === 'FAILED' ? 'text-red-600' : 'text-amber-700'}`}>
              {MAIL_LABEL[r.MAIL_STATUS] || r.MAIL_STATUS}
            </span>
            {r.MAIL_NOTE && <span className="text-gray-700 break-all">— {r.MAIL_NOTE}</span>}
          </div>
        )}
        {r.ARCHIVE_STATUS === 'done' && (
          <div>
            <Link to={`/get-data/archive?job_id=${r.JOB_ID}&date=${String(r.ARCHIVE_DATE).slice(0, 10)}`} onClick={e => e.stopPropagation()}
              className="text-primary-700 hover:underline inline-flex items-center gap-1"><Archive size={11} /> Open this copy in Archive</Link>
          </div>
        )}
        {r.HISTORY_STATUS === 'done' && r.HISTORY_ROWS > 0 && (
          <div>
            <Link to={`/get-data/archive?job_id=${r.JOB_ID}&tab=changes&run=${r.RUN_ID}&from=${String(r.STARTED_AT || '').slice(0, 10)}`}
              onClick={e => e.stopPropagation()} className="text-primary-700 hover:underline inline-flex items-center gap-1"><History size={11} /> See what changed</Link>
          </div>
        )}
        {r.SF_QUERY_ID && (
          <div>
            <span className="text-gray-500">Snowflake query id: </span>
            <button onClick={(e) => { e.stopPropagation(); copy(r.SF_QUERY_ID) }} className="font-mono text-primary-700 inline-flex items-center gap-1">
              {r.SF_QUERY_ID.slice(0, 18)}… <Copy size={11} />
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
