import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw, X, History } from 'lucide-react'
import toast from 'react-hot-toast'
import { getDataAPI, getDataChangesExport } from '@/services/api'
import { GhTable, saveBlob, fmt } from '@/components/reports/GhTable'
import { filterActive } from '@/components/facons/ColumnFilter'
import { fmtNum, errText } from '@/components/getdata/gdUtils'
import { todayIst } from '@/utils/istTime'
import useAuthStore from '@/store/authStore'

// Get Data › Archive › Changes (user, 2026-12-16): what each load of a job changed — key, column, old value, new
// value — for a job with Keep change history on. Filters, search and sort run on the server over every change
// (get_data_history.changes); a click on a key shows everything that ever changed for it.
const TYPE = {
  Changed: 'bg-amber-100 text-amber-800',
  New: 'bg-green-100 text-green-700',
  Gone: 'bg-red-100 text-red-700',
}
const TYPE_TIP = { Changed: 'The value differs from the load before', New: 'Was not in the load before', Gone: 'Is not in this load any more' }
const SORT = { key: 'day', dir: 'desc' }
const addDays = (iso, n) => {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, d + n)).toISOString().slice(0, 10)   // plain dates, no clock in it
}
const fmtDay = (d) => (d ? new Date(`${String(d).slice(0, 10)}T00:00:00`)
  .toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' }) : '')

export default function ChangesTab({ jobId, job, prefsPrefix, page, runId, fromDay, tick }) {
  const can = useAuthStore(s => s.can)
  const canExport = can(page, 'EXPORT')
  const today = todayIst()
  const [from, setFrom] = useState(fromDay && fromDay < addDays(today, -29) ? fromDay : addDays(today, -29))
  const [to, setTo] = useState(today)
  const [oneKey, setOneKey] = useState('')
  const before = useRef(null)              // the filters to come back to from one key
  const [filters, setFilters] = useState(() => (runId ? { run_id: { sel: [String(runId)] } } : {}))
  const [search, setSearch] = useState('')
  const [sort, setSortRaw] = useState(SORT)
  const setSort = useCallback((u) => setSortRaw(s => (typeof u === 'function' ? u(s) : u) || SORT), [])
  const [d, setD] = useState(null)
  const [busy, setBusy] = useState(true)
  const [err, setErr] = useState(null)
  const [dl, setDl] = useState(false)
  const seq = useRef(0)

  const params = useMemo(() => {
    const on = Object.fromEntries(Object.entries(filters).filter(([, f]) => filterActive(f)))
    return {
      ...(oneKey ? { key: oneKey } : { date_from: from, date_to: to }),
      sort_key: sort.key, sort_dir: sort.dir,
      ...(Object.keys(on).length ? { cols: JSON.stringify(on) } : {}),
      ...(search.trim() ? { q: search.trim() } : {}),
    }
  }, [oneKey, from, to, filters, search, sort])
  const ask = JSON.stringify(params)
  useEffect(() => {
    if (!oneKey && (!from || !to)) return undefined
    const n = ++seq.current
    setBusy(true)
    const t = setTimeout(() => {           // let typing settle first
      getDataAPI.changes(jobId, params)
        .then(({ data }) => { if (n === seq.current) { setD(data.data); setErr(null) } })
        .catch(e => { if (n === seq.current) setErr(errText(e, 'Could not load the changes')) })
        .finally(() => { if (n === seq.current) setBusy(false) })
    }, 350)
    return () => clearTimeout(t)
  }, [jobId, ask, tick])   // eslint-disable-line react-hooks/exhaustive-deps

  const openKey = (k) => {
    before.current = { filters, search, sort }
    setFilters({}); setSearch(''); setSortRaw(SORT); setOneKey(k)
  }
  const closeKey = () => {
    const b = before.current || { filters: {}, search: '', sort: SORT }
    setFilters(b.filters); setSearch(b.search); setSortRaw(b.sort); setOneKey('')
  }
  const keyName = (d?.keys || []).join(' | ') || 'Key'
  const columns = useMemo(() => {
    const val = (k, label, tip) => ({ key: k, label, w: 190, tip, value: r => r[k] ?? '',
      render: r => (r[k] == null ? (r.type === 'Changed' ? <span className="text-gray-400">(blank)</span> : '') : <span className={k === 'new_value' ? 'font-medium text-gray-900' : 'text-gray-600'}>{r[k]}</span>) })
    return [
      { key: 'day', label: 'Date', w: 100, tip: 'The day of the load that brought the change (IST)',
        render: r => <span title={`${String(r.changed_at || '').slice(11)} IST`}>{fmtDay(r.day)}</span> },
      { key: 'key_value', label: keyName, w: 150, tip: 'Click one to see everything that changed for it',
        render: r => (oneKey ? <span className="font-mono">{r.key_value}</span>
          : <button onClick={() => openKey(r.key_value)} className="font-mono text-primary-700 hover:underline">{r.key_value}</button>) },
      { key: 'column_name', label: 'Column', w: 130, tip: 'The column that changed (blank = the whole row came or went)', render: r => <span className="font-mono">{r.column_name || ''}</span> },
      val('old_value', 'Old value', 'What the load before had'),
      val('new_value', 'New value', 'What this load brought'),
      { key: 'type', label: 'Type', w: 80, tip: 'Changed = the value differs · New = the row came · Gone = the row went',
        render: r => <span className={`text-[11px] px-1.5 py-0.5 rounded ${TYPE[r.type]}`} title={TYPE_TIP[r.type]}>{r.type}</span> },
      { key: 'run_id', label: 'Run', w: 80, tip: 'The run that brought it (Run History)', render: r => <span className="font-mono text-xs">#{r.run_id}</span> },
    ]
  }, [keyName, oneKey, filters, search, sort])   // eslint-disable-line react-hooks/exhaustive-deps

  const valuesOf = useCallback((k) => {
    const v = d?.values?.[k]
    if (!v) return null
    return { values: v.values, counts: v.counts,
      note: v.total > v.values.length ? `The ${fmt(v.values.length)} values with the most changes, of ${fmt(v.total)} — type in the box to filter all` : undefined }
  }, [d])
  const server = useMemo(() => ({ total: d?.total ?? 0, valuesOf }), [d, valuesOf])

  const download = async () => {
    if (dl) return
    setDl(true)
    const id = toast.loading('Preparing the file…')
    try { saveBlob(await getDataChangesExport(jobId, params), `${d?.target_table || 'changes'}_changes.xlsx`); toast.success('Downloaded', { id }) }
    catch (e) { toast.error(errText(e, 'Download failed'), { id }) } finally { setDl(false) }
  }

  const off = job && !job.history_on
  const empty = !d ? 'Reading…' : !(job?.changes > 0) && !d.total
    ? 'No change yet. The first comparison is made on the next load.' : 'No change for these dates and filters'

  if (off && !job.changes) {
    return (
      <div className="card p-10 text-center text-sm text-gray-500 space-y-2">
        <History size={32} className="mx-auto text-gray-300" />
        <div>This job keeps no change history.</div>
        <div className="text-xs">On <Link to="/get-data/snowflake/jobs" className="text-primary-600 underline">Sync Jobs</Link>, edit the job and tick <b>Keep change history</b>.</div>
      </div>
    )
  }
  return (
    <div className="space-y-3">
      <div className="card p-3 flex flex-wrap items-end gap-4 text-sm">
        {oneKey ? (
          <span className="inline-flex items-center gap-2 bg-primary-50 border border-primary-200 text-primary-800 rounded-lg px-3 py-1.5">
            All changes of <b className="font-mono">{oneKey}</b>
            <button onClick={closeKey} title="Back to the dates" className="hover:text-primary-900"><X size={14} /></button>
          </span>
        ) : (
          <>
            <div><label className="label">From</label><input type="date" className="input w-auto" value={from} max={to} onChange={e => setFrom(e.target.value)} /></div>
            <div><label className="label">To</label><input type="date" className="input w-auto" value={to} min={from} max={today} onChange={e => setTo(e.target.value)} /></div>
          </>
        )}
        <div className="text-xs text-gray-500 pb-2">
          {d && <><b className="text-gray-900">{fmtNum(d.total)}</b> change{d.total === 1 ? '' : 's'}</>}
          {job && <> · kept {job.history_days} day{job.history_days === 1 ? '' : 's'}</>}
          {off && <span className="text-amber-700"> · Keep change history is off now, nothing new is added</span>}
          {busy && <RefreshCw size={12} className="animate-spin inline ml-2" />}
        </div>
      </div>
      {err && <div className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{err}</div>}
      <div className={busy && d ? 'opacity-60' : ''}>
        <GhTable id="changes" prefsPrefix={prefsPrefix} exportPage={page} rows={d?.rows || []} columns={columns} rowKey={r => r.id}
          filters={filters} onFilters={setFilters} search={search} onSearch={setSearch} sortState={sort} onSortState={setSort}
          server={server} csvName="changes" ssn={false}
          exportExtra={canExport && d?.total ? [{ label: dl ? 'Preparing…' : `Excel — all ${fmt(d.total)} changes`, onClick: download }] : []}
          emptyText={empty} />
      </div>
    </div>
  )
}
