import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { Archive, RefreshCw, Download, CalendarDays, GitCompare, Table2, AlertTriangle, Pencil, Info, History } from 'lucide-react'
import toast from 'react-hot-toast'
import { getDataAPI, getDataArchiveExport } from '@/services/api'
import useAuthStore from '@/store/authStore'
import { GhTable, Kpi, saveBlob, fmt, Fig } from '@/components/reports/GhTable'
import { fmtNum, fmtIST, errText } from '@/components/getdata/gdUtils'
import ChangesTab from '@/components/getdata/ChangesTab'

const PAGE = 'PAGE_GD_ARCHIVE'
const PREFS = 'gdArchive.table.'
const STATUS = {
  NEW: { label: 'New', cls: 'bg-green-100 text-green-700', tip: 'Only on the second date' },
  GONE: { label: 'Gone', cls: 'bg-red-100 text-red-700', tip: 'Only on the first date' },
  CHANGED: { label: 'Changed', cls: 'bg-amber-100 text-amber-800', tip: 'On both dates, with a different total or other column' },
  SAME: { label: 'Same', cls: 'bg-gray-100 text-gray-600', tip: 'On both dates, nothing different' },
}

// archive dates are plain dates (yyyy-mm-dd), shown 09 Nov 2026
const fmtDay = (d) => (d ? new Date(`${String(d).slice(0, 10)}T00:00:00`)
  .toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' }) : '—')
const pct = (a, b) => (a ? ((b - a) / Math.abs(a)) * 100 : (b ? Infinity : 0))
const fmtPct = (p) => (p === Infinity ? 'new' : `${p > 0 ? '+' : ''}${p.toFixed(1)}%`)

// pick columns by clicking chips (order = click order)
function ColumnChips({ cols, value, onChange, max }) {
  return (
    <div className="flex flex-wrap gap-1">
      {cols.map(c => {
        const on = value.includes(c.name)
        return (
          <button key={c.name} type="button" title={`${c.type}${c.distinct != null ? ` · ${fmtNum(c.distinct)} values on the newest date` : ''}`}
            onClick={() => onChange(on ? value.filter(v => v !== c.name) : (max && value.length >= max ? value : [...value, c.name]))}
            className={`text-[11px] font-mono px-1.5 py-0.5 rounded border ${on ? 'bg-primary-100 border-primary-300 text-primary-800' : 'bg-white border-gray-200 text-gray-600 hover:bg-gray-50'}`}>
            {c.name}
          </button>
        )
      })}
    </div>
  )
}

function Field({ label, tip, children }) {
  return (
    <div className="space-y-1">
      <div className="text-[11px] font-semibold uppercase text-gray-500 flex items-center gap-1" title={tip}>
        {label}{tip && <Info size={11} className="text-gray-400" />}
      </div>
      {children}
    </div>
  )
}

export default function GetDataArchivePage() {
  const can = useAuthStore(s => s.can)
  const canExport = can(PAGE, 'EXPORT')
  const canJobs = can('PAGE_GD_SYNC_JOBS')
  const [params, setParams] = useSearchParams()
  const jobId = params.get('job_id') || ''
  const setParam = (patch) => setParams(p => {
    const n = new URLSearchParams(p)
    Object.entries(patch).forEach(([k, v]) => (v == null || v === '' ? n.delete(k) : n.set(k, v)))
    return n
  }, { replace: true })

  const [list, setList] = useState(null)
  const [meta, setMeta] = useState(null)
  const [metaErr, setMetaErr] = useState(null)
  const [measures, setMeasures] = useState([])
  const [days, setDays] = useState(null)
  const [loading, setLoading] = useState(false)
  const [tick, setTick] = useState(0)            // Refresh, for the Changes tab
  const job = (list || []).find(x => String(x.job_id) === String(jobId))
  const hasArch = !!(job && (job.archive_on || job.exists))      // else the job keeps only its change history
  const tab = params.get('tab') || (params.get('date') ? 'day' : job && !hasArch ? 'changes' : 'days')

  const loadList = () => getDataAPI.archives()
    .then(({ data }) => setList(data.data.items || []))
    .catch(e => { setList([]); toast.error(errText(e, 'Could not load the archives')) })
  useEffect(() => { loadList() }, [])
  useEffect(() => {   // no job chosen: the first one with copies
    if (list && !jobId && list.length) setParam({ job_id: (list.find(x => x.dates || x.changes) || list[0]).job_id })
  }, [list, jobId])   // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setMeta(null); setMetaErr(null); setDays(null)
    if (!jobId || !hasArch) return
    getDataAPI.archiveMeta(jobId)
      .then(({ data }) => { setMeta(data.data); setMeasures(data.data.defaults.measures) })
      .catch(e => setMetaErr(errText(e, 'Could not open this archive')))
  }, [jobId, hasArch])

  const loadDays = () => {
    if (!meta) return
    setLoading(true)
    getDataAPI.archiveDays(jobId, { measures: measures.join(',') })
      .then(({ data }) => setDays(data.data))
      .catch(e => toast.error(errText(e, 'Could not load the dates')))
      .finally(() => setLoading(false))
  }
  useEffect(() => { loadDays() }, [meta, measures.join(',')])   // eslint-disable-line react-hooks/exhaustive-deps

  const dates = useMemo(() => (days?.items || []).map(d => d.date), [days])
  const dataCols = (meta?.columns || []).filter(c => !c.meta)
  const numCols = dataCols.filter(c => ['int', 'dec', 'float'].includes(c.kind))
  const groupCols = dataCols.filter(c => ['str', 'int', 'date', 'bit'].includes(c.kind))

  const openDay = (d) => setParam({ tab: 'day', date: d })
  const openCompare = (a, b) => setParam({ tab: 'compare', a, b })

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2"><Archive size={24} /> Archive</h1>
          <p className="text-gray-500 text-sm mt-0.5">
            Dated copies of a sync job’s local table, kept for the days set on the job (Sync Jobs › Edit › Keep archive) —
            look back at a date, or compare two dates to validate back-dated data. <b>Changes</b> lists what each load changed,
            for jobs with Keep change history on.
          </p>
        </div>
        <button onClick={() => { loadList(); loadDays(); setTick(t => t + 1) }} className="btn-secondary"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh</button>
      </div>

      {list && !list.length ? (
        <div className="card p-10 text-center text-sm text-gray-500 space-y-2">
          <Archive size={32} className="mx-auto text-gray-300" />
          <div>No job keeps an archive or a change history yet.</div>
          <div className="text-xs">On <Link to="/get-data/snowflake/jobs" className="text-primary-600 underline">Sync Jobs</Link>, edit a job and tick
            <b> Keep archive</b> (a copy of each day) or <b>Keep change history</b> (only what changed).</div>
        </div>
      ) : (
        <div className="card p-3 flex flex-wrap items-end gap-4">
          <div className="min-w-[220px]">
            <label className="label">Job</label>
            <select className="input" value={jobId} onChange={e => setParams({ job_id: e.target.value, ...(tab === 'changes' ? { tab } : {}) })}>
              {(list || []).map(j => <option key={j.job_id} value={j.job_id}>{j.job_name}{j.archive_on ? '' : j.history_on ? ' (changes only)' : ' (archive off)'}</option>)}
            </select>
          </div>
          {job && (
            <div className="flex flex-wrap gap-x-5 gap-y-1 text-xs text-gray-600 pb-1">
              {(tab === 'changes' || !hasArch) ? (<>
                <span>Table <span className="font-mono text-gray-900">{job.target_table}</span></span>
                {job.changes > 0 && <span><b>{fmtNum(job.changes)}</b> change{job.changes === 1 ? '' : 's'} kept · last {fmtDay(job.last_change)}</span>}
              </>) : (<>
              <span>Table <span className="font-mono text-gray-900">{job.archive_table}</span></span>
              <span>{job.archive_on ? <>Keeps <b>{job.keep_days}</b> days</> : <span className="text-amber-700">Keep archive is off — copies stay, none are added</span>}</span>
              <span>Dated by <span className="font-mono">{job.date_col || 'run day (IST)'}</span></span>
              <span><b>{job.dates}</b> date{job.dates === 1 ? '' : 's'}{job.dates ? <> · {fmtDay(job.oldest)} → {fmtDay(job.newest)}</> : ''}</span>
              {job.rows != null && <span>{fmtNum(job.rows)} rows{job.mb != null ? ` · ${fmtNum(job.mb)} MB` : ''}</span>}
              </>)}
              {canJobs && <Link to="/get-data/snowflake/jobs" className="text-primary-600 hover:underline inline-flex items-center gap-1"><Pencil size={11} /> Change on Sync Jobs</Link>}
            </div>
          )}
        </div>
      )}

      {job && (
        <>
          <div className="flex items-center gap-1 border-b">
            {[['days', 'Dates', CalendarDays], ['day', 'One date', Table2], ['compare', 'Compare two dates', GitCompare], ['changes', 'Changes', History]].map(([k, l, Icon]) => (
              <button key={k} onClick={() => setParam({ tab: k })}
                className={`px-3 py-2 text-sm flex items-center gap-1.5 border-b-2 -mb-px ${tab === k ? 'border-primary-600 text-primary-700 font-semibold' : 'border-transparent text-gray-600 hover:text-gray-900'}`}>
                <Icon size={15} /> {l}
              </button>
            ))}
          </div>

          {tab === 'changes' && <ChangesTab key={`${jobId}_${params.get('run') || ''}`} jobId={jobId} job={job} prefsPrefix={PREFS} page={PAGE}
            runId={params.get('run')} fromDay={params.get('from')} tick={tick} />}
          {tab !== 'changes' && !hasArch && (
            <div className="card p-10 text-center text-sm text-gray-500 space-y-2">
              <Archive size={32} className="mx-auto text-gray-300" />
              <div>This job keeps no copies, only what changed.</div>
              <div className="text-xs">See <button onClick={() => setParam({ tab: 'changes' })} className="text-primary-600 underline">Changes</button>, or tick
                <b> Keep archive</b> on <Link to="/get-data/snowflake/jobs" className="text-primary-600 underline">Sync Jobs</Link> to keep a copy of each day.</div>
            </div>
          )}
          {tab !== 'changes' && metaErr && <div className="card p-4 text-sm text-amber-800 bg-amber-50 border border-amber-200">{metaErr}</div>}
          {meta && tab === 'days' && <DaysTab days={days} measures={measures} setMeasures={setMeasures} numCols={numCols}
            openDay={openDay} openCompare={openCompare} />}
          {meta && tab === 'day' && <DayTab key={jobId} jobId={jobId} meta={meta} dates={dates} date={params.get('date') || dates[0]}
            setDate={d => setParam({ date: d })} measures={measures} setMeasures={setMeasures}
            numCols={numCols} groupCols={groupCols} canExport={canExport} />}
          {meta && tab === 'compare' && <CompareTab key={jobId} jobId={jobId} meta={meta} dates={dates}
            a={params.get('a') || dates[1]} b={params.get('b') || dates[0]} setAB={(a, b) => setParam({ a, b })}
            measures={measures} setMeasures={setMeasures} numCols={numCols} canExport={canExport} />}
        </>
      )}
    </div>
  )
}

