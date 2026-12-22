import { Fragment, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import {
  RefreshCw, Plus, Play, Pencil, Trash2, Power, X, FlaskConical, RotateCcw, Clock, History, Square,
  CheckCircle, Hourglass, Moon, AlertTriangle, Search, Mail, Send, Archive, ChevronDown, ChevronRight, Tag, ArrowLeft, GitCompare,
} from 'lucide-react'
import toast from 'react-hot-toast'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { getDataAPI } from '@/services/api'
import {
  fmtNum, fmtIST, scheduleText, StatusPill, MODE_LABEL, SnowflakeBanner, CheckList, errText,
  useGetDataPerms, RunTimes, RunWarning, runWarning,
} from '@/components/getdata/gdUtils'

// Job categories (user, 2026-11-19: "categorise jobs so that I can manage them properly"):
// GD_JOB.CATEGORY, free text; the list groups by it and filters on it.
const NO_CATEGORY = '__NONE__'
const CATEGORY_MAX = 60
const LS_CAT = 'gd.jobs.category'            // the picked filter, per viewer
const LS_FOLDED = 'gd.jobs.foldedCategories'  // groups folded away, per viewer
const lsGet = (k, fallback) => { try { const v = localStorage.getItem(k); return v == null ? fallback : JSON.parse(v) } catch { return fallback } }
const lsSet = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)) } catch { /* private window: no memory */ } }

