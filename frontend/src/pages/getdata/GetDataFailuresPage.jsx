import { useEffect, useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  AlertTriangle, RefreshCw, Download, X, ExternalLink, CheckCircle, Clock, Wrench, Save, History,
} from 'lucide-react'
import * as XLSX from 'xlsx'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { getDataAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable, Kpi } from '@/components/reports/GhTable'
import { fmtNum, fmtIST, istToday, istDaysAgo, errText } from '@/components/getdata/gdUtils'

// Get Data › Failure Tracker — spec: frontend/public/docs/manual/get_data.md › Failure Tracker.
// An incident = a run of failed runs of one job until its next successful run, named by its
// first failed run (#376). The page reads them from the run history; only the review is stored.
const PAGE = 'PAGE_GD_FAILURES'
const PREFS = 'gdFailures.table.'
const REVIEW_TONE = {
  PENDING: 'bg-amber-100 text-amber-800', IN_PROGRESS: 'bg-blue-100 text-blue-700',
  FIXED: 'bg-green-100 text-green-700', NO_ACTION: 'bg-gray-100 text-gray-600',
}
const TILES = [
  { k: '', label: 'Incidents', tip: 'Every incident in the dates, plus any still open', test: () => true },
  { k: 'FAILING', label: 'Failing now', tip: 'No successful run since the failure', test: i => i.STATE === 'FAILING', tone: 'text-red-600' },
  { k: 'RESUMED', label: 'Resumed', tip: 'The job loaded again', test: i => i.STATE === 'RESUMED', tone: 'text-green-700' },
  { k: 'DELETED', label: 'Job deleted', tip: 'The job was deleted while failing — it will never resume', test: i => i.STATE === 'DELETED', tone: 'text-gray-500' },
  { k: 'TO_REVIEW', label: 'To review', tip: 'Root cause not closed yet (To review or Working on it)', test: i => !['FIXED', 'NO_ACTION'].includes(i.REVIEW_STATUS), tone: 'text-amber-700' },
  { k: 'FIXED', label: 'Fixed permanently', tip: 'Root cause found and removed', test: i => i.REVIEW_STATUS === 'FIXED', tone: 'text-green-700' },
  { k: 'NO_ACTION', label: 'No action needed', tip: 'One-off, nothing to fix', test: i => i.REVIEW_STATUS === 'NO_ACTION' },
]
const tileTest = (k) => (TILES.find(t => t.k === k) || TILES[0]).test

export const fmtSpan = (min) => {
  if (min == null) return '—'
  const d = Math.floor(min / 1440), h = Math.floor((min % 1440) / 60), m = min % 60
  return [d && `${d}d`, h && `${h}h`, (m || (!d && !h)) && `${m}m`].filter(Boolean).join(' ')
}

const STATE_LABEL = { FAILING: 'Failing', RESUMED: 'Resumed', DELETED: 'Job deleted' }

export function StatePill({ state }) {
  if (state === 'FAILING') return <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-red-100 text-red-700"><AlertTriangle size={11} /> Failing</span>
  if (state === 'DELETED') return <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-gray-100 text-gray-600" title="The job was deleted while it was failing — it will never run again">Job deleted</span>
  return <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold bg-green-100 text-green-700"><CheckCircle size={11} /> Resumed</span>
}

export function ReviewPill({ status, label }) {
  return <span className={`inline-block px-2 py-0.5 rounded-full text-[11px] font-semibold ${REVIEW_TONE[status] || REVIEW_TONE.PENDING}`}>{label || status}</span>
}

const runLink = (jobId, runId, iso) => {
  const d = iso ? new Date(new Date(iso).getTime() + 330 * 60000).toISOString().slice(0, 10) : ''
  return `/get-data/runs?job_id=${jobId}&run_id=${runId}${d ? `&date=${d}` : ''}`
}