// ── Dates: one line per copy, with the change from the date before ─────────
function DaysTab({ days, measures, setMeasures, numCols, openDay, openCompare }) {
  const [limit, setLimit] = useState(10)
  const items = days?.items || []
  const rows = useMemo(() => items.map((d, i) => {
    const prev = items[i + 1]
    const out = { ...d, prev: prev?.date }
    out.d_rows = prev ? pct(prev.rows, d.rows) : null
    ;(days?.measures || []).forEach(m => { out[`d_${m}`] = prev ? pct(Number(prev[m]) || 0, Number(d[m]) || 0) : null })
    const moves = [out.d_rows, ...(days?.measures || []).map(m => out[`d_${m}`])].filter(v => v != null)
    out.flag = moves.some(v => Math.abs(v) > limit)
    return out
  }), [items, days, limit])
  const flagged = rows.filter(r => r.flag).length

  const columns = useMemo(() => [
    { key: 'date', label: 'DATE', value: r => r.date, render: r => <span className="font-medium">{fmtDay(r.date)}</span>, w: 110 },
    { key: 'rows', label: 'ROWS', align: 'right', tip: 'Rows in this copy' },
    { key: 'd_rows', label: 'ROWS Δ', align: 'right', tip: 'Change from the date before', value: r => r.d_rows,
      render: r => (r.d_rows == null ? '' : <span className={Math.abs(r.d_rows) > limit ? 'text-red-600 font-semibold' : 'text-gray-500'}>{fmtPct(r.d_rows)}</span>) },
    ...(days?.measures || []).flatMap(m => [
      { key: m, label: `Σ ${m}`, align: 'right', tip: `Total of ${m} on this date` },
      { key: `d_${m}`, label: `${m} Δ`, align: 'right', tip: 'Change from the date before', value: r => r[`d_${m}`],
        render: r => (r[`d_${m}`] == null ? '' : <span className={Math.abs(r[`d_${m}`]) > limit ? 'text-red-600 font-semibold' : 'text-gray-500'}>{fmtPct(r[`d_${m}`])}</span>) },
    ]),
    { key: 'flag', label: 'CHECK', value: r => (r.flag ? 'moved' : ''), tip: `Rows or a total moved more than ${limit}% from the date before`,
      render: r => (r.flag ? <span className="inline-flex items-center gap-1 text-red-600 text-xs"><AlertTriangle size={12} /> moved</span> : '') },
    { key: 'run_id', label: 'RUN', tip: 'The run that loaded these rows', render: r => (r.run_id ? <span className="font-mono text-xs">#{r.run_id}</span> : '') },
    { key: 'archived_at', label: 'COPIED (IST)', value: r => fmtIST(r.archived_at), render: r => <span className="text-xs text-gray-600">{fmtIST(r.archived_at)}</span> },
    { key: 'act', label: '', nofilter: true, noexport: true, render: r => (
      <span className="flex gap-2 text-xs whitespace-nowrap">
        <button onClick={() => openDay(r.date)} className="text-primary-700 hover:underline">View</button>
        {r.prev && <button onClick={() => openCompare(r.prev, r.date)} className="text-primary-700 hover:underline">Compare with {fmtDay(r.prev)}</button>}
      </span>) },
  ], [days, limit, openDay, openCompare])

  if (!days) return <div className="card p-8 text-center text-sm text-gray-400"><RefreshCw size={18} className="animate-spin inline mr-2" />Loading dates…</div>
  return (
    <div className="space-y-3">
      <div className="card p-3 flex flex-wrap items-start gap-6">
        <Field label="Totals of" tip="Number columns summed per date">
          {numCols.length ? <ColumnChips cols={numCols} value={measures} onChange={setMeasures} /> : <span className="text-xs text-gray-400">No number columns</span>}
        </Field>
        <Field label="Flag a move above" tip="A date is flagged when its rows or a total moved more than this from the date before">
          <label className="flex items-center gap-1 text-sm"><input type="number" min={1} className="input w-20 py-0.5" value={limit}
            onChange={e => setLimit(Math.max(1, Number(e.target.value) || 10))} /> %</label>
        </Field>
        <div className="text-xs text-gray-500 self-end pb-1">{items.length} date{items.length === 1 ? '' : 's'}{flagged ? <> · <span className="text-red-600 font-semibold">{flagged} flagged</span></> : ''}</div>
      </div>
      <GhTable id="days" prefsPrefix={PREFS} exportPage={PAGE} rows={rows} columns={columns} rowKey={r => r.date}
        csvName="archive_dates" stickyFirst emptyText="No copy yet — the next successful run makes the first one"
        rowClass={r => (r.flag ? 'bg-red-50/40' : '')} />
    </div>
  )
}

// ── One date: grouped totals, or its rows ───────────────────────────────────
function DayTab({ jobId, meta, dates, date, setDate, measures, setMeasures, numCols, groupCols, canExport }) {
  const [groupBy, setGroupBy] = useState(meta.defaults.group_by)
  const [res, setRes] = useState(null)
  const [busy, setBusy] = useState(false)
  const [dl, setDl] = useState(false)
  const seq = useRef(0)
  useEffect(() => {
    if (!date) return undefined
    const n = ++seq.current
    const t = setTimeout(() => {
      setBusy(true)
      getDataAPI.archiveDay(jobId, { date, group_by: groupBy.join(','), measures: measures.join(',') })
        .then(({ data }) => { if (n === seq.current) setRes(data.data) })
        .catch(e => { if (n === seq.current) { setRes(null); toast.error(errText(e, 'Could not load this date')) } })
        .finally(() => { if (n === seq.current) setBusy(false) })
    }, 250)
    return () => clearTimeout(t)
  }, [jobId, date, groupBy.join(','), measures.join(',')])   // eslint-disable-line react-hooks/exhaustive-deps

  const download = async () => {
    setDl(true)
    try { saveBlob(await getDataArchiveExport(jobId, { date }), `${meta.target_table}_${date}.xlsx`) }
    catch (e) { toast.error(errText(e, 'Download failed')) } finally { setDl(false) }
  }

  const columns = useMemo(() => {
    if (!res) return []
    if (res.mode === 'groups') {
      return [
        ...res.group_by.map(g => ({ key: g, label: g, value: r => r[g] ?? '(blank)' })),
        { key: '_ROWS', label: 'ROWS', align: 'right' },
        ...res.measures.map(m => ({ key: m, label: `Σ ${m}`, align: 'right' })),
      ]
    }
    const keys = res.items[0] ? Object.keys(res.items[0]) : dataColsOf(meta)
    return keys.map(k => ({ key: k, label: k, align: numCols.some(c => c.name === k) ? 'right' : undefined }))
  }, [res, meta, numCols])

  const totals = (shown) => {
    if (!res || res.mode !== 'groups') return null
    const t = { [res.group_by[0]]: 'TOTAL', _ROWS: fmt(shown.reduce((s, r) => s + (Number(r._ROWS) || 0), 0)) }
    res.measures.forEach(m => { t[m] = fmt(shown.reduce((s, r) => s + (Number(r[m]) || 0), 0)) })
    return t
  }

  return (
    <div className="space-y-3">
      <div className="card p-3 flex flex-wrap items-start gap-6">
        <Field label="Date">
          <select className="input w-auto" value={date || ''} onChange={e => setDate(e.target.value)}>
            {dates.map(d => <option key={d} value={d}>{fmtDay(d)}</option>)}
          </select>
        </Field>
        <Field label="Group by" tip="Rows and totals per value of these columns. None = the date's rows themselves.">
          <ColumnChips cols={groupCols} value={groupBy} onChange={setGroupBy} max={4} />
        </Field>
        <Field label="Totals of">
          {numCols.length ? <ColumnChips cols={numCols} value={measures} onChange={setMeasures} /> : <span className="text-xs text-gray-400">No number columns</span>}
        </Field>
        {canExport && (
          <button onClick={download} disabled={dl || !date} className="btn-secondary self-end" title="Every row of this date (Excel; CSV above 10 lakh rows)">
            {dl ? <RefreshCw size={15} className="animate-spin" /> : <Download size={15} />} Download {fmtDay(date)}
          </button>
        )}
      </div>
      {res && (
        <div className="text-xs text-gray-500 flex items-center gap-2">
          {busy && <RefreshCw size={12} className="animate-spin" />}
          {fmtDay(res.date)}: {fmtNum(res.total_rows)} rows
          {res.mode === 'groups' ? ` in ${fmtNum(res.items.length)}${res.truncated ? '+' : ''} groups` : ''}
          {res.truncated && <span className="text-amber-700">— showing the first {fmtNum(res.limit)}; {res.mode === 'rows' ? 'group by a column or ' : ''}download for all</span>}
        </div>
      )}
      {res && <GhTable id={`day_${res.mode}`} prefsPrefix={PREFS} exportPage={PAGE} rows={res.items} columns={columns}
        csvName={`archive_${res.date}`} stickyFirst totals={totals} emptyText="No rows on this date" />}
    </div>
  )
}

const dataColsOf = (meta) => (meta.columns || []).filter(c => !c.meta).map(c => c.name)

// ── Compare two dates by key ────────────────────────────────────────────────
function CompareTab({ jobId, meta, dates, a, b, setAB, measures, setMeasures, numCols, canExport }) {
  const keyCols = (meta.columns || []).filter(c => !c.meta)
  const [keys, setKeys] = useState(meta.defaults.keys)
  const [groupBy, setGroupBy] = useState(meta.defaults.group_by)
  const [res, setRes] = useState(null)
  const [err, setErr] = useState(null)
  const [busy, setBusy] = useState(false)
  const [dl, setDl] = useState(false)
  const [status, setStatus] = useState('')
  const seq = useRef(0)
  const ms = measures.filter(m => !keys.includes(m))
  const gb = groupBy.filter(g => keys.includes(g))

  useEffect(() => {
    if (!a || !b || a === b || !keys.length) { setRes(null); return undefined }
    const n = ++seq.current
    const t = setTimeout(() => {
      setBusy(true); setErr(null)
      getDataAPI.archiveCompare(jobId, { a, b, keys: keys.join(','), group_by: gb.join(','), measures: ms.join(',') })
        .then(({ data }) => { if (n === seq.current) setRes(data.data) })
        .catch(e => { if (n === seq.current) { setRes(null); setErr(errText(e, 'Could not compare')) } })
        .finally(() => { if (n === seq.current) setBusy(false) })
    }, 400)
    return () => clearTimeout(t)
  }, [jobId, a, b, keys.join(','), gb.join(','), ms.join(',')])   // eslint-disable-line react-hooks/exhaustive-deps

  const download = async () => {
    setDl(true)
    try { saveBlob(await getDataArchiveExport(jobId, { a, b, keys: keys.join(','), measures: ms.join(',') }), `${meta.target_table}_${a}_vs_${b}.xlsx`) }
    catch (e) { toast.error(errText(e, 'Download failed')) } finally { setDl(false) }
  }

  const sum = Object.fromEntries((res?.summary || []).map(s => [s._STATUS, s]))
  const tot = (m, side) => (res?.summary || []).reduce((s, x) => s + (Number(x[`${m}__${side}`]) || 0), 0)
  const A = fmtDay(res?.a || a), B = fmtDay(res?.b || b)

  const groupColumns = useMemo(() => !res ? [] : [
    ...res.group_by.map(g => ({ key: g, label: g, value: r => r[g] ?? '(blank)' })),
    { key: 'keys', label: 'KEYS', align: 'right', tip: 'Keys on either date' },
    { key: 'new', label: 'NEW', align: 'right', tip: STATUS.NEW.tip },
    { key: 'gone', label: 'GONE', align: 'right', tip: STATUS.GONE.tip },
    { key: 'changed', label: 'CHANGED', align: 'right', tip: STATUS.CHANGED.tip },
    ...res.measures.flatMap(m => [
      { key: `${m}__A`, label: `${m} ${A}`, align: 'right' },
      { key: `${m}__B`, label: `${m} ${B}`, align: 'right' },
      { key: `${m}__D`, label: `${m} Δ`, align: 'right', value: r => (Number(r[`${m}__B`]) || 0) - (Number(r[`${m}__A`]) || 0),
        render: r => { const d = (Number(r[`${m}__B`]) || 0) - (Number(r[`${m}__A`]) || 0); return <span className={d < 0 ? 'text-red-600' : d > 0 ? 'text-green-700' : 'text-gray-400'}><Fig v={d} /></span> } },
    ]),
  ], [res, A, B])

  const rowColumns = useMemo(() => !res ? [] : [
    ...res.keys.map(k => ({ key: k, label: k, value: r => r[k] ?? '(blank)' })),
    { key: '_STATUS', label: 'STATUS', value: r => STATUS[r._STATUS]?.label || r._STATUS,
      render: r => <span className={`text-[11px] px-1.5 py-0.5 rounded ${STATUS[r._STATUS]?.cls}`} title={STATUS[r._STATUS]?.tip}>{STATUS[r._STATUS]?.label}</span> },
    { key: '_N_A', label: `ROWS ${A}`, align: 'right' },
    { key: '_N_B', label: `ROWS ${B}`, align: 'right' },
    ...res.measures.flatMap(m => [
      { key: `${m}__A`, label: `${m} ${A}`, align: 'right' },
      { key: `${m}__B`, label: `${m} ${B}`, align: 'right' },
      { key: `${m}__D`, label: `${m} Δ`, align: 'right', value: r => (Number(r[`${m}__B`]) || 0) - (Number(r[`${m}__A`]) || 0),
        render: r => { const d = (Number(r[`${m}__B`]) || 0) - (Number(r[`${m}__A`]) || 0); return <span className={d < 0 ? 'text-red-600' : d > 0 ? 'text-green-700' : 'text-gray-400'}><Fig v={d} /></span> } },
    ]),
  ], [res, A, B])
  const diffRows = (res?.rows || []).filter(r => !status || r._STATUS === status)

  return (
    <div className="space-y-3">
      <div className="card p-3 flex flex-wrap items-start gap-6">
        <Field label="First date (A)">
          <select className="input w-auto" value={a || ''} onChange={e => setAB(e.target.value, b)}>
            {dates.map(d => <option key={d} value={d}>{fmtDay(d)}</option>)}
          </select>
        </Field>
        <Field label="Second date (B)">
          <select className="input w-auto" value={b || ''} onChange={e => setAB(a, e.target.value)}>
            {dates.map(d => <option key={d} value={d}>{fmtDay(d)}</option>)}
          </select>
        </Field>
        <Field label="Key — what makes a row the same row" tip="Rows with the same values in these columns are matched across the two dates (blank matches blank). Rows that repeat a key are added up.">
          <ColumnChips cols={keyCols.filter(c => !['dec', 'float'].includes(c.kind))} value={keys} onChange={setKeys} />
        </Field>
        <Field label="Group by (key columns)">
          <ColumnChips cols={keyCols.filter(c => keys.includes(c.name))} value={gb} onChange={setGroupBy} max={3} />
        </Field>
        <Field label="Compare totals of">
          {numCols.length ? <ColumnChips cols={numCols.filter(c => !keys.includes(c.name))} value={ms} onChange={setMeasures} /> : <span className="text-xs text-gray-400">No number columns</span>}
        </Field>
        {canExport && (
          <button onClick={download} disabled={dl || !res} className="btn-secondary self-end" title="Every key that is new, gone or changed (Excel)">
            {dl ? <RefreshCw size={15} className="animate-spin" /> : <Download size={15} />} Download differences
          </button>
        )}
      </div>

      {a === b && <div className="text-sm text-amber-700">Pick two different dates.</div>}
      {!keys.length && <div className="text-sm text-amber-700">Pick at least one key column.</div>}
      {err && <div className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{err}</div>}
      {busy && !res && <div className="card p-8 text-center text-sm text-gray-400"><RefreshCw size={18} className="animate-spin inline mr-2" />Comparing {A} with {B}…</div>}

      {res && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-6 gap-3">
            {['CHANGED', 'NEW', 'GONE', 'SAME'].map(s => (
              <Kpi key={s} label={`${STATUS[s].label} keys`} value={fmtNum(sum[s]?.keys || 0)} tip={STATUS[s].tip}
                sub={s === 'NEW' ? `${fmtNum(sum[s]?.rows_B || 0)} rows on ${B}` : s === 'GONE' ? `${fmtNum(sum[s]?.rows_A || 0)} rows on ${A}` : undefined}
                tone={s === 'SAME' ? 'text-gray-500' : s === 'GONE' ? 'text-red-600' : s === 'NEW' ? 'text-green-700' : 'text-amber-700'}
                active={status === s} onClick={s === 'SAME' ? undefined : () => setStatus(status === s ? '' : s)} />
            ))}
            {res.measures.slice(0, 2).map(m => {
              const ta = tot(m, 'A'), tb = tot(m, 'B')
              return <Kpi key={m} label={`Σ ${m}`} value={fmt(tb)} sub={`${A}: ${fmt(ta)} · Δ ${fmt(tb - ta)} (${fmtPct(pct(ta, tb))})`} />
            })}
          </div>
          {busy && <div className="text-xs text-gray-400"><RefreshCw size={12} className="animate-spin inline mr-1" />Updating…</div>}
          {res.group_by.length > 0 && (
            <>
              <div className="text-sm font-semibold text-gray-700">By {res.group_by.join(' × ')}{res.groups_truncated ? ' (first 20,000 groups)' : ''}</div>
              <GhTable id="cmp_groups" prefsPrefix={PREFS} exportPage={PAGE} rows={res.groups} columns={groupColumns}
                csvName={`archive_${res.a}_vs_${res.b}_groups`} stickyFirst maxHeight="40vh"
                rowClass={r => (r.new || r.gone || r.changed ? '' : 'text-gray-400')} />
            </>
          )}
          <div className="text-sm font-semibold text-gray-700">
            Differences {status ? `— ${STATUS[status].label.toLowerCase()} only` : ''}
            <span className="font-normal text-xs text-gray-500 ml-2">
              {fmtNum(res.differences)} key{res.differences === 1 ? '' : 's'} differ
              {res.rows_truncated ? ` — the ${fmtNum(res.rows.length)} biggest${res.measures[0] ? ` by |Δ ${res.measures[0]}|` : ''} shown; download for all` : ''}
            </span>
          </div>
          <GhTable id="cmp_rows" prefsPrefix={PREFS} exportPage={PAGE} rows={diffRows} columns={rowColumns}
            csvName={`archive_${res.a}_vs_${res.b}`} stickyFirst emptyText={`Nothing differs between ${A} and ${B}`} />
        </>
      )}
    </div>
  )
}