const WD = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
// "When the source changes" settings (server: get_data_watch.clean_watch_config).
const blankWatch = {
  tables: [], check_every_min: 5, quiet_min: 10, window_start: '06:00', window_end: '22:00',
  weekdays: [0, 1, 2, 3, 4, 5, 6], min_gap_min: 60, safety_on: true, safety_time: '09:00',
}
const blank = {
  job_name: '', description: '', source_object: '', target_table: '', load_mode: 'replace',
  use_prefix: true, target_prefix: 'GD_SF_', replace_existing: false,
  key_cols: '', watermark_col: '', trigger_type: 'schedule', freq: 'daily', times: ['07:00'],
  weekdays: [0], days: '1', every_n_hours: 6, win_start: '', win_end: '',
  retry_on_fail: true, retry_delay_min: 15, enabled: true, loader: 'bulk', allow_empty: false,
  column_map: [], watch: blankWatch,
  archive_on: false, archive_days: 30, archive_date_col: '', category: '',
  history_on: false, history_days: 365, history_skip: null,
}
const FQ_NAME = /^[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*\.[A-Za-z_][A-Za-z0-9_$]*$/

// Column mapping: [{ source, name, load }] — rename / skip Snowflake columns.
const LOCAL_NAME = /^[A-Za-z][A-Za-z0-9_]{0,119}$/

// Keep saved names/choices for columns still in Snowflake; new ones start as-is.
const mergeColumns = (cols, map) => {
  const by = Object.fromEntries((map || []).map(e => [e.source.toUpperCase(), e]))
  return cols.map(c => {
    const e = by[c.name.toUpperCase()]
    return { source: c.name, name: e ? e.name : c.name, load: e ? e.load !== false : true }
  })
}

// Same rules as the server (get_data_sync_service._clean_column_map).
const columnIssues = (map, keyList, wm) => {
  const row = {}, general = []
  const seen = {}
  const protectedCols = new Set([...keyList, ...(wm ? [wm.toUpperCase()] : [])])
  for (const e of map) {
    const src = e.source.toUpperCase()
    if (!e.load) {
      if (protectedCols.has(src)) row[src] = 'Key and watermark columns can’t be skipped'
      continue
    }
    const n = (e.name || '').trim()
    if (!LOCAL_NAME.test(n)) row[src] = 'Letters, digits and _ only, starting with a letter'
    else if (seen[n.toUpperCase()]) row[src] = `“${n}” is already used for ${seen[n.toUpperCase()]}`
    else seen[n.toUpperCase()] = e.source
  }
  if (map.length && !map.some(e => e.load)) general.push('Load at least one column')
  return { row, general, any: Object.keys(row).length > 0 || general.length > 0 }
}

const mapSummary = (map) => {
  const m = map || []
  return { renamed: m.filter(e => e.load !== false && e.name !== e.source).length,
           skipped: m.filter(e => e.load === false).length }
}

// The table name part only — the prefix is its own field (Add prefix).
const suggestTarget = (fq) => {
  const name = String(fq || '').split('.').pop().toUpperCase().replace(/^V_GD_/, '').replace(/^V_/, '')
  return name ? name.replace(/[^A-Z0-9_]/g, '_') : ''
}

// Same rules as the server (get_data_sync_service.sanitize_target) — for the
// preview while the check is on its way; the check's answer wins.
const cleanName = (v) => String(v || '').trim().replace(/[^A-Za-z0-9_]/g, '_').toUpperCase()
const composeTarget = (name, usePrefix, prefix) => {
  const n = cleanName(name).replace(/^_+|_+$/g, '')
  if (!n) return ''
  const p = cleanName(prefix)
  return usePrefix && p && !n.startsWith(p) ? p + n : n
}

// Pages that open Sync Jobs with ?from=<key> get a way back (user, 2026-12-10: "add back option in case of open page
// from report CONT%") — CONT% Plan › Monthly plans opens a grid's job (?edit=<job>&from=cont-plan).
const BACK_TO = {
  'cont-plan': { to: '/reports/cont-plan?tab=snowflake', label: 'Back to CONT% Plan' },
}

function BackLink({ back, className = '' }) {
  return (
    <Link to={back.to}
      className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold border border-indigo-200 bg-indigo-50 text-indigo-600 hover:bg-indigo-100 transition-colors ${className}`}>
      <ArrowLeft size={13} /> {back.label}
    </Link>
  )
}

export default function GetDataJobsPage() {
  const { canManage, canRun, canCreateJob, canDeleteJob, canToggleJob } = useGetDataPerms()
  const [params, setParams] = useSearchParams()
  const back = BACK_TO[params.get('from')] || null   // opened from another page (CONT% Plan): a way back
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(true)
  const [status, setStatus] = useState(null)
  const [editing, setEditing] = useState(null)
  const [deleting, setDeleting] = useState(null)
  const [busyId, setBusyId] = useState(null)
  const [settings, setSettings] = useState(null)      // GD_SETTING: { default_prefix, updated_by, updated_at }
  const [cat, setCatState] = useState(() => lsGet(LS_CAT, ''))          // '' = all, NO_CATEGORY, or a name
  const [folded, setFolded] = useState(() => new Set(lsGet(LS_FOLDED, [])))
  const [moving, setMoving] = useState(null)       // the job whose category is being set
  const [renaming, setRenaming] = useState(null)   // the category being renamed
  const setCat = (c) => { setCatState(c); lsSet(LS_CAT, c) }
  const toggleFold = (key) => setFolded(prev => {
    const n = new Set(prev)
    if (n.has(key)) n.delete(key); else n.add(key)
    lsSet(LS_FOLDED, [...n])
    return n
  })
  const timer = useRef(null)
  const defaultPrefix = settings?.default_prefix || 'GD_SF_'
  const newJob = (extra = {}) => ({ ...blank, target_prefix: defaultPrefix, ...extra })

  const load = async (quiet = false) => {
    if (!quiet) setLoading(true)
    try {
      const { data } = await getDataAPI.listJobs()
      setItems(data.data.items || [])
    } catch (e) {
      if (!quiet) toast.error(errText(e, 'Could not load jobs'))
    } finally { setLoading(false) }
  }

  useEffect(() => {
    load()
    getDataAPI.sfStatus().then(({ data }) => setStatus(data.data)).catch(() => {})
    getDataAPI.getSettings().then(({ data }) => setSettings(data.data)).catch(() => {})
  }, [])

  // Arriving from Views with ?source=… opens a prefilled new job.
  useEffect(() => {
    const src = params.get('source')
    if (src && canCreateJob) {
      setEditing(newJob({ source_object: src, target_table: suggestTarget(src) }))
      params.delete('source'); setParams(params, { replace: true })
    }
  }, [params, canCreateJob, defaultPrefix])

  useEffect(() => {
    clearTimeout(timer.current)
    const busy = items.some(j => j.LOCK_RUN_ID)
    timer.current = setTimeout(() => load(true), busy ? 4000 : 30000)
    return () => clearTimeout(timer.current)
  }, [items])

  const openEdit = (j) => {
    const c = j.SCHEDULE_CONFIG || {}
    // The name field holds the part after the prefix, so switching the prefix
    // off or changing it shows exactly what the table becomes.
    const usePrefix = j.USE_PREFIX !== false && j.USE_PREFIX !== 0
    const prefix = j.TARGET_PREFIX || 'GD_SF_'
    const tbl = j.TARGET_TABLE || ''
    setEditing({
      job_id: j.JOB_ID, job_name: j.JOB_NAME || '', description: j.DESCRIPTION || '',
      source_object: j.SOURCE_OBJECT || '',
      target_table: usePrefix && tbl.toUpperCase().startsWith(prefix.toUpperCase()) ? tbl.slice(prefix.length) : tbl,
      use_prefix: usePrefix, target_prefix: prefix, replace_existing: false,
      saved_target: tbl, adopted: !!j.TARGET_ADOPTED,
      load_mode: j.LOAD_MODE || 'replace', key_cols: (j.KEY_COLS || []).join(', '),
      watermark_col: j.WATERMARK_COL || '', watermark_value: j.WATERMARK_VALUE,
      trigger_type: j.TRIGGER_TYPE || 'manual', freq: c.freq || 'daily',
      times: c.times?.length ? c.times : ['07:00'], weekdays: c.weekdays?.length ? c.weekdays : [0],
      days: (c.days || [1]).join(', '), every_n_hours: c.every_n_hours || 6,
      win_start: c.start || '', win_end: c.end || '',
      retry_on_fail: !!j.RETRY_ON_FAIL, retry_delay_min: j.RETRY_DELAY_MIN || 15, enabled: !!j.ENABLED,
      loader: j.LOADER_PREF || 'bulk', allow_empty: !!j.ALLOW_EMPTY,
      archive_on: !!j.ARCHIVE_ON, archive_days: j.ARCHIVE_DAYS || 30, archive_date_col: j.ARCHIVE_DATE_COL || '',
      // history_skip null = never set: the form suggests the columns to leave out when it is ticked
      history_on: !!j.HISTORY_ON, history_days: j.HISTORY_DAYS || 365,
      history_skip: j.HISTORY_ON || (j.HISTORY_SKIP || []).length ? (j.HISTORY_SKIP || []) : null,
      category: j.CATEGORY || '',
      column_map: (j.COLUMN_MAP || []).map(e => ({ source: e.source, name: e.name, load: e.load !== false })),
      watch: j.WATCH_CONFIG ? {
        tables: j.WATCH_CONFIG.tables || [], check_every_min: j.WATCH_CONFIG.check_every_min ?? 5,
        quiet_min: j.WATCH_CONFIG.quiet_min ?? 10, min_gap_min: j.WATCH_CONFIG.min_gap_min ?? 60,
        window_start: j.WATCH_CONFIG.window_start || '', window_end: j.WATCH_CONFIG.window_end || '',
        weekdays: j.WATCH_CONFIG.weekdays || blankWatch.weekdays,
        safety_on: !!j.WATCH_CONFIG.safety_time, safety_time: j.WATCH_CONFIG.safety_time || '09:00',
      } : blankWatch,
    })
  }

  // Arriving with ?edit=<job id> (CONT% Plan › Monthly plans › a grid's schedule) opens that job's form.
  useEffect(() => {
    const id = Number(params.get('edit'))
    if (!id || !items.length) return
    const j = items.find(x => Number(x.JOB_ID) === id)
    params.delete('edit'); setParams(params, { replace: true })
    if (j && canManage) openEdit(j)
  }, [params, items, canManage])

  const run = async (j, fullReload = false) => {
    if (fullReload && !await confirmDialog({
      tone: 'warn', title: `Full reload of "${j.JOB_NAME}"?`,
      body: `It reads the whole source again, replaces ${j.TARGET_TABLE} and resets the watermark.`,
      confirmLabel: 'Full reload',
    })) return
    setBusyId(j.JOB_ID)
    try {
      const { data } = await getDataAPI.runJob(j.JOB_ID, fullReload)
      toast.success(data.message || 'Run started')
      load(true)
    } catch (e) {
      toast.error(errText(e, 'Could not start the run'))
    } finally { setBusyId(null) }
  }

  const stop = async (j) => {
    if (!await confirmDialog({
      tone: 'danger', title: `Stop run #${j.LOCK_RUN_ID} of "${j.JOB_NAME}"?`,
      body: `The load is cancelled and ${j.TARGET_TABLE} keeps the data it has now.`,
      footnote: 'A run that has already started to swap or merge into the table cannot be stopped and will finish.',
      confirmLabel: 'Stop the run', cancelLabel: 'Keep it running',
    })) return
    setBusyId(j.JOB_ID)
    try {
      const { data } = await getDataAPI.stopRun(j.LOCK_RUN_ID)
      toast.success(data.message || 'Stopping…')
      load(true)
    } catch (e) {
      toast.error(errText(e, 'Could not stop the run'))
      load(true)
    } finally { setBusyId(null) }
  }

  const toggle = async (j) => {
    try { await getDataAPI.enableJob(j.JOB_ID, !j.ENABLED); load(true) }
    catch (e) { toast.error(errText(e)) }
  }

  // Categories in use, the filter and the groups shown (jobs without one come last).
  const categories = useMemo(() => [...new Set(items.map(j => j.CATEGORY).filter(Boolean))]
    .sort((a, b) => a.localeCompare(b)), [items])
  const anyCategory = categories.length > 0
  const countOf = (key) => items.filter(j => (key === NO_CATEGORY ? !j.CATEGORY : j.CATEGORY === key)).length
  const noCatCount = countOf(NO_CATEGORY)
  // a remembered filter whose category is gone shows everything
  const activeCat = cat === NO_CATEGORY ? (noCatCount && anyCategory ? cat : '') : (categories.includes(cat) ? cat : '')
  const shown = activeCat ? items.filter(j => (activeCat === NO_CATEGORY ? !j.CATEGORY : j.CATEGORY === activeCat)) : items
  const groups = anyCategory
    ? [...categories.map(c => ({ key: c, name: c, jobs: shown.filter(j => j.CATEGORY === c) })),
       { key: NO_CATEGORY, name: null, jobs: shown.filter(j => !j.CATEGORY) }].filter(g => g.jobs.length)
    : [{ key: '', name: null, jobs: shown }]

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          {back && <BackLink back={back} className="mb-2" />}
          <h1 className="text-2xl font-bold text-gray-900 flex items-center gap-2"><RefreshCw size={24} /> Sync Jobs</h1>
          <p className="text-gray-500 text-sm mt-0.5">Copy a Snowflake view or table into a local table in Rep_data, on a schedule (IST) or with Run now.</p>
          <DefaultPrefix settings={settings} canEdit={canManage} onSaved={setSettings} />
          <FailMail settings={settings} canEdit={canManage} onSaved={setSettings} />
        </div>
        <div className="flex gap-2 shrink-0 whitespace-nowrap">
          <button onClick={() => load()} className="btn-secondary"><RefreshCw size={16} className={loading ? 'animate-spin' : ''} /> Refresh</button>
          {canCreateJob && <button onClick={() => setEditing(newJob())} className="btn-primary"><Plus size={16} /> New job</button>}
        </div>
      </div>

      <SnowflakeBanner status={status} />

      {items.length > 0 && (anyCategory ? (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-gray-500 mr-1 flex items-center gap-1"><Tag size={12} /> Category</span>
          {[['', 'All', items.length], ...categories.map(c => [c, c, countOf(c)]),
            ...(noCatCount ? [[NO_CATEGORY, 'No category', noCatCount]] : [])].map(([k, label, n]) => (
            <button key={k || '_all'} onClick={() => setCat(k)}
              className={`px-2.5 py-1 rounded-full border transition-colors ${activeCat === k
                ? 'bg-primary-600 border-primary-600 text-white'
                : 'bg-white border-gray-300 text-gray-700 hover:bg-gray-50'}`}>
              {label} <span className={activeCat === k ? 'text-primary-100' : 'text-gray-400'}>{n}</span>
            </button>
          ))}
        </div>
      ) : canManage && (
        <div className="text-xs text-gray-500 flex items-center gap-1.5">
          <Tag size={12} /> Group the jobs by giving each a category: the <Tag size={11} className="inline" /> button on a job, or Edit › Category.
        </div>
      ))}

      {!loading && items.length === 0 ? (
        <div className="card p-12 text-center text-gray-500 text-sm">
          <RefreshCw size={32} className="mx-auto mb-2 text-gray-300" />
          No sync jobs yet. {canCreateJob && <>Create one with “New job”, or pick a view on <Link to="/get-data/snowflake/views" className="text-primary-600 underline">Snowflake Views</Link>.</>}
        </div>
      ) : (
        <div className="card p-0 overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-gray-50 text-gray-600 text-xs uppercase">
                <tr>
                  <th className="px-4 py-2 text-left">Job</th>
                  <th className="px-4 py-2 text-left">Source → local table</th>
                  <th className="px-4 py-2 text-left">Mode</th>
                  <th className="px-4 py-2 text-left">Schedule (IST)</th>
                  <th className="px-4 py-2 text-left">Last run</th>
                  <th className="px-4 py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {groups.map(g => (
                  <Fragment key={g.key || '_all'}>
                  {anyCategory && (() => {
                    const isFolded = folded.has(g.key)
                    const failed = g.jobs.filter(j => !j.LOCK_RUN_ID && j.LAST_STATUS === 'failed').length
                    const running = g.jobs.filter(j => j.LOCK_RUN_ID).length
                    return (
                      <tr className="bg-gray-50/80">
                        <td colSpan={6} className="px-4 py-1.5">
                          <div className="flex items-center gap-2 text-xs">
                            <button onClick={() => toggleFold(g.key)} title={isFolded ? 'Show these jobs' : 'Fold these jobs away'}
                              className="flex items-center gap-1.5 font-semibold text-gray-800 hover:text-gray-950">
                              {isFolded ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
                              <Tag size={12} className={g.name ? 'text-indigo-500' : 'text-gray-400'} />
                              {g.name || 'No category'}
                            </button>
                            {activeCat ? (
                              <span className="text-gray-500">{g.jobs.length} job{g.jobs.length === 1 ? '' : 's'}</span>
                            ) : (
                              <button onClick={() => setCat(g.key)} title="Show only these jobs"
                                className="text-primary-600 hover:underline">{g.jobs.length} job{g.jobs.length === 1 ? '' : 's'}</button>
                            )}
                            {running > 0 && <span className="text-amber-700">{running} running</span>}
                            {failed > 0 && <span className="text-red-600">{failed} failed last run</span>}
                            {canManage && g.name && (
                              <button onClick={() => setRenaming(g.name)} title={`Rename "${g.name}" on every job in it`}
                                className="ml-1 p-1 text-gray-400 hover:text-gray-700 hover:bg-gray-100 rounded"><Pencil size={12} /></button>
                            )}
                          </div>
                        </td>
                      </tr>
                    )
                  })()}
                  {!folded.has(g.key) && g.jobs.map(j => (
                  <tr key={j.JOB_ID} className="hover:bg-gray-50 align-top">
                    <td className="px-4 py-2.5">
                      <div className="font-medium text-gray-900 flex items-center gap-2">
                        {j.JOB_NAME}
                        {!j.ENABLED && <span className="text-[10px] px-1.5 py-0.5 rounded bg-gray-100 text-gray-500">disabled</span>}
                      </div>
                      {j.DESCRIPTION && <div className="text-xs text-gray-400">{j.DESCRIPTION}</div>}
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="font-mono text-xs text-gray-700 break-all">{j.SOURCE_OBJECT}</div>
                      <div className="font-mono text-xs text-gray-400">→ {j.TARGET_TABLE}
                        {j.TARGET_ADOPTED ? <span className="ml-1.5 font-sans text-[10px] px-1.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200"
                          title="This table existed before the job took it over (it was not made by Get Data)">existing table</span> : null}
                      </div>
                    </td>
                    <td className="px-4 py-2.5 text-xs">
                      {MODE_LABEL[j.LOAD_MODE] || j.LOAD_MODE}
                      <span className="text-gray-400"> · {j.LOADER_PREF === 'classic' ? 'classic' : 'bulk'}</span>
                      {j.COLUMN_MAP?.length > 0 && (() => {
                        const s = mapSummary(j.COLUMN_MAP)
                        return <div className="text-primary-700">{s.renamed} renamed{s.skipped ? ` · ${s.skipped} skipped` : ''}</div>
                      })()}
                      {j.LOAD_MODE === 'incremental' && (
                        <div className="text-gray-400">on {j.WATERMARK_COL}{j.WATERMARK_VALUE ? ` ≥ ${j.WATERMARK_VALUE}` : ' · first run loads all'}</div>
                      )}
                    </td>
                    <td className="px-4 py-2.5 text-xs max-w-[260px]">
                      <div className="text-gray-700">{scheduleText(j)}</div>
                      {j.TRIGGER_TYPE === 'on_change' && (
                        <div className="text-gray-400" title={(j.WATCH_CONFIG?.tables || []).join('\n')}>
                          watching {j.WATCH_CONFIG?.tables?.length || 0} table{j.WATCH_CONFIG?.tables?.length === 1 ? '' : 's'}
                          {j.ENABLED && j.NEXT_RUN_AT ? ` · safety ${fmtIST(j.NEXT_RUN_AT)}` : ''}
                        </div>
                      )}
                      {j.ENABLED && j.RETRY_AT && <div className="text-amber-700">retry {fmtIST(j.RETRY_AT)}</div>}
                      {j.ENABLED && j.TRIGGER_TYPE === 'schedule' && j.NEXT_RUN_AT && <div className="text-gray-400">next {fmtIST(j.NEXT_RUN_AT)}</div>}
                      {j.ENABLED && j.TRIGGER_TYPE === 'on_change' && <WatchStatus j={j} />}
                    </td>
                    <td className="px-4 py-2.5 text-xs min-w-[170px]">
                      {j.LOCK_RUN_ID ? <Progress j={j} /> : j.LAST_STATUS ? (
                        <div>
                          <StatusPill status={j.LAST_STATUS}>{j.LAST_STATUS}{j.LAST_STATUS === 'success' && j.LAST_ROWS != null ? ` · ${fmtNum(j.LAST_ROWS)}` : ''}</StatusPill>
                          <div className="text-gray-400 mt-0.5">{fmtIST(j.LAST_RUN_AT)}</div>
                          <RunTimes total={j.LAST_TOTAL_MS} load={j.LAST_LOAD_MS} archive={j.LAST_ARCHIVE_MS} wait={j.LAST_WAIT_MS}
                            archiveFailed={j.LAST_ARCHIVE_STATUS === 'failed'} className="mt-0.5" />
                          {j.LAST_STATUS === 'failed' && <div className="text-red-600 line-clamp-2 max-w-xs" title={j.LAST_MESSAGE || ''}>{j.LAST_MESSAGE}</div>}
                          <RunWarning text={runWarning(j.LAST_STATUS, j.LAST_MESSAGE)} />
                          {j.LAST_STATUS === 'stopped' && <div className="text-orange-700 line-clamp-2 max-w-xs" title={j.LAST_MESSAGE || ''}>{j.LAST_MESSAGE}</div>}
                        </div>
                      ) : <span className="text-gray-400">never run</span>}
                    </td>
                    <td className="px-4 py-2.5">
                      <div className="flex items-center justify-end gap-1">
                        {canRun && (j.LOCK_RUN_ID ? (
                          <button onClick={() => stop(j)} disabled={busyId === j.JOB_ID || !!j.RUN_STOP_REQUESTED_AT}
                            title={j.RUN_STOP_REQUESTED_AT ? 'Stopping…' : `Stop run #${j.LOCK_RUN_ID}`}
                            className="p-1.5 text-red-600 hover:bg-red-50 rounded disabled:opacity-40">
                            {busyId === j.JOB_ID ? <RefreshCw size={15} className="animate-spin" /> : <Square size={15} fill="currentColor" />}
                          </button>
                        ) : (
                          <button onClick={() => run(j)} disabled={busyId === j.JOB_ID} title="Run now"
                            className="p-1.5 text-primary-600 hover:bg-primary-50 rounded disabled:opacity-40">
                            {busyId === j.JOB_ID ? <RefreshCw size={15} className="animate-spin" /> : <Play size={15} />}
                          </button>
                        ))}
                        {canRun && j.LOAD_MODE === 'incremental' && (
                          <button onClick={() => run(j, true)} disabled={!!j.LOCK_RUN_ID} title="Full reload (resets the watermark)"
                            className="p-1.5 text-gray-500 hover:bg-gray-100 rounded disabled:opacity-40"><RotateCcw size={15} /></button>
                        )}
                        <Link to={`/get-data/runs?job_id=${j.JOB_ID}`} title="Run history" className="p-1.5 text-gray-500 hover:bg-gray-100 rounded"><History size={15} /></Link>
                        {!!j.ARCHIVE_ON && <Link to={`/get-data/archive?job_id=${j.JOB_ID}`} title={`Archive — keeps ${j.ARCHIVE_DAYS || 30} days in ${j.TARGET_TABLE}__ARCH`}
                            className="p-1.5 text-gray-500 hover:bg-gray-100 rounded"><Archive size={15} /></Link>}
                        {!!j.HISTORY_ON && <Link to={`/get-data/archive?job_id=${j.JOB_ID}&tab=changes`} title={`Changes — what each load changed, kept ${j.HISTORY_DAYS || 365} days`}
                            className="p-1.5 text-gray-500 hover:bg-gray-100 rounded"><GitCompare size={15} /></Link>}
                        {canToggleJob && <button onClick={() => toggle(j)}
                            title={j.ENABLED ? 'Disable the schedule (a run in progress keeps going — use Stop for that)' : 'Enable the schedule'}
                            className={`p-1.5 rounded hover:bg-gray-100 ${j.ENABLED ? 'text-green-600' : 'text-gray-400'}`}><Power size={15} /></button>}
                        {canManage && <button onClick={() => setMoving(j)}
                            title={j.CATEGORY ? `Category: ${j.CATEGORY} — move to another` : 'Give it a category'}
                            className={`p-1.5 rounded hover:bg-gray-100 ${j.CATEGORY ? 'text-indigo-500' : 'text-gray-400'}`}><Tag size={15} /></button>}
                        {canManage && <button onClick={() => openEdit(j)} title="Edit" className="p-1.5 text-gray-500 hover:bg-gray-100 rounded"><Pencil size={15} /></button>}
                        {canDeleteJob && <button onClick={() => setDeleting(j)} title={j.LOCK_RUN_ID ? 'Stop the run before deleting' : 'Delete'} disabled={!!j.LOCK_RUN_ID}
                            className="p-1.5 text-red-500 hover:bg-red-50 rounded disabled:opacity-40"><Trash2 size={15} /></button>}
                      </div>
                    </td>
                  </tr>
                  ))}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {editing && <JobModal initial={editing} categories={categories} back={back} onClose={() => setEditing(null)} onSaved={() => { setEditing(null); load(true) }} />}
      {deleting && <DeleteDialog job={deleting} onClose={() => setDeleting(null)} onDone={() => { setDeleting(null); load(true) }} />}
      {moving && (
        <CategoryDialog title={`Category of ${moving.JOB_NAME}`} initial={moving.CATEGORY || ''}
          categories={categories.filter(c => c !== moving.CATEGORY)}
          note="Pick one or type a new name. Blank = no category."
          onClose={() => setMoving(null)}
          onSave={async (v) => {
            const { data } = await getDataAPI.setJobCategory(moving.JOB_ID, v)
            toast.success(data.message || 'Saved')
            setMoving(null); load(true)
          }} />
      )}
      {renaming && (
        <CategoryDialog title={`Rename category ${renaming}`} initial={renaming}
          categories={categories.filter(c => c !== renaming)}
          note={`Renames it on all ${countOf(renaming)} job(s) in it. A name that exists already merges the two; blank takes the jobs out of the category.`}
          onClose={() => setRenaming(null)}
          onSave={async (v) => {
            const { data } = await getDataAPI.renameCategory(renaming, v)
            toast.success(data.message || 'Renamed')
            if (cat === renaming) setCat(data.data?.to || '')
            setRenaming(null); load(true)
          }} />
      )}
    </div>
  )
}

// Set one job's category, or rename one: a name box with the categories in use to pick from.
function CategoryDialog({ title, initial, categories, note, onClose, onSave }) {
  const [v, setV] = useState(initial)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState(null)
  const submit = async (e) => {
    e.preventDefault()
    const name = v.trim().replace(/\s+/g, ' ')
    if (name.length > CATEGORY_MAX) { setErr(`${CATEGORY_MAX} characters at most`); return }
    setBusy(true); setErr(null)
    try { await onSave(name) } catch (ex) { setErr(errText(ex, 'Could not save')); setBusy(false) }
  }
  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <form onSubmit={submit} className="bg-white rounded-xl shadow-2xl w-full max-w-md" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between px-5 py-3 border-b">
          <h3 className="font-semibold text-gray-900 flex items-center gap-2 min-w-0"><Tag size={16} className="text-indigo-500 shrink-0" /> <span className="truncate">{title}</span></h3>
          <button type="button" onClick={onClose} className="p-1 text-gray-400 hover:text-gray-700"><X size={18} /></button>
        </div>
        <div className="p-5 space-y-3">
          <input autoFocus className="input" list="gd-category-pick" maxLength={CATEGORY_MAX} value={v}
            onChange={e => { setV(e.target.value); setErr(null) }} placeholder="e.g. Stock, Masters" />
          <datalist id="gd-category-pick">{categories.map(c => <option key={c} value={c} />)}</datalist>
          {categories.length > 0 && (
            <div className="flex flex-wrap gap-1.5">
              {categories.map(c => (
                <button type="button" key={c} onClick={() => { setV(c); setErr(null) }}
                  className={`text-xs px-2 py-0.5 rounded-full border ${v === c ? 'bg-indigo-50 border-indigo-300 text-indigo-700' : 'border-gray-300 text-gray-600 hover:bg-gray-50'}`}>{c}</button>
              ))}
            </div>
          )}
          <p className="text-xs text-gray-500">{note}</p>
          {err && <div className="text-xs text-red-600">{err}</div>}
        </div>
        <div className="px-5 py-3 border-t flex justify-end gap-2">
          <button type="button" onClick={onClose} className="btn-secondary">Cancel</button>
          <button type="submit" disabled={busy} className="btn-primary">{busy && <RefreshCw size={14} className="animate-spin" />} Save</button>
        </div>
      </form>
    </div>
  )
}