export default function GetDataFailuresPage() {
  const can = useAuthStore(s => s.can)
  const canEdit = can(PAGE, 'EDIT')
  const canExport = can(PAGE, 'EXPORT')
  const [params, setParams] = useSearchParams()
  const [filters, setFilters] = useState({ date_from: istDaysAgo(29), date_to: istToday(), job_id: params.get('job_id') || '' })
  const [jobs, setJobs] = useState([])
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [tile, setTile] = useState('')
  const [reason, setReason] = useState('')
  const [bulk, setBulk] = useState(null)          // incidents for "Review shown"
  const openId = params.get('incident') || params.get('run')

  const load = async () => {
    setLoading(true)
    try {
      const q = Object.fromEntries(Object.entries(filters).filter(([, v]) => v))
      const { data: res } = await getDataAPI.failures(q)
      setData(res.data)
    } catch (e) {
      toast.error(errText(e, 'Could not load the failure report'))
    } finally { setLoading(false) }
  }
  useEffect(() => { getDataAPI.listJobs().then(({ data }) => setJobs(data.data.items || [])).catch(() => {}) }, [])
  useEffect(() => { load() }, [filters])

  const items = data?.items || []
  // filters cascade: each quick filter's counts come from the rows the OTHER one leaves
  const byReason = useMemo(() => items.filter(i => !reason || i.REASON === reason), [items, reason])
  const byTile = useMemo(() => items.filter(tileTest(tile)), [items, tile])
  const shown = useMemo(() => byReason.filter(tileTest(tile)), [byReason, tile])
  const reasons = useMemo(() => {
    const m = {}
    byTile.forEach(i => {
      const r = m[i.REASON] || (m[i.REASON] = { code: i.REASON, label: i.REASON_LABEL, incidents: 0, fails: 0, open: 0, jobs: new Set() })
      r.incidents += 1; r.fails += i.FAILS; r.open += i.OPEN ? 1 : 0; r.jobs.add(i.JOB_NAME)
    })
    return Object.values(m).sort((a, b) => b.incidents - a.incidents)
  }, [byTile])
  const downs = shown.map(i => i.DOWN_MIN).filter(v => v != null)
  const avgDown = downs.length ? Math.round(downs.reduce((a, b) => a + b, 0) / downs.length) : null

  const openIncident = (id) => { params.set('incident', id); params.delete('run'); setParams(params) }
  const closeIncident = () => { params.delete('incident'); params.delete('run'); setParams(params) }
  const set = (k, v) => setFilters(f => ({ ...f, [k]: v }))

  const columns = useMemo(() => [
    { key: 'INCIDENT', label: 'Incident', w: 90, value: r => r.INCIDENT, render: r => <span className="font-mono text-indigo-700">#{r.INCIDENT}</span>,
      tip: 'Named by its first failed run' },
    { key: 'JOB_NAME', label: 'Job', w: 170, render: r => (
      <div><div className="font-medium text-gray-900">{r.JOB_NAME}</div><div className="text-[11px] font-mono text-gray-400">{r.TARGET_TABLE}</div></div>) },
    { key: 'STATE', label: 'Job now', w: 110, value: r => STATE_LABEL[r.STATE] || r.STATE, render: r => <StatePill state={r.STATE} /> },
    { key: 'REASON_LABEL', label: 'Reason', w: 170, tip: 'Read from the last failed run\'s message' },
    { key: 'FAILS', label: 'Failed runs', align: 'right', w: 80, tip: 'Failed runs in a row' },
    { key: 'FIRST_FAILED_AT', label: 'First failed', w: 150, value: r => r.FIRST_FAILED_AT, render: r => <span className="text-xs">{fmtIST(r.FIRST_FAILED_AT)}</span>, nofilter: true },
    { key: 'RESUMED_AT', label: 'Resumed at', w: 150, value: r => r.RESUMED_AT || '', render: r => <span className="text-xs">{r.RESUMED_AT ? fmtIST(r.RESUMED_AT) : '—'}</span>, nofilter: true },
    { key: 'RESUMED_BY', label: 'Resumed by', w: 170, value: r => r.RESUMED_BY || '' },
    { key: 'DOWN_MIN', label: 'Down for', align: 'right', w: 90, value: r => r.DOWN_MIN, render: r => <span className="text-xs">{fmtSpan(r.DOWN_MIN)}</span>,
      tip: 'First failure → the run that loaded again' },
    { key: 'REVIEW_LABEL', label: 'Review', w: 130, render: r => <ReviewPill status={r.REVIEW_STATUS} label={r.REVIEW_LABEL} /> },
    { key: 'OWNER', label: 'Owner', w: 140, value: r => r.OWNER || '' },
    { key: 'ROOT_CAUSE', label: 'Root cause', w: 220, wrap: true, value: r => r.ROOT_CAUSE || '' },
    { key: 'ACTION', label: 'Permanent fix', w: 220, wrap: true, value: r => r.ACTION || '' },
    { key: 'MESSAGE', label: 'Last error', w: 320, value: r => r.MESSAGE || '' },
  ], [])

  const exportXlsx = () => {
    const inc = shown.map(i => ({
      Incident: i.INCIDENT, Job: i.JOB_NAME, 'Local table': i.TARGET_TABLE, 'Job now': STATE_LABEL[i.STATE] || i.STATE,
      Reason: i.REASON_LABEL, 'Failed runs': i.FAILS, Runs: i.RUN_IDS,
      'First failed (IST)': fmtIST(i.FIRST_FAILED_AT), 'Last failed (IST)': fmtIST(i.LAST_FAILED_AT),
      'Resumed at (IST)': i.RESUMED_AT ? fmtIST(i.RESUMED_AT) : '', 'Resumed by': i.RESUMED_BY || '', 'Resumed run': i.RESUMED_RUN_ID || '',
      'Down for (min)': i.DOWN_MIN, Review: i.REVIEW_LABEL, Owner: i.OWNER || '', 'Root cause': i.ROOT_CAUSE || '',
      'Permanent fix': i.ACTION || '', 'Reviewed by': i.REVIEWED_BY || '', 'Reviewed at (IST)': i.REVIEWED_AT ? fmtIST(i.REVIEWED_AT) : '',
      'Last error': i.MESSAGE,
    }))
    const runs = shown.flatMap(i => (i.RUNS || []).map(r => ({
      Incident: i.INCIDENT, Job: i.JOB_NAME, Run: r.RUN_ID, 'Started (IST)': fmtIST(r.STARTED_AT),
      Trigger: r.RUN_TYPE, 'Started by': r.TRIGGERED_BY, Attempt: r.ATTEMPT, Reason: r.REASON_LABEL,
      Mail: r.MAIL_STATUS || '', 'Mail note': r.MAIL_NOTE || '', Message: r.MESSAGE,
    })))
    const rs = reasons.map(r => ({ Reason: r.label, Incidents: r.incidents, 'Failed runs': r.fails, Open: r.open, Jobs: [...r.jobs].join(', ') }))
    const wb = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(inc), 'Incidents')
    XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(runs), 'Failed runs')
    XLSX.utils.book_append_sheet(wb, XLSX.utils.json_to_sheet(rs), 'By reason')
    XLSX.writeFile(wb, `GetData_FailureTracker_${filters.date_from}_to_${filters.date_to}.xlsx`)
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2"><AlertTriangle size={24} /> Failure Tracker</h1>
          <p className="text-gray-500 text-sm mt-0.5">
            Every sync job failure: why it failed, when the job loaded again and who resumed it, and the review that fixes it for good.
            An incident is a run of failed runs of one job until its next successful run. Times in IST.
          </p>
        </div>
        <div className="flex gap-2 shrink-0">
          <button onClick={load} className="btn-secondary"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh</button>
          {canExport && <button onClick={exportXlsx} disabled={!shown.length} className="btn-secondary"><Download size={16} /> Excel</button>}
        </div>
      </div>

      <div className="card p-3 flex flex-wrap items-end gap-3">
        <div>
          <label className="label">First failed from</label>
          <input type="date" className="input" value={filters.date_from} max={filters.date_to} onChange={e => set('date_from', e.target.value)} />
        </div>
        <div>
          <label className="label">To</label>
          <input type="date" className="input" value={filters.date_to} min={filters.date_from} onChange={e => set('date_to', e.target.value)} />
        </div>
        <div className="min-w-[180px]">
          <label className="label">Job</label>
          <select className="input" value={filters.job_id} onChange={e => set('job_id', e.target.value)}>
            <option value="">All jobs</option>
            {jobs.map(j => <option key={j.JOB_ID} value={j.JOB_ID}>{j.JOB_NAME}</option>)}
          </select>
        </div>
        <p className="text-[11px] text-gray-400 max-w-sm">Incidents that are still open (failing, or not reviewed) stay listed whatever date they began.</p>
      </div>

      <div className="flex flex-wrap gap-2">
        {TILES.map(t => (
          <Kpi key={t.k || 'all'} label={t.label} tip={t.tip} tone={t.tone} active={tile === t.k}
            value={fmtNum(byReason.filter(t.test).length)} onClick={() => setTile(tile === t.k ? '' : t.k)} />
        ))}
        <Kpi label="Failed runs" value={fmtNum(shown.reduce((a, i) => a + i.FAILS, 0))} tip="Failed runs in the incidents shown" />
        <Kpi label="Avg time to resume" value={fmtSpan(avgDown)} tip="First failure → the run that loaded again, over the resumed incidents shown" />
      </div>

      <div className="card p-3">
        <div className="text-xs font-semibold text-gray-600 mb-2 flex items-center gap-2">
          <Wrench size={13} /> By reason <span className="font-normal text-gray-400">— click one to show only its incidents; fix the top ones for good</span>
          {reason && <button onClick={() => setReason('')} className="text-indigo-600 hover:underline font-normal">show all reasons</button>}
        </div>
        {reasons.length === 0 ? <div className="text-xs text-gray-400">No failures in these dates.</div> : (
          <div className="space-y-1">
            {reasons.map(r => {
              const max = reasons[0].incidents || 1
              return (
                <button key={r.code} onClick={() => setReason(reason === r.code ? '' : r.code)} title={`Jobs: ${[...r.jobs].join(', ')}`}
                  className={`w-full grid grid-cols-[170px_minmax(60px,1fr)_minmax(0,1.6fr)] items-center gap-3 text-left text-xs px-2 py-1 rounded hover:bg-gray-50 ${reason === r.code ? 'bg-indigo-50 ring-1 ring-indigo-200' : ''}`}>
                  <span className="font-medium text-gray-800 truncate">{r.label}</span>
                  <span className="h-2 rounded bg-gray-100 overflow-hidden"><span className="block h-full bg-red-400" style={{ width: `${Math.max(4, (r.incidents / max) * 100)}%` }} /></span>
                  <span className="text-gray-500 whitespace-nowrap tabular-nums truncate">
                    {r.incidents} incident{r.incidents === 1 ? '' : 's'} · {r.fails} failed run{r.fails === 1 ? '' : 's'}
                    {r.open ? <span className="text-amber-700"> · {r.open} open</span> : ''} · <span className="text-gray-400">{[...r.jobs].join(', ')}</span>
                  </span>
                </button>
              )
            })}
          </div>
        )}
      </div>

      <GhTable id="incidents" prefsPrefix={PREFS} exportPage={PAGE} rows={shown} columns={columns} stickyFirst
        rowKey={r => r.INCIDENT} csvName="get_data_failures" onRowClick={r => openIncident(r.INCIDENT)}
        defaultSort={{ key: 'INCIDENT', dir: 'desc' }}
        rowClass={r => (r.STATE === 'FAILING' ? 'bg-red-50/40' : '')}
        emptyText={loading ? 'Loading…' : 'No failure in these dates — and nothing open'}
        toolbar={rowsShown => (
          <>
            {canEdit && rowsShown.length > 0 && (
              <button onClick={() => setBulk(rowsShown)} title="Give every incident shown now the same status / root cause / fix / owner"
                className="flex items-center gap-1 px-2 py-1 text-xs border border-gray-300 rounded hover:bg-gray-50">
                <Wrench size={12} /> Review shown ({rowsShown.length})
              </button>
            )}
            <span className="text-xs text-gray-500">Click an incident to see its runs and write its root cause and fix.</span>
          </>
        )} />

      {openId && <IncidentWindow id={openId} canEdit={canEdit} states={data?.review_states} onClose={closeIncident}
        onSaved={() => load()} />}
      {bulk && <BulkReview rows={bulk} states={data?.review_states} onClose={() => setBulk(null)}
        onSaved={() => { setBulk(null); load() }} />}
    </div>
  )
}