// The change watcher's last word on an on-change job (GD_JOB.CHECK_STATE / CHECK_MESSAGE).
const WATCH_STATE = {
  up_to_date: ['text-green-700', CheckCircle],
  waiting_quiet: ['text-amber-700', Hourglass],
  waiting_gap: ['text-amber-700', Clock],
  waiting_window: ['text-gray-500', Moon],
  started: ['text-primary-700', RefreshCw],
  running: ['text-primary-700', RefreshCw],
  error: ['text-red-600', AlertTriangle],
}

function WatchStatus({ j }) {
  const [cls, Icon] = WATCH_STATE[j.CHECK_STATE] || ['text-gray-500', Clock]
  return (
    <div className={`mt-0.5 flex items-start gap-1 ${cls}`}
      title={`${j.CHECK_MESSAGE || 'Checking soon'}${j.CHECKED_AT ? `\nChecked ${fmtIST(j.CHECKED_AT)}` : ''}`}>
      <Icon size={12} className="mt-[1px] shrink-0" />
      <span className="line-clamp-2">{j.CHECK_MESSAGE || 'Checking soon'}</span>
    </div>
  )
}

function Progress({ j }) {
  const pct = j.RUN_SOURCE_ROWS ? Math.min(100, Math.round((j.RUN_ROWS_LOADED || 0) / j.RUN_SOURCE_ROWS * 100)) : null
  return (
    <div>
      {j.RUN_STOP_REQUESTED_AT
        ? <StatusPill status="stopped">stopping · #{j.LOCK_RUN_ID}</StatusPill>
        : <StatusPill status="running">running · #{j.LOCK_RUN_ID}</StatusPill>}
      <div className="text-gray-600 mt-1">{j.RUN_STEP || 'Starting'}</div>
      {j.RUN_STOP_REQUESTED_AT && <div className="text-orange-700">Stop requested by {j.RUN_STOP_REQUESTED_BY || 'a user'}</div>}
      {j.RUN_SOURCE_ROWS != null && (
        <>
          <div className="h-1.5 bg-gray-100 rounded mt-1 overflow-hidden"><div className="h-full bg-amber-400" style={{ width: `${pct}%` }} /></div>
          <div className="text-gray-400 mt-0.5">{fmtNum(j.RUN_ROWS_LOADED || 0)} of {fmtNum(j.RUN_SOURCE_ROWS)}</div>
        </>
      )}
    </div>
  )
}

function JobModal({ initial, categories = [], back = null, onClose, onSaved }) {
  const { canToggleJob } = useGetDataPerms()      // Enabled on an existing job = Active / Inactive
  const [f, setF] = useState(initial)
  const [views, setViews] = useState([])
  const [test, setTest] = useState(null)
  const [testing, setTesting] = useState(false)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState(null)
  const [targetTouched, setTargetTouched] = useState(!!initial.job_id || !!initial.target_table)
  const set = (k, v) => { setF(p => ({ ...p, [k]: v })); setErr(null) }
  // A different table needs its own "Replace this existing table" tick.
  const setTarget = (k, v) => { setF(p => ({ ...p, [k]: v, replace_existing: false })); setErr(null) }

  // What the job would load into and what is there now (server: target_status).
  const [tcheck, setTcheck] = useState(null)
  const checkSeq = useRef(0)
  useEffect(() => {
    if (!String(f.target_table || '').trim()) { setTcheck(null); return }
    const seq = ++checkSeq.current
    const t = setTimeout(() => {
      getDataAPI.targetCheck({ target_table: f.target_table, use_prefix: !!f.use_prefix,
        target_prefix: f.target_prefix || '', ...(f.job_id ? { job_id: f.job_id } : {}) })
        .then(({ data }) => { if (seq === checkSeq.current) setTcheck(data.data) })
        .catch(e => { if (seq === checkSeq.current) setTcheck({ ok: false, state: 'error', message: errText(e, 'Could not check the table') }) })
    }, 350)
    return () => clearTimeout(t)
  }, [f.target_table, f.use_prefix, f.target_prefix, f.job_id])

  useEffect(() => {
    getDataAPI.listViews().then(({ data }) => setViews(data.data.items || [])).catch(() => {})
  }, [])

  const [mapNote, setMapNote] = useState(null)

  const setSource = (v) => {
    // A different source has different columns — its mapping starts over.
    setF(p => ({ ...p, source_object: v, target_table: targetTouched ? p.target_table : suggestTarget(v),
                 column_map: [], watch: { ...(p.watch || blankWatch), tables: [] } }))
    setTest(null); setMapNote(null)
  }

  const runTest = async () => {
    if (!f.source_object.trim()) { setErr('Pick a source first'); return }
    setTesting(true); setTest(null)
    try {
      const { data } = await getDataAPI.testJob({ source_object: f.source_object, load_mode: f.load_mode,
        key_cols: f.key_cols, watermark_col: f.watermark_col })
      setTest(data.data)
      const cols = data.data.columns || []
      if (cols.length) {
        const present = new Set(cols.map(c => c.name.toUpperCase()))
        const gone = (f.column_map || []).filter(e => !present.has(e.source.toUpperCase())).map(e => e.source)
        setMapNote(gone.length ? `No longer in Snowflake, removed from the list: ${gone.join(', ')}` : null)
        setF(p => ({ ...p, column_map: mergeColumns(cols, p.column_map) }))
      }
    } catch (e) {
      setTest({ ok: false, checks: [{ label: 'Check', ok: false, detail: errText(e) }], columns: [] })
    } finally { setTesting(false) }
  }

  const keyList = String(f.key_cols || '').split(/[,\s]+/).filter(Boolean).map(k => k.toUpperCase())
  const toggleKey = (name) => {
    const u = name.toUpperCase()
    const next = keyList.includes(u) ? keyList.filter(k => k !== u) : [...keyList, u]
    set('key_cols', next.join(', '))
  }

  const payload = () => {
    let schedule_config = null
    if (f.trigger_type === 'schedule') {
      if (f.freq === 'every_n_hours') {
        schedule_config = { freq: 'every_n_hours', every_n_hours: Number(f.every_n_hours) || 6,
          ...(f.win_start && f.win_end ? { start: f.win_start, end: f.win_end } : {}) }
      } else {
        schedule_config = { freq: f.freq, times: f.times.filter(Boolean) }
        if (f.freq === 'weekly') schedule_config.weekdays = f.weekdays
        if (f.freq === 'monthly') schedule_config.days = String(f.days).split(/[,\s]+/).filter(Boolean).map(Number)
      }
    }
    const w = f.watch || blankWatch
    const watch_config = f.trigger_type !== 'on_change' ? null : {
      tables: w.tables, check_every_min: Number(w.check_every_min), quiet_min: Number(w.quiet_min),
      min_gap_min: Number(w.min_gap_min), window_start: w.window_start || null, window_end: w.window_end || null,
      weekdays: w.weekdays, safety_time: w.safety_on ? (w.safety_time || null) : null,
    }
    return {
      watch_config,
      job_name: f.job_name, description: f.description, source_object: f.source_object.trim(),
      target_table: f.target_table, use_prefix: !!f.use_prefix, target_prefix: f.target_prefix || '',
      replace_existing: !!f.replace_existing, load_mode: f.load_mode, key_cols: keyList,
      watermark_col: f.load_mode === 'incremental' ? f.watermark_col : null,
      trigger_type: f.trigger_type, schedule_config,
      retry_on_fail: !!f.retry_on_fail, retry_delay_min: Number(f.retry_delay_min) || 15, enabled: !!f.enabled,
      loader: f.loader || 'bulk', allow_empty: !!f.allow_empty,
      archive_on: !!f.archive_on, archive_days: Number(f.archive_days) || 30,
      archive_date_col: f.archive_date_col || null,
      history_on: !!f.history_on && f.load_mode === 'replace', history_days: Number(f.history_days) || 365,
      history_skip: f.history_skip || [],
      category: (f.category || '').trim(),          // '' = no category (the server keeps it only when not sent)
      // Only a mapping that changes something is stored; otherwise columns keep Snowflake's names.
      column_map: (f.column_map || []).some(e => !e.load || e.name !== e.source)
        ? f.column_map.map(({ source, name, load }) => ({ source, name: (name || '').trim() || source, load: !!load }))
        : null,
    }
  }

  const issues = columnIssues(f.column_map || [], keyList, f.load_mode === 'incremental' ? f.watermark_col : '')

  const save = async () => {
    if (!f.job_name.trim()) { setErr('Give the job a name'); return }
    if (!f.source_object.trim()) { setErr('Pick a source'); return }
    if (!f.target_table.trim()) { setErr('Name the local table'); return }
    if (f.use_prefix && !String(f.target_prefix || '').trim()) { setErr('Type a prefix, or untick Add prefix'); return }
    if (tcheck && !tcheck.ok) { setErr(tcheck.message); return }
    if (tcheck?.needs_confirm && !f.replace_existing) { setErr(`Tick “Replace this existing table” to load into ${tcheck.table}, or pick another name`); return }
    if (f.load_mode === 'incremental' && (!keyList.length || !f.watermark_col)) { setErr('Incremental needs key column(s) and a watermark column'); return }
    if (f.trigger_type === 'schedule' && f.freq !== 'every_n_hours' && !f.times.filter(Boolean).length) { setErr('Add at least one run time'); return }
    if (f.trigger_type === 'on_change') {
      const w = f.watch || blankWatch
      if (!w.tables.length) { setErr('Tick at least one table to watch'); return }
      if (!!w.window_start !== !!w.window_end) { setErr('Give both window times, or clear both to allow any time'); return }
      if (!w.weekdays.length) { setErr('Pick at least one weekday'); return }
      if (w.safety_on && !w.safety_time) { setErr('Give the safety run a time, or turn it off'); return }
    }
    if (issues.any) { setErr('Fix the column names marked in red under Columns'); return }
    if (f.archive_on && !(Number(f.archive_days) >= 1 && Number(f.archive_days) <= 366)) { setErr('Keep archive: days must be between 1 and 366'); return }
    if (f.history_on && f.load_mode === 'replace') {
      if (!keyList.length) { setErr('Keep change history: pick the key column, e.g. the article or store code'); return }
      if (!(Number(f.history_days) >= 1 && Number(f.history_days) <= 3650)) { setErr('Keep change history: days must be between 1 and 3650'); return }
    }
    setSaving(true)
    try {
      if (f.job_id) await getDataAPI.updateJob(f.job_id, payload())
      else await getDataAPI.createJob(payload())
      toast.success(f.job_id ? 'Job updated' : 'Job created')
      onSaved()
    } catch (e) {
      setErr(errText(e, 'Save failed'))
    } finally { setSaving(false) }
  }

  const cols = test?.columns || []
  const moduleViews = views.filter(v => v.in_snowflake !== false).map(v => v.object)

  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-2xl w-full max-w-3xl max-h-[92vh] overflow-y-auto" onClick={e => e.stopPropagation()}>
        <div className="flex items-center justify-between px-6 py-4 border-b sticky top-0 bg-white z-10">
          <h3 className="font-semibold text-gray-900">{f.job_id ? `Edit job · ${initial.job_name}` : 'New sync job'}</h3>
          <button onClick={onClose} className="p-1 text-gray-400 hover:text-gray-700"><X size={20} /></button>
        </div>

        <div className="p-6 space-y-5">
          <div className="grid md:grid-cols-[minmax(0,1.2fr)_minmax(0,0.8fr)_minmax(0,1.4fr)] gap-4">
            <div>
              <label className="label">Job name <span className="text-red-500">*</span></label>
              <input className="input" value={f.job_name} onChange={e => set('job_name', e.target.value)} placeholder="Store stock daily" />
            </div>
            <div>
              <label className="label">Category</label>
              <input className="input" list="gd-job-categories" maxLength={CATEGORY_MAX} value={f.category || ''}
                onChange={e => set('category', e.target.value)} placeholder="e.g. Stock, Masters" />
              <datalist id="gd-job-categories">{categories.map(c => <option key={c} value={c} />)}</datalist>
            </div>
            <div>
              <label className="label">Description</label>
              <input className="input" value={f.description} onChange={e => set('description', e.target.value)} />
            </div>
          </div>

          {/* Source + target */}
          <div className="space-y-3 pt-1">
            <div className="grid md:grid-cols-[minmax(0,1fr)_auto] gap-2 items-end">
              <div>
                <label className="label">Source view or table (DATABASE.SCHEMA.NAME) <span className="text-red-500">*</span></label>
                <input className="input font-mono" list="gd-views" value={f.source_object} onChange={e => setSource(e.target.value)}
                  placeholder="V2RETAIL.ARS_GETDATA.V_GD_STORE_STOCK" />
                <datalist id="gd-views">{moduleViews.map(o => <option key={o} value={o} />)}</datalist>
              </div>
              <button onClick={runTest} disabled={testing} className="btn-secondary h-[30px]">
                {testing ? <RefreshCw size={15} className="animate-spin" /> : <FlaskConical size={15} />} Check source
              </button>
            </div>
            {test && (
              <div className={`rounded-lg border p-3 ${test.ok ? 'border-green-200 bg-green-50/40' : 'border-red-200 bg-red-50/40'}`}>
                <CheckList checks={test.checks} />
                <div className="text-[11px] text-gray-500 mt-1">Nothing is loaded by a check.</div>
              </div>
            )}
            <TargetPicker f={f} check={tcheck} setTarget={setTarget} set={set}
              onName={v => { setTargetTouched(true); setTarget('target_table', v) }} />
          </div>

          {/* Load mode */}
          <div>
            <label className="label">Load mode</label>
            <div className="grid md:grid-cols-3 gap-2">
              {[
                ['replace', 'Full replace', 'Reload everything each run. The new copy replaces the old one only after its row count matches Snowflake.'],
                ['incremental', 'Incremental', 'Only rows where the watermark column ≥ the last loaded value, merged on the key columns. The first run loads everything.'],
                ['append', 'Append', 'Adds every row from each run — a snapshot history. _GD_LOADED_AT tells the runs apart.'],
              ].map(([k, t, d]) => (
                <button key={k} type="button" onClick={() => set('load_mode', k)}
                  className={`text-left rounded-lg border p-3 ${f.load_mode === k ? 'border-primary-400 bg-primary-50/60 ring-1 ring-primary-300' : 'border-gray-200 hover:bg-gray-50'}`}>
                  <div className="text-sm font-semibold text-gray-900">{t}</div>
                  <div className="text-[11px] text-gray-500 mt-0.5 leading-snug">{d}</div>
                </button>
              ))}
            </div>
          </div>

          {f.load_mode === 'replace' && (
            <label className="flex items-start gap-2 text-sm cursor-pointer -mt-2">
              <input type="checkbox" className="w-4 h-4 mt-0.5 rounded" checked={!!f.allow_empty}
                onChange={e => set('allow_empty', e.target.checked)} />
              <span>
                Allow an empty Snowflake result to empty the local table
                <span className="block text-[11px] text-gray-400">Off: if Snowflake returns 0 rows while the local table has data, the run fails and keeps the data.</span>
              </span>
            </label>
          )}

          {/* Loader */}
          <div>
            <label className="label">Loader</label>
            <div className="grid md:grid-cols-2 gap-2">
              {[
                ['bulk', 'Bulk copy', 'Default and fastest. Loads chunk files with SQL Server bulk copy (bcp), 3 at a time. If the data can’t go through it exactly, the run uses classic insert and says why.'],
                ['classic', 'Classic insert', 'Rows inserted in batches by the app — about 5–8× slower. Choose it only if bulk copy gives you trouble on this job.'],
              ].map(([k, t, d]) => (
                <button key={k} type="button" onClick={() => set('loader', k)}
                  className={`text-left rounded-lg border p-3 ${f.loader === k ? 'border-primary-400 bg-primary-50/60 ring-1 ring-primary-300' : 'border-gray-200 hover:bg-gray-50'}`}>
                  <div className="text-sm font-semibold text-gray-900">{t}{k === 'bulk' && <span className="ml-2 text-[10px] font-medium px-1.5 py-0.5 rounded bg-green-100 text-green-700">default</span>}</div>
                  <div className="text-[11px] text-gray-500 mt-0.5 leading-snug">{d}</div>
                </button>
              ))}
            </div>
          </div>

          <div className="grid md:grid-cols-2 gap-4">
            <div>
              <label className="label">Key columns {f.load_mode === 'incremental' ? <span className="text-red-500">*</span> : '(optional — indexes the table)'}</label>
              <input className="input font-mono" value={f.key_cols} onChange={e => set('key_cols', e.target.value)} placeholder="ST_CD, ARTICLE_NUMBER" />
              {cols.length > 0 && (
                <div className="flex flex-wrap gap-1 mt-1 max-h-24 overflow-y-auto">
                  {cols.map(c => (
                    <button key={c.name} type="button" onClick={() => toggleKey(c.name)}
                      className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${keyList.includes(c.name.toUpperCase()) ? 'bg-primary-100 border-primary-300 text-primary-800' : 'bg-white border-gray-200 text-gray-600'}`}>
                      {c.name}
                    </button>
                  ))}
                </div>
              )}
            </div>
            {f.load_mode === 'incremental' && (
              <div>
                <label className="label">Watermark column <span className="text-red-500">*</span></label>
                {cols.length > 0 ? (
                  <select className="input font-mono" value={f.watermark_col} onChange={e => set('watermark_col', e.target.value)}>
                    <option value="">— pick a date, timestamp or number column —</option>
                    {cols.filter(c => ['FIXED', 'DATE', 'TIMESTAMP', 'TIMESTAMP_NTZ', 'TIMESTAMP_LTZ', 'TIMESTAMP_TZ', 'TEXT'].includes(c.sf_type))
                      .map(c => <option key={c.name} value={c.name}>{c.name} · {c.sf_type_label}</option>)}
                  </select>
                ) : (
                  <input className="input font-mono" value={f.watermark_col} onChange={e => set('watermark_col', e.target.value)} placeholder="BILL_DATE" />
                )}
                <div className="text-[11px] text-gray-400 mt-0.5">
                  {f.watermark_value ? `Last loaded value: ${f.watermark_value}. ` : ''}Use “Check source” to pick from the columns.
                </div>
              </div>
            )}
          </div>

          {/* Columns — rename / skip */}
          {(f.column_map || []).length > 0 && (
            <ColumnsEditor map={f.column_map} cols={cols} issues={issues} note={mapNote}
              onChange={m => set('column_map', m)} />
          )}

          {/* Keep archive */}
          <ArchiveEditor f={f} set={set} check={tcheck} />

          {/* Keep change history */}
          <HistoryEditor f={f} set={set} check={tcheck} keyList={keyList} toggleKey={toggleKey} />

          {/* Schedule */}
          <div className="pt-4 border-t space-y-3">
            <div className="flex flex-wrap items-center gap-4">
              <label className="label mb-0">Trigger</label>
              {[['schedule', 'On a schedule'], ['on_change', 'When the source changes'], ['manual', 'Manual only (Run now)']].map(([k, l]) => (
                <label key={k} className="flex items-center gap-1.5 text-sm cursor-pointer">
                  <input type="radio" checked={f.trigger_type === k} onChange={() => set('trigger_type', k)} /> {l}
                </label>
              ))}
            </div>
            {f.trigger_type === 'schedule' && <ScheduleEditor f={f} set={set} />}
            {f.trigger_type === 'on_change' && (
              <WatchEditor source={f.source_object} watch={f.watch || blankWatch}
                onChange={patch => set('watch', { ...(f.watch || blankWatch), ...patch })} />
            )}
          </div>

          <div className="grid md:grid-cols-2 gap-4 pt-4 border-t">
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input type="checkbox" className="w-4 h-4 rounded" checked={!!f.retry_on_fail} onChange={e => set('retry_on_fail', e.target.checked)} />
              If a scheduled run fails, retry once after
              <select className="input w-20 py-0.5" value={f.retry_delay_min} disabled={!f.retry_on_fail}
                onChange={e => set('retry_delay_min', Number(e.target.value))}>
                {[5, 10, 15, 30, 60].map(m => <option key={m} value={m}>{m} min</option>)}
              </select>
            </label>
            <label className="flex items-center gap-2 text-sm cursor-pointer">
              <input type="checkbox" className="w-4 h-4 rounded" checked={!!f.enabled} onChange={e => set('enabled', e.target.checked)}
                disabled={!!f.job_id && !canToggleJob} title={f.job_id && !canToggleJob ? 'Needs Active / Inactive on Sync Jobs (Settings → Roles)' : undefined} />
              Enabled
            </label>
          </div>

          {err && <div className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{err}</div>}
        </div>

        <div className="flex justify-end items-center gap-3 px-6 py-4 border-t sticky bottom-0 bg-white">
          {back && <BackLink back={back} className="mr-auto" />}
          <button onClick={onClose} className="btn-secondary">Cancel</button>
          <button onClick={save} disabled={saving} className="btn-primary">{saving ? 'Saving…' : 'Save job'}</button>
        </div>
      </div>
    </div>
  )
}

// Local table: Add prefix (on/off) + prefix + name, and what is there now.
function TargetPicker({ f, check, set, setTarget, onName }) {
  const preview = check?.table || composeTarget(f.target_table, f.use_prefix, f.target_prefix)
  const tone = !check ? 'text-gray-500' : !check.ok ? 'text-red-600' : check.needs_confirm ? 'text-amber-700' : 'text-green-700'
  const moved = f.saved_target && preview && preview !== String(f.saved_target).toUpperCase()
  return (
    <div>
      <label className="label">Local table in Rep_data <span className="text-red-500">*</span></label>
      <div className="grid grid-cols-[auto_minmax(0,9rem)_minmax(0,1fr)] gap-2 items-center">
        <label className="flex items-center gap-1.5 text-sm text-gray-700 whitespace-nowrap cursor-pointer" title="Put the prefix in front of the table name">
          <input type="checkbox" className="w-4 h-4 rounded" checked={!!f.use_prefix}
            onChange={e => setTarget('use_prefix', e.target.checked)} /> Add prefix
        </label>
        <input className="input font-mono disabled:bg-gray-50 disabled:text-gray-400" value={f.target_prefix || ''} maxLength={30}
          disabled={!f.use_prefix} onChange={e => setTarget('target_prefix', e.target.value.toUpperCase())}
          placeholder="GD_SF_" aria-label="Prefix" />
        <input className="input font-mono" value={f.target_table} onChange={e => onName(e.target.value)}
          placeholder={f.use_prefix ? 'STORE_STOCK' : 'MASTER_PRODUCT'} aria-label="Table name" />
      </div>
      <div className="mt-1.5 text-xs flex flex-wrap items-baseline gap-x-1.5">
        <span className="text-gray-500">Loads into</span>
        <span className="font-mono font-medium text-gray-900">{preview || '—'}</span>
        {check && <span className={tone}>· {check.needs_confirm ? 'already exists and was not made by Get Data — read below' : check.message}</span>}
      </div>
      {check?.needs_confirm && (
        <label className="mt-2 flex items-start gap-2 rounded-lg border border-amber-200 bg-amber-50/60 p-2.5 text-xs text-amber-900 cursor-pointer">
          <input type="checkbox" className="w-4 h-4 mt-0.5 rounded shrink-0" checked={!!f.replace_existing}
            onChange={e => set('replace_existing', e.target.checked)} />
          <span>
            <span className="font-semibold">Replace this existing table</span> — {check.message}{' '}
            Make sure nothing else still fills it (another server&apos;s load, a SQL Agent job, an upload), or the two loads will overwrite each other.
          </span>
        </label>
      )}
      {moved && <div className="text-[11px] text-amber-700 mt-1">The table changes: the next run loads {preview}; {f.saved_target} is left as it is.</div>}
      <div className="text-[11px] text-gray-400 mt-1">
        With Add prefix the prefix is put in front once (a name that already starts with it is kept). Untick it to load into exactly the name you type.
        Two columns are added to every load: _GD_RUN_ID and _GD_LOADED_AT (the load time, IST).
      </div>
    </div>
  )
}

// The prefix new jobs start with — kept in the DB (GD_SETTING), shared by every server.
function DefaultPrefix({ settings, canEdit, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState('')
  const [busy, setBusy] = useState(false)
  const cur = settings?.default_prefix || 'GD_SF_'
  const save = async () => {
    setBusy(true)
    try {
      const { data } = await getDataAPI.saveSettings({ default_prefix: val })
      onSaved(data.data); toast.success(data.message || 'Saved'); setEditing(false)
    } catch (e) {
      toast.error(errText(e, 'Could not save the prefix'))
    } finally { setBusy(false) }
  }
  return (
    <div className="mt-1 text-xs text-gray-500 flex items-center gap-2 flex-wrap">
      <span>New jobs start with the prefix</span>
      {editing ? (
        <>
          <input className="input font-mono !h-7 !py-0 w-36 text-xs" value={val} maxLength={30} autoFocus
            onChange={e => setVal(e.target.value.toUpperCase())}
            onKeyDown={e => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false) }} />
          <button className="btn-primary !h-7 !px-2.5 text-xs" disabled={busy || !val.trim()} onClick={save}>{busy ? 'Saving…' : 'Save'}</button>
          <button className="btn-secondary !h-7 !px-2.5 text-xs" onClick={() => setEditing(false)}>Cancel</button>
        </>
      ) : (
        <>
          <span className="font-mono px-1.5 py-0.5 rounded bg-gray-100 text-gray-800">{cur}</span>
          {canEdit && <button className="text-primary-600 hover:underline" onClick={() => { setVal(cur); setEditing(true) }}>Change</button>}
          {settings?.updated_by && <span className="text-gray-400">· set by {settings.updated_by}, {fmtIST(settings.updated_at)}</span>}
        </>
      )}
      <span className="text-gray-400">· each job can change it or switch it off; existing jobs keep theirs</span>
    </div>
  )
}

// Who gets a mail when any run fails (GD_SETTING FAIL_MAIL_TO), sent through Settings › Email.
function FailMail({ settings, canEdit, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState('')
  const [busy, setBusy] = useState('')
  const list = settings?.fail_mail_to || []
  const mail = settings?.mail || {}
  const link = settings?.mail_link || ''
  const linkFrom = settings?.mail_link_from      // 'email' (Settings › Email app_url) | 'get_data' | null
  const here = window.location.origin
  const save = async () => {
    setBusy('save')
    try {
      // the first save also sets where the mail links open: the address ARS is open on now
      const body = { fail_mail_to: val, ...(linkFrom ? {} : { mail_link: here }) }
      const { data } = await getDataAPI.saveSettings(body)
      onSaved(data.data); toast.success(data.message || 'Saved'); setEditing(false)
    } catch (e) {
      toast.error(errText(e, 'Could not save the addresses'))
    } finally { setBusy('') }
  }
  const test = async () => {
    setBusy('test')
    try {
      const { data } = await getDataAPI.testFailMail(editing ? val : null)
      toast.success(data.message || 'Test mail sent')
    } catch (e) {
      toast.error(errText(e, 'Test mail not sent'))
    } finally { setBusy('') }
  }
  const warn = settings && list.length > 0 && (!mail.smtp ? 'mail server not set up — Settings › Email'
    : !mail.enabled ? 'notifications are off — Settings › Email › Enable Notifications' : '')
  return (
    <div className="mt-1 text-xs text-gray-500 flex items-center gap-2 flex-wrap">
      <Mail size={13} className="text-gray-400" />
      <span>Mail when a run fails to</span>
      {editing ? (
        <>
          <input className="input !h-7 !py-0 w-80 text-xs" value={val} autoFocus placeholder="name@company.com, other@company.com"
            onChange={e => setVal(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false) }} />
          <button className="btn-primary !h-7 !px-2.5 text-xs" disabled={!!busy} onClick={save}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
          <button className="btn-secondary !h-7 !px-2.5 text-xs" disabled={!!busy || !val.trim()} onClick={test}
            title="Send a sample failure mail to these addresses now"><Send size={12} /> {busy === 'test' ? 'Sending…' : 'Send test'}</button>
          <button className="btn-secondary !h-7 !px-2.5 text-xs" onClick={() => setEditing(false)}>Cancel</button>
          <span className="text-gray-400">· commas between addresses; leave empty for no mail</span>
        </>
      ) : (
        <>
          {list.length
            ? <span className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-800" title={list.join(', ')}>
                {list.length <= 2 ? list.join(', ') : `${list.slice(0, 2).join(', ')} +${list.length - 2} more`}
              </span>
            : <span className="text-gray-400 italic">nobody</span>}
          {canEdit && <button className="text-primary-600 hover:underline" onClick={() => { setVal(list.join(', ')); setEditing(true) }}>{list.length ? 'Change' : 'Add addresses'}</button>}
          {canEdit && list.length > 0 && <button className="text-primary-600 hover:underline disabled:text-gray-400" disabled={!!busy} onClick={test}>{busy === 'test' ? 'Sending…' : 'Send test'}</button>}
          {settings?.fail_mail_by && <span className="text-gray-400">· set by {settings.fail_mail_by}, {fmtIST(settings.fail_mail_at)}</span>}
          {warn && <span className="inline-flex items-center gap-1 text-amber-700"><AlertTriangle size={12} /> {warn}</span>}
          {settings && list.length > 0 && <MailLink link={link} from={linkFrom} here={here} canEdit={canEdit} onSaved={onSaved} />}
        </>
      )}
    </div>
  )
}

// Where the links in the mails open (Settings › Email app_url wins; else GD_SETTING FAIL_MAIL_LINK).
function MailLink({ link, from, here, canEdit, onSaved }) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState('')
  const save = async (v) => {
    try {
      const { data } = await getDataAPI.saveSettings({ mail_link: v })
      onSaved(data.data); toast.success(data.message || 'Saved'); setEditing(false)
    } catch (e) { toast.error(errText(e, 'Could not save the link address')) }
  }
  const local = /\/\/(localhost|127\.0\.0\.1|\[::1\])(:|$)/i.test(link)
  if (editing) {
    return (
      <span className="inline-flex items-center gap-1.5">
        <span>· links open</span>
        <input className="input !h-7 !py-0 w-64 text-xs font-mono" value={val} autoFocus placeholder="http://server:3001"
          onChange={e => setVal(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') save(val); if (e.key === 'Escape') setEditing(false) }} />
        <button className="btn-primary !h-7 !px-2.5 text-xs" onClick={() => save(val)}>Save</button>
        <button className="btn-secondary !h-7 !px-2.5 text-xs" onClick={() => setEditing(false)}>Cancel</button>
      </span>
    )
  }
  return (
    <span className="inline-flex items-center gap-1.5 flex-wrap">
      <span>· links open</span>
      {link ? <span className="font-mono px-1.5 py-0.5 rounded bg-gray-100 text-gray-800">{link}</span> : <span className="italic text-gray-400">nowhere (no links in the mail)</span>}
      {from === 'email' && <span className="text-gray-400">(Settings › Email › app URL)</span>}
      {canEdit && from !== 'email' && <button className="text-primary-600 hover:underline" onClick={() => { setVal(link || here); setEditing(true) }}>{link ? 'Change' : 'Set'}</button>}
      {canEdit && from !== 'email' && link !== here && <button className="text-primary-600 hover:underline" onClick={() => save(here)} title={`Use ${here}`}>Use this address</button>}
      {local && <span className="inline-flex items-center gap-1 text-amber-700"><AlertTriangle size={12} /> localhost only works on that PC</span>}
    </span>
  )
}

function ColumnsEditor({ map, cols, issues, note, onChange }) {
  const typeOf = Object.fromEntries((cols || []).map(c => [c.name.toUpperCase(), c]))
  const s = mapSummary(map)
  const update = (i, patch) => onChange(map.map((e, j) => (j === i ? { ...e, ...patch } : e)))
  return (
    <div className="pt-4 border-t space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <label className="label mb-0">Columns</label>
        {s.renamed > 0 && <span className="text-[11px] px-2 py-0.5 rounded-full bg-primary-50 text-primary-700">{s.renamed} renamed</span>}
        {s.skipped > 0 && <span className="text-[11px] px-2 py-0.5 rounded-full bg-gray-100 text-gray-600">{s.skipped} skipped</span>}
        <span className="flex-1" />
        <button type="button" onClick={() => onChange(map.map(e => ({ ...e, name: e.source })))} className="btn-ghost text-xs">Reset names</button>
        <button type="button" onClick={() => onChange(map.map(e => ({ ...e, load: true })))} className="btn-ghost text-xs">Load all</button>
      </div>
      <div className="text-[11px] text-gray-500">
        Type a new name to rename a column in the local table, or untick Load to leave it out. Keys and the watermark are still picked by their Snowflake name.
        {!cols?.length && ' Click “Check source” to refresh types and see any new Snowflake columns.'}
      </div>
      {note && <div className="text-[11px] text-amber-700">{note}</div>}
      <div className="border border-gray-200 rounded-lg overflow-auto max-h-80">
        <table className="w-full text-xs">
          <thead className="bg-gray-50 sticky top-0 z-10">
            <tr>
              <th className="px-2 py-1.5 text-left">Snowflake column</th>
              <th className="px-2 py-1.5 text-left">Snowflake type</th>
              <th className="px-2 py-1.5 text-center">Load</th>
              <th className="px-2 py-1.5 text-left">Name in local table</th>
              <th className="px-2 py-1.5 text-left">Local type</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {map.map((e, i) => {
              const t = typeOf[e.source.toUpperCase()]
              const bad = issues.row[e.source.toUpperCase()]
              const renamed = e.load && e.name !== e.source
              return (
                <tr key={e.source} className={e.load ? '' : 'opacity-50'}>
                  <td className="px-2 py-1 font-mono">{e.source}</td>
                  <td className="px-2 py-1 font-mono text-gray-500">{t?.sf_type_label || '—'}</td>
                  <td className="px-2 py-1 text-center">
                    <input type="checkbox" className="w-4 h-4 rounded" checked={!!e.load} onChange={ev => update(i, { load: ev.target.checked })} />
                  </td>
                  <td className="px-2 py-1">
                    {e.load ? (
                      <input className={`input font-mono py-0.5 ${bad ? 'border-red-400' : renamed ? 'border-primary-400' : ''}`}
                        value={e.name} onChange={ev => update(i, { name: ev.target.value })} />
                    ) : <span className="text-gray-400">not loaded</span>}
                    {bad && <div className="text-[11px] text-red-600 mt-0.5">{bad}</div>}
                  </td>
                  <td className="px-2 py-1 font-mono text-gray-500">{e.load ? (t?.sql_type || '—') : '—'}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {issues.general.map(g => <div key={g} className="text-[11px] text-red-600">{g}</div>)}
    </div>
  )
}

function ScheduleEditor({ f, set }) {
  const setTime = (i, v) => set('times', f.times.map((t, j) => (j === i ? v : t)))
  return (
    <div className="space-y-3">
      <div className="grid md:grid-cols-3 gap-3">
        <div>
          <label className="label">Frequency</label>
          <select className="input" value={f.freq} onChange={e => set('freq', e.target.value)}>
            <option value="daily">Daily</option>
            <option value="weekly">Weekly</option>
            <option value="monthly">Monthly</option>
            <option value="every_n_hours">Every N hours</option>
          </select>
        </div>
        {f.freq === 'every_n_hours' ? (
          <>
            <div>
              <label className="label">Every (hours)</label>
              <input type="number" min={1} max={24} className="input" value={f.every_n_hours} onChange={e => set('every_n_hours', e.target.value)} />
            </div>
            <div>
              <label className="label">Only between (IST, optional)</label>
              <div className="flex items-center gap-1">
                <input type="time" className="input" value={f.win_start} onChange={e => set('win_start', e.target.value)} />
                <span className="text-gray-400">–</span>
                <input type="time" className="input" value={f.win_end} onChange={e => set('win_end', e.target.value)} />
              </div>
            </div>
          </>
        ) : (
          <div className="md:col-span-2">
            <label className="label">Run at (IST)</label>
            <div className="flex flex-wrap items-center gap-2">
              {f.times.map((t, i) => (
                <span key={i} className="inline-flex items-center gap-1">
                  <input type="time" className="input w-28" value={t} onChange={e => setTime(i, e.target.value)} />
                  {f.times.length > 1 && (
                    <button type="button" onClick={() => set('times', f.times.filter((_, j) => j !== i))} className="text-gray-400 hover:text-red-500"><X size={14} /></button>
                  )}
                </span>
              ))}
              <button type="button" onClick={() => set('times', [...f.times, '13:00'])} className="text-xs text-primary-600 inline-flex items-center gap-1"><Plus size={13} /> Add time</button>
            </div>
          </div>
        )}
      </div>
      {f.freq === 'weekly' && (
        <div>
          <label className="label">On</label>
          <div className="flex flex-wrap gap-1">
            {WD.map((d, i) => {
              const on = f.weekdays.includes(i)
              return (
                <button key={d} type="button"
                  onClick={() => set('weekdays', on ? f.weekdays.filter(w => w !== i) : [...f.weekdays, i].sort())}
                  className={`px-2.5 py-1 text-xs rounded border ${on ? 'bg-primary-50 border-primary-400 text-primary-700' : 'bg-white border-gray-300 text-gray-600'}`}>{d}</button>
              )
            })}
          </div>
        </div>
      )}
      {f.freq === 'monthly' && (
        <div className="w-64">
          <label className="label">Days of the month</label>
          <input className="input" value={f.days} onChange={e => set('days', e.target.value)} placeholder="1, 15" />
          <div className="text-[11px] text-gray-400 mt-0.5">31 runs on the last day in shorter months.</div>
        </div>
      )}
      <div className="text-[11px] text-gray-500 flex items-center gap-1"><Clock size={12} /> A run missed while the server was down starts once when it's back.</div>
    </div>
  )
}

// Minutes pickers: the usual values plus whatever the job already has.
const minuteOptions = (base, cur) => [...new Set([...base, Number(cur)])].filter(n => !isNaN(n)).sort((a, b) => a - b)
const minLabel = (n, zero) => (n === 0 ? zero : n % 60 === 0 && n >= 60 ? `${n / 60} h` : `${n} min`)

function WatchEditor({ source, watch: w, onChange }) {
  const [found, setFound] = useState(null)          // { kind, tables: [{table, via, last_change, error}], notes }
  const [finding, setFinding] = useState(false)
  const [findErr, setFindErr] = useState(null)
  const [extra, setExtra] = useState('')
  const [extraErr, setExtraErr] = useState(null)

  const find = async () => {
    if (!source.trim()) { setFindErr('Pick the source first'); return }
    setFinding(true); setFindErr(null)
    try {
      const { data } = await getDataAPI.watchCandidates(source.trim())
      setFound(data.data)
      // A table, or a view over a single table: nothing to choose, so tick it.
      if (!w.tables.length && data.data.tables.length === 1) onChange({ tables: [data.data.tables[0].table] })
    } catch (e) {
      setFindErr(errText(e, 'Could not read the tables behind this source'))
    } finally { setFinding(false) }
  }

  // Switching an existing job to this trigger: look the tables up straight away.
  useEffect(() => { if (source.trim() && !w.tables.length) find() }, [])

  const toggle = (t, on) => onChange({ tables: on ? [...w.tables, t] : w.tables.filter(x => x !== t) })
  const addExtra = () => {
    const t = extra.trim().toUpperCase()
    if (!FQ_NAME.test(t)) { setExtraErr('Use DATABASE.SCHEMA.TABLE'); return }
    if (!w.tables.includes(t)) onChange({ tables: [...w.tables, t] })
    setExtra(''); setExtraErr(null)
  }

  const rows = [...(found?.tables || [])]
  w.tables.filter(t => !rows.some(r => r.table === t)).forEach(t => rows.push({ table: t, manual: true }))
  const many = (found?.tables?.length || 0) > 1

  return (
    <div className="rounded-lg border border-primary-200 bg-primary-50/30 p-3 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <label className="label mb-0">Watch these tables</label>
        {found && <span className="text-[11px] text-gray-500">{found.kind === 'TABLE' ? 'The source is a table' : `Found behind the view · ${found.tables.length} table${found.tables.length === 1 ? '' : 's'}`}</span>}
        <span className="flex-1" />
        <button type="button" onClick={find} disabled={finding} className="btn-ghost text-xs">
          {finding ? <RefreshCw size={13} className="animate-spin" /> : <Search size={13} />} {found ? 'Refresh' : 'Find tables'}
        </button>
      </div>
      {many && (
        <div className="text-[11px] text-gray-600">
          Tick only the table(s) whose change should reload this job. A table that changes all day would reload it every time.
        </div>
      )}
      {findErr && <div className="text-xs text-red-600">{findErr}</div>}
      {(found?.notes || []).map(n => <div key={n} className="text-[11px] text-amber-700">{n}</div>)}
      {rows.length > 0 && (
        <div className="border border-gray-200 rounded-lg overflow-auto max-h-60 bg-white">
          <table className="w-full text-xs">
            <thead className="bg-gray-50 sticky top-0">
              <tr>
                <th className="px-2 py-1.5 w-8" />
                <th className="px-2 py-1.5 text-left">Table</th>
                <th className="px-2 py-1.5 text-left">Last change (IST)</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {rows.map(r => (
                <tr key={r.table} className={w.tables.includes(r.table) ? 'bg-primary-50/50' : ''}>
                  <td className="px-2 py-1 text-center">
                    <input type="checkbox" className="w-4 h-4 rounded" checked={w.tables.includes(r.table)}
                      onChange={e => toggle(r.table, e.target.checked)} />
                  </td>
                  <td className="px-2 py-1 font-mono break-all">{r.table}</td>
                  <td className="px-2 py-1 whitespace-nowrap">
                    {r.error ? <span className="text-red-600" title={r.error}>can't read</span>
                      : r.manual ? <span className="text-gray-400">{found ? 'added by hand' : '—'}</span>
                      : fmtIST(r.last_change)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="flex items-start gap-2">
        <div className="flex-1">
          <input className="input font-mono py-1 text-xs" value={extra} placeholder="Add a table by name: V2RETAIL.BRONZE.ET_STOCK_DATA"
            onChange={e => { setExtra(e.target.value); setExtraErr(null) }}
            onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addExtra() } }} />
          {extraErr && <div className="text-[11px] text-red-600 mt-0.5">{extraErr}</div>}
        </div>
        <button type="button" onClick={addExtra} className="btn-secondary text-xs h-[30px]"><Plus size={13} /> Add</button>
      </div>

      <div className="grid md:grid-cols-2 gap-3 pt-2 border-t border-primary-100">
        <div>
          <label className="label">Check every</label>
          <select className="input" value={w.check_every_min} onChange={e => onChange({ check_every_min: Number(e.target.value) })}>
            {minuteOptions([2, 5, 10, 15, 30, 60], w.check_every_min).map(n => <option key={n} value={n}>{minLabel(n)}</option>)}
          </select>
        </div>
        <div>
          <label className="label">Wait until quiet for</label>
          <select className="input" value={w.quiet_min} onChange={e => onChange({ quiet_min: Number(e.target.value) })}>
            {minuteOptions([0, 5, 10, 15, 30, 60], w.quiet_min).map(n => <option key={n} value={n}>{minLabel(n, "don't wait")}</option>)}
          </select>
          <div className="text-[11px] text-gray-400 mt-0.5">Runs only after the watched tables stop changing for this long, so a half-done upstream reload isn't copied.</div>
        </div>
        <div>
          <label className="label">Only between (IST)</label>
          <div className="flex items-center gap-1">
            <input type="time" className="input" value={w.window_start} onChange={e => onChange({ window_start: e.target.value })} />
            <span className="text-gray-400">–</span>
            <input type="time" className="input" value={w.window_end} onChange={e => onChange({ window_end: e.target.value })} />
            <button type="button" onClick={() => onChange({ window_start: '', window_end: '' })} className="btn-ghost text-xs whitespace-nowrap">Any time</button>
          </div>
          <div className="text-[11px] text-gray-400 mt-0.5">{w.window_start && w.window_end ? 'A change outside these hours waits for the window to open.' : 'No window: a change can run at any hour.'}</div>
        </div>
        <div>
          <label className="label">At most once every</label>
          <select className="input" value={w.min_gap_min} onChange={e => onChange({ min_gap_min: Number(e.target.value) })}>
            {minuteOptions([0, 15, 30, 60, 120, 180, 360, 720, 1440], w.min_gap_min).map(n => <option key={n} value={n}>{minLabel(n, 'no limit')}</option>)}
          </select>
        </div>
      </div>
      <div>
        <label className="label">On</label>
        <div className="flex flex-wrap gap-1">
          {WD.map((d, i) => {
            const on = w.weekdays.includes(i)
            return (
              <button key={d} type="button"
                onClick={() => onChange({ weekdays: on ? w.weekdays.filter(x => x !== i) : [...w.weekdays, i].sort() })}
                className={`px-2.5 py-1 text-xs rounded border ${on ? 'bg-primary-50 border-primary-400 text-primary-700' : 'bg-white border-gray-300 text-gray-600'}`}>{d}</button>
            )
          })}
        </div>
      </div>
      <label className="flex items-start gap-2 text-sm cursor-pointer">
        <input type="checkbox" className="w-4 h-4 mt-0.5 rounded" checked={!!w.safety_on} onChange={e => onChange({ safety_on: e.target.checked })} />
        <span>
          Safety run daily at{' '}
          <input type="time" className="input inline-block w-28 py-0.5" value={w.safety_time} disabled={!w.safety_on}
            onChange={e => onChange({ safety_time: e.target.value })} />
          <span className="block text-[11px] text-gray-400">Loads anyway unless the job already loaded in the last 23 hours — in case a change is missed. Runs on the days ticked above.</span>
        </span>
      </label>
    </div>
  )
}

function DeleteDialog({ job, onClose, onDone }) {
  const [dropTable, setDropTable] = useState(false)
  const [typed, setTyped] = useState('')
  const [busy, setBusy] = useState(false)
  const adopted = !!job.TARGET_ADOPTED
  const nameOk = !adopted || !dropTable || typed.trim().toUpperCase() === String(job.TARGET_TABLE).toUpperCase()
  const go = async () => {
    setBusy(true)
    try {
      const { data } = await getDataAPI.deleteJob(job.JOB_ID, dropTable, adopted && dropTable ? typed.trim() : undefined)
      toast.success(data.message || 'Deleted')
      onDone()
    } catch (e) {
      toast.error(errText(e, 'Delete failed'))
    } finally { setBusy(false) }
  }
  return (
    <div className="fixed inset-0 bg-black/40 flex items-center justify-center z-50 p-4" onClick={onClose}>
      <div className="bg-white rounded-xl shadow-2xl w-full max-w-md p-6 space-y-4" onClick={e => e.stopPropagation()}>
        <h3 className="font-semibold text-gray-900">Delete “{job.JOB_NAME}”?</h3>
        <p className="text-sm text-gray-600">The job and its schedule are removed. Its run history stays.</p>
        <label className="flex items-start gap-2 text-sm cursor-pointer">
          <input type="checkbox" className="w-4 h-4 mt-0.5 rounded" checked={dropTable} onChange={e => setDropTable(e.target.checked)} />
          <span>Also drop the local table <span className="font-mono">{job.TARGET_TABLE}</span>{job.ARCHIVE_ON ? <> and its archive <span className="font-mono">{job.TARGET_TABLE}__ARCH</span></> : ' (and its archive, if it has one)'}{job.HISTORY_ON ? ' and its change history' : ''}. This can't be undone.</span>
        </label>
        {adopted && dropTable && (
          <div className="rounded-lg border border-red-200 bg-red-50/60 p-2.5 text-xs text-red-800 space-y-1.5">
            <div>{job.TARGET_TABLE} existed before this job took it over — other parts of ARS may read it. Type its name to drop it.</div>
            <input className="input font-mono" value={typed} onChange={e => setTyped(e.target.value)} placeholder={job.TARGET_TABLE} />
          </div>
        )}
        <div className="flex justify-end gap-3">
          <button onClick={onClose} className="btn-secondary">Cancel</button>
          <button onClick={go} disabled={busy || !nameOk} className="btn-danger">{busy ? 'Deleting…' : 'Delete job'}</button>
        </div>
      </div>
    </div>
  )
}

// Keep archive: a dated copy of the local table in <TABLE>__ARCH after every
// successful run, for N days (server: get_data_archive).
function ArchiveEditor({ f, set, check }) {
  const days = Number(f.archive_days) || 30
  const arch = check?.archive_table || `${composeTarget(f.target_table, f.use_prefix, f.target_prefix) || '<TABLE>'}__ARCH`
  const dateCols = [...new Set([...(check?.date_columns || []), ...(f.archive_date_col ? [f.archive_date_col] : [])])]
  const rows = check?.rows
  return (
    <div className="pt-4 border-t space-y-2">
      <label className="flex items-start gap-2 text-sm cursor-pointer">
        <input type="checkbox" className="w-4 h-4 mt-0.5 rounded" checked={!!f.archive_on} onChange={e => set('archive_on', e.target.checked)} />
        <span>
          <span className="font-medium text-gray-900">Keep archive</span> — a dated copy of the local table after every successful run
          <span className="block text-[11px] text-gray-400">To look back at and validate back-dated data on Get Data › Archive. A failed run copies nothing.</span>
        </span>
      </label>
      {f.archive_on && (
        <div className="ml-6 rounded-lg border border-gray-200 bg-gray-50/60 p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
            <label className="flex items-center gap-2">
              Keep
              <input type="number" min={1} max={366} className="input w-20 py-0.5" value={f.archive_days}
                onChange={e => set('archive_days', e.target.value)} />
              days
            </label>
            <label className="flex items-center gap-2">
              Date each copy by
              <select className="input py-0.5 font-mono w-auto" value={f.archive_date_col || ''} onChange={e => set('archive_date_col', e.target.value)}>
                <option value="">the run day (IST)</option>
                {dateCols.map(c => <option key={c} value={c}>{c} (newest value)</option>)}
              </select>
            </label>
          </div>
          <ul className="text-[11px] text-gray-500 space-y-0.5 list-disc ml-4">
            <li>Copies go to <span className="font-mono">{arch}</span> (compressed), one per date — a re-run with the same date replaces that date’s copy.</li>
            <li>After each copy, dates older than {days} day{days === 1 ? '' : 's'} before the newest copy are deleted. A job that stops running keeps its last copies.</li>
            <li>{f.archive_date_col
              ? <>Each copy is filed under the newest <span className="font-mono">{f.archive_date_col}</span> in the table (e.g. the stock date), else the run day.</>
              : <>Pick the data’s own date column when it has one (MSA stock: DATE = the day before the run){dateCols.length ? '' : ' — columns show once the table has been loaded'}.</>}</li>
            {rows != null && rows > 0 && (
              <li>About {fmtNum(rows)} rows per copy → {fmtNum(rows * days)} rows for {days} days.</li>
            )}
            {f.load_mode !== 'replace' && (
              <li className="text-amber-700">Each copy is the whole local table — with {f.load_mode} loads it grows as the table grows.</li>
            )}
          </ul>
        </div>
      )}
    </div>
  )
}

// Keep change history: what each load changed — key, column, old value, new value — for N days (server:
// get_data_history). Full replace only; every column is watched, new ones too, except the ones left out here.
const NOT_WATCHED = /^(SN|S_?NO|SR_?NO|(UPDATED|CREATED|MODIFIED|LOADED|INSERTED|REFRESHED)_(AT|ON|DATE|TIME)|LAST_UPDATED?(_[A-Z]+)?|[FL]_GRC_DATE)$/i
function HistoryEditor({ f, set, check, keyList, toggleKey }) {
  const replace = f.load_mode === 'replace'
  const on = !!f.history_on && replace
  const map = f.column_map || []
  const localOf = (k) => map.find(e => e.source.toUpperCase() === k)?.name || k
  const cols = check?.columns?.length ? check.columns : map.filter(e => e.load).map(e => e.name)
  const keys = keyList.map(k => localOf(k).toUpperCase())
  const rest = cols.filter(c => !keys.includes(c.toUpperCase()))
  const skip = f.history_skip || []
  const skipped = (c) => skip.some(s => s.toUpperCase() === c.toUpperCase())
  // first time on: suggest leaving out row numbers and load / receipt dates, as soon as the columns are known
  const suggest = on && f.history_skip == null && cols.length > 0
  useEffect(() => {
    if (suggest) set('history_skip', cols.filter(c => NOT_WATCHED.test(c)))
  }, [suggest])   // eslint-disable-line react-hooks/exhaustive-deps
  const addKey = (c) => toggleKey(map.find(e => e.name === c)?.source || c)
  return (
    <div className="pt-4 border-t space-y-2">
      <label className={`flex items-start gap-2 text-sm ${replace ? 'cursor-pointer' : 'opacity-60'}`}>
        <input type="checkbox" className="w-4 h-4 mt-0.5 rounded" checked={on} disabled={!replace} onChange={e => set('history_on', e.target.checked)} />
        <span>
          <span className="font-medium text-gray-900">Keep change history</span> — what each load changed: the old value and the new value
          <span className="block text-[11px] text-gray-400">
            {replace ? 'See it on Get Data › Archive › Changes. It does not need Keep archive.' : 'Works with Full replace only.'}
          </span>
        </span>
      </label>
      {on && (
        <div className="ml-6 rounded-lg border border-gray-200 bg-gray-50/60 p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm">
            <label className="flex items-center gap-2">
              Keep
              <input type="number" min={1} max={3650} className="input w-20 py-0.5" value={f.history_days}
                onChange={e => set('history_days', e.target.value)} />
              days
            </label>
            <span className="flex items-center gap-2">
              Key
              {keys.length ? <span className="font-mono text-xs bg-primary-100 border border-primary-300 text-primary-800 rounded px-1.5 py-0.5">{keys.join(' + ')}</span>
                : cols.length ? (
                  <select className="input py-0.5 font-mono w-auto border-amber-400" value="" onChange={e => e.target.value && addKey(e.target.value)}>
                    <option value="">— pick the key column —</option>
                    {cols.map(c => <option key={c} value={c}>{c}</option>)}
                  </select>
                ) : <span className="text-amber-700 text-xs">type it in Key columns above</span>}
            </span>
          </div>
          {rest.length > 0 && (
            <div className="space-y-1">
              <div className="text-[11px] text-gray-500">
                Columns watched: <b>{rest.filter(c => !skipped(c)).length}</b> of {rest.length}. Click one to leave it out or take it back.
              </div>
              <div className="flex flex-wrap gap-1 max-h-32 overflow-y-auto">
                {rest.map(c => (
                  <button key={c} type="button" aria-pressed={!skipped(c)} title={skipped(c) ? 'Left out — click to watch it' : 'Watched — click to leave it out'}
                    onClick={() => set('history_skip', skipped(c) ? skip.filter(s => s.toUpperCase() !== c.toUpperCase()) : [...skip, c])}
                    className={`text-[10px] font-mono px-1.5 py-0.5 rounded border ${skipped(c) ? 'bg-white border-gray-200 text-gray-400 line-through' : 'bg-primary-100 border-primary-300 text-primary-800'}`}>
                    {c}
                  </button>
                ))}
              </div>
            </div>
          )}
          <ul className="text-[11px] text-gray-500 space-y-0.5 list-disc ml-4">
            <li>The key tells which row is the same row in two loads. Each key must be there only once.</li>
            <li>A column that is added later is watched by itself, from its second load.</li>
            <li>The first comparison is made on the next load. Rows that came or went are kept as New and Gone.</li>
          </ul>
        </div>
      )}
    </div>
  )
}