function IncidentWindow({ id, canEdit, states, onClose, onSaved }) {
  const [d, setD] = useState(null)
  const [err, setErr] = useState('')
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const load = async () => {
    try {
      const { data } = await getDataAPI.failure(id)
      setD(data.data); setErr('')
      setForm({ review_status: data.data.REVIEW_STATUS, root_cause: data.data.ROOT_CAUSE || '', action: data.data.ACTION || '', owner: data.data.OWNER || '' })
    } catch (e) { setErr(errText(e, 'Could not load the incident')) }
  }
  useEffect(() => { setD(null); load() }, [id])
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [onClose])
  const save = async () => {
    setBusy(true)
    try {
      const { data } = await getDataAPI.reviewFailure(d.INCIDENT, form)
      const n = data.data
      toast.success(data.message || 'Saved'); setD(n); onSaved()
      setForm({ review_status: n.REVIEW_STATUS, root_cause: n.ROOT_CAUSE || '', action: n.ACTION || '', owner: n.OWNER || '' })
    } catch (e) { toast.error(errText(e, 'Could not save the review')) } finally { setBusy(false) }
  }
  const dirty = d && form && (form.review_status !== d.REVIEW_STATUS || form.root_cause !== (d.ROOT_CAUSE || '')
    || form.action !== (d.ACTION || '') || form.owner !== (d.OWNER || ''))
  const runCols = [
    { key: 'RUN_ID', label: 'Run', w: 80, render: r => <Link to={runLink(d.JOB_ID, r.RUN_ID, r.STARTED_AT)} className="font-mono text-indigo-700 hover:underline">#{r.RUN_ID}</Link> },
    { key: 'STARTED_AT', label: 'Started', w: 150, nofilter: true, render: r => <span className="text-xs">{fmtIST(r.STARTED_AT)}</span> },
    { key: 'TRIGGERED_BY', label: 'Started by', w: 140, value: r => `${r.TRIGGERED_BY || ''} (${r.RUN_TYPE}${r.ATTEMPT > 1 ? ', retry' : ''})` },
    { key: 'REASON_LABEL', label: 'Reason', w: 160 },
    { key: 'MAIL_STATUS', label: 'Mail', w: 90, value: r => r.MAIL_STATUS || '', tip: 'Was the failure mail sent (Run History has who it went to)' },
    { key: 'MESSAGE', label: 'Message', w: 420, wrap: true },
  ]
  return (
    <div className="fixed inset-0 z-50 bg-black/30 flex items-start justify-center p-4 overflow-y-auto" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-xl w-full max-w-5xl my-6" onClick={e => e.stopPropagation()}>
        <div className="flex items-start justify-between px-5 py-3 border-b">
          <div>
            <div className="text-lg font-semibold text-gray-900 flex items-center gap-2">
              Incident #{d?.INCIDENT ?? id} {d && <StatePill state={d.STATE} />} {d && <ReviewPill status={d.REVIEW_STATUS} label={d.REVIEW_LABEL} />}
            </div>
            {d && <div className="text-xs text-gray-500">{d.JOB_NAME} · {d.SOURCE_OBJECT} → <span className="font-mono">{d.TARGET_TABLE}</span></div>}
          </div>
          <button onClick={onClose} className="p-1 rounded hover:bg-gray-100 text-gray-500" aria-label="Close"><X size={18} /></button>
        </div>
        {err && <div className="p-5 text-sm text-red-600">{err}</div>}
        {!d && !err && <div className="p-5 text-sm text-gray-400">Loading…</div>}
        {d && (
          <div className="p-5 space-y-4">
            <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
              <Fact label="First failed" value={fmtIST(d.FIRST_FAILED_AT)} sub={`run #${d.FIRST_RUN_ID} · ${d.FIRST_TRIGGER}`} />
              <Fact label="Failed runs" value={d.FAILS} sub={d.RUN_IDS} />
              <Fact label="Reason" value={d.REASON_LABEL} sub={d.FIRST_REASON !== d.REASON ? `began as ${d.FIRST_REASON_LABEL}` : undefined} />
              {d.STATE === 'RESUMED'
                ? <Fact label="Resumed" value={fmtIST(d.RESUMED_AT)} sub={<>by {d.RESUMED_BY} · <Link to={runLink(d.JOB_ID, d.RESUMED_RUN_ID, d.RESUMED_AT)} className="text-indigo-600 hover:underline">run #{d.RESUMED_RUN_ID}</Link> · down {fmtSpan(d.DOWN_MIN)}</>} tone="text-green-700" />
                : d.STATE === 'DELETED'
                  ? <Fact label="Job now" value="Job deleted" sub="deleted while failing — it will never run again" tone="text-gray-500" />
                  : <Fact label="Job now" value="Still failing" sub={d.JOB_ENABLED === false ? 'no successful run since · the job is switched off' : 'no successful run since'} tone="text-red-600" />}
            </div>
            <div>
              <div className="text-xs text-gray-500 mb-1">Last error</div>
              <div className="rounded border border-red-200 bg-red-50 text-red-800 text-xs px-3 py-2 whitespace-pre-wrap break-words">{d.MESSAGE || '—'}</div>
            </div>
            <GhTable id="incidentRuns" prefsPrefix={PREFS} exportPage={PAGE} displayFrom="incidents" rows={d.RUNS || []} columns={runCols}
              rowKey={r => r.RUN_ID} csvName={`incident_${d.INCIDENT}_runs`} maxHeight="30vh" emptyText="No runs"
              toolbar={<span className="text-xs text-gray-500 flex items-center gap-1"><History size={12} /> The failed runs of this incident</span>} />
            <div className="border rounded-lg p-3 space-y-3 bg-gray-50/60">
              <div className="text-sm font-semibold text-gray-800 flex items-center gap-2"><Wrench size={14} /> Review — fix it for good</div>
              <div className="grid md:grid-cols-[200px_1fr] gap-3">
                <div className="space-y-3">
                  <div>
                    <label className="label">Status</label>
                    <select className="input" value={form.review_status} disabled={!canEdit} onChange={e => setForm(f => ({ ...f, review_status: e.target.value }))}>
                      {Object.entries(states || { PENDING: 'To review', IN_PROGRESS: 'Working on it', FIXED: 'Fixed permanently', NO_ACTION: 'No action needed' })
                        .map(([k, v]) => <option key={k} value={k}>{v}</option>)}
                    </select>
                  </div>
                  <div>
                    <label className="label">Owner</label>
                    <input className="input" value={form.owner} maxLength={200} disabled={!canEdit} placeholder="name or e-mail"
                      onChange={e => setForm(f => ({ ...f, owner: e.target.value }))} />
                    <div className="text-[11px] text-gray-400 mt-0.5">An e-mail here also gets this job's failure and resolved mails.</div>
                  </div>
                </div>
                <div className="space-y-3">
                  <div>
                    <label className="label">Root cause</label>
                    <textarea className="input min-h-[60px]" value={form.root_cause} maxLength={1000} disabled={!canEdit}
                      placeholder="Why it failed — e.g. the Snowflake key file is missing on the server that ran the schedule"
                      onChange={e => setForm(f => ({ ...f, root_cause: e.target.value }))} />
                  </div>
                  <div>
                    <label className="label">Permanent fix</label>
                    <textarea className="input min-h-[60px]" value={form.action} maxLength={1000} disabled={!canEdit}
                      placeholder="What was changed so it does not happen again — e.g. schedules switched off on that server"
                      onChange={e => setForm(f => ({ ...f, action: e.target.value }))} />
                  </div>
                </div>
              </div>
              <div className="flex items-center gap-3">
                {canEdit
                  ? <button className="btn-primary" disabled={!dirty || busy} onClick={save}><Save size={14} /> {busy ? 'Saving…' : 'Save review'}</button>
                  : <span className="text-xs text-gray-500">Needs Failure Tracker › Review incidents (Settings → Roles) to change.</span>}
                {d.REVIEWED_BY && <span className="text-xs text-gray-400">Last changed by {d.REVIEWED_BY}, {fmtIST(d.REVIEWED_AT)}</span>}
                <span className="flex-1" />
                <Link to={runLink(d.JOB_ID, d.LAST_RUN_ID, d.LAST_FAILED_AT)} className="text-xs text-indigo-600 hover:underline inline-flex items-center gap-1">
                  Run History <ExternalLink size={11} />
                </Link>
              </div>
            </div>
            {d.LOG?.length > 0 && (
              <div>
                <div className="text-xs font-semibold text-gray-600 mb-1 flex items-center gap-1"><Clock size={12} /> Changes</div>
                <ul className="text-xs space-y-1">
                  {d.LOG.map(l => (
                    <li key={l.LOG_ID} className="text-gray-600">
                      <span className="text-gray-400">{fmtIST(l.CHANGED_AT)}</span> · <b>{l.CHANGED_BY}</b>:{' '}
                      {(l.CHANGES || []).map((c, i) => (
                        <span key={i}>{i > 0 && '; '}{FIELD[c.field] || c.field} {c.from ? <>“{shortV(c.field, c.from, states)}” → </> : ''}“{shortV(c.field, c.to, states) || '—'}”</span>
                      ))}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}

// The same review on every incident shown — e.g. all Snowflake-key failures: one cause, one fix.
// A field left blank keeps each incident's own value.
function BulkReview({ rows, states, onClose, onSaved }) {
  const [f, setF] = useState({ review_status: '', root_cause: '', action: '', owner: '' })
  const [busy, setBusy] = useState(false)
  const reasons = [...new Set(rows.map(r => r.REASON_LABEL))]
  const save = async () => {
    const body = { incidents: rows.map(r => r.INCIDENT) }
    Object.entries(f).forEach(([k, v]) => { if (v.trim()) body[k] = v.trim() })
    if (Object.keys(body).length === 1) { toast.error('Fill at least one field'); return }
    if (!await confirmDialog({ title: `Apply this review to ${rows.length} incident(s)?`, body: "A blank field keeps each incident's own value.", confirmLabel: 'Apply' })) return
    setBusy(true)
    try {
      const { data } = await getDataAPI.reviewFailures(body)
      toast.success(data.message || 'Saved'); onSaved()
    } catch (e) { toast.error(errText(e, 'Could not save the review')) } finally { setBusy(false) }
  }
  return (
    <div className="fixed inset-0 z-50 bg-black/30 flex items-start justify-center p-4 overflow-y-auto" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl my-10" onClick={e => e.stopPropagation()}>
        <div className="flex items-start justify-between px-5 py-3 border-b">
          <div>
            <div className="text-lg font-semibold text-gray-900">Review {rows.length} incident{rows.length === 1 ? '' : 's'}</div>
            <div className="text-xs text-gray-500">{reasons.slice(0, 4).join(', ')}{reasons.length > 4 ? ` +${reasons.length - 4} more` : ''} · a blank field keeps each incident's own value</div>
          </div>
          <button onClick={onClose} className="p-1 rounded hover:bg-gray-100 text-gray-500" aria-label="Close"><X size={18} /></button>
        </div>
        <div className="p-5 space-y-3">
          <div className="grid sm:grid-cols-2 gap-3">
            <div>
              <label className="label">Status</label>
              <select className="input" value={f.review_status} onChange={e => setF(x => ({ ...x, review_status: e.target.value }))}>
                <option value="">— keep —</option>
                {Object.entries(states || {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
            </div>
            <div>
              <label className="label">Owner</label>
              <input className="input" value={f.owner} maxLength={200} placeholder="— keep —" onChange={e => setF(x => ({ ...x, owner: e.target.value }))} />
            </div>
          </div>
          <div>
            <label className="label">Root cause</label>
            <textarea className="input min-h-[60px]" value={f.root_cause} maxLength={1000} placeholder="— keep —" onChange={e => setF(x => ({ ...x, root_cause: e.target.value }))} />
          </div>
          <div>
            <label className="label">Permanent fix</label>
            <textarea className="input min-h-[60px]" value={f.action} maxLength={1000} placeholder="— keep —" onChange={e => setF(x => ({ ...x, action: e.target.value }))} />
          </div>
          <div className="flex justify-end gap-2">
            <button className="btn-secondary" onClick={onClose}>Cancel</button>
            <button className="btn-primary" disabled={busy} onClick={save}><Save size={14} /> {busy ? 'Saving…' : `Apply to ${rows.length}`}</button>
          </div>
        </div>
      </div>
    </div>
  )
}

const FIELD = { REVIEW_STATUS: 'status', ROOT_CAUSE: 'root cause', ACTION: 'fix', OWNER: 'owner' }
const shortV = (field, v, states) => {
  if (v == null) return ''
  if (field === 'REVIEW_STATUS') return (states || {})[v] || v
  return String(v).length > 80 ? `${String(v).slice(0, 80)}…` : v
}

function Fact({ label, value, sub, tone = 'text-gray-900' }) {
  return (
    <div className="rounded-lg border border-gray-200 px-3 py-2">
      <div className="text-[11px] text-gray-500">{label}</div>
      <div className={`text-sm font-semibold ${tone}`}>{value}</div>
      {sub && <div className="text-[11px] text-gray-500 mt-0.5 break-words">{sub}</div>}
    </div>
  )
}
