/**
 * Reports › CONT% Plan › Monthly plans — the monthly CONT% plans the planners keep in Snowflake (backend
 * services/cont_plan_sf.py). Made simple on 2026-12-08 — user: "still totally confused. to much clutered … in
 * simple way i want to get data from sf and compare with local master cont table and update only. can run based on
 * schedule. when execute job than perform. already implemented schedule in get job than why useing hear. i want
 * simple configurable".
 *
 *   Flow      Snowflake (VW_MTF_CONT_<X>: this month's rows as they are) → the grid's Get Data job (its schedule is
 *             set in Get Data › Sync Jobs, nowhere else) → converted here (× 100, one plan per store × MAJ_CAT) and
 *             compared with Master_CONT_<grid> → only the plans that changed are updated — when the load ends (user,
 *             2026-12-08: "in job get data complete relevant columns only without change format. only cap plan_month.
 *             conversion of data after get data based on requirement wide/long. … run automate after complete job").
 *   Table     one row per grid: its Get Data job and schedule (opens the job in Get Data), last load, After each
 *             load (on by default: for approval / directly; off = by hand), last update. Compare (everyone — stacked
 *             windows, nothing written; Download Wide or Long inside), Update now + Settings (admins).
 *   Settings  after each load on / off, where the changed plans go (approval / straight), the upload checks;
 *             More: the job. Remove (admins): the grid off the list, its Get Data job switched off (kept).
 *   Add grid  (admins, 2026-12-10) a CONT% grid + the planners' VW_MTF_CONT_<X> → checked, its Get Data view + job
 *             made and loaded once — which grids are on the list is the link table's, not the code's.
 *   History   every update (after a load or Update now); a count of plans left out opens them (Table Standard 7.7).
 * A user checks a month by hand in Upload plans › Monthly plan (Get Data) (their own draft).
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Snowflake, Play, Loader2, RefreshCw, X, Save, Database, Wrench, ArrowLeft, ArrowRight, Download, GitCompare, Settings, ChevronDown, ChevronRight, CalendarClock, ExternalLink, Shuffle, Plus, Trash2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { contPlanAPI, saveBlob } from '../services/api'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import { GhTable, fmt, Fig } from '@/components/reports/GhTable'
import { fmtDateTime, fmtAgo } from '../utils/istTime'

const PAGE = 'PAGE_CONT_PLAN'
// access: export-open — the tab's GhTables show CSV only on can(PAGE, 'EXPORT') (exportPage); Download (the
// month as an Upload Wide / Long file) shows only with Upload plans (canUpload), the server checks UPLOAD
const PREFS = 'contPlan.table.'
const RUN_TONE = {
  RUNNING: 'bg-sky-50 text-sky-800', OK: 'bg-emerald-50 text-emerald-800', CHECKED: 'bg-gray-100 text-gray-700',
  NO_CHANGE: 'bg-gray-100 text-gray-500', FAILED: 'bg-rose-50 text-rose-800',
}
const RUN_TEXT = { RUNNING: 'Running', OK: 'Updated', CHECKED: 'Checked only', NO_CHANGE: 'No change', FAILED: 'Failed' }
const FIX_TEXT = { none: 'No — not 100% is an error', proportional: 'Proportionally', largest: 'On its biggest value' }
const STATUS_TEXT = { READY: 'Change', FIXED: 'Change (made 100%)', SAME: 'No change', ERROR: 'Error', SKIPPED: 'Skipped' }
const STATUS_TONE = { READY: 'bg-indigo-50 text-indigo-800', FIXED: 'bg-indigo-50 text-indigo-800', SAME: 'bg-gray-100 text-gray-500', ERROR: 'bg-rose-50 text-rose-800', SKIPPED: 'bg-amber-50 text-amber-800' }
const OLD_SHAPE = { WIDE: 'old Wide view', LONG: 'old Long view', MONTHS12: 'old 12-month view' }   // before Set up jobs
const monthLabel = (iso) => {
  const [y, m] = String(iso || '').split('-').map(Number)
  return y && m ? `${['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][m - 1]}-${y}` : '—'
}
const chip = (tone, t) => <span className={`px-1.5 py-0.5 rounded text-[11px] font-semibold whitespace-nowrap ${tone}`}>{t}</span>
const took = (r) => {
  if (!r.STARTED_AT || !r.ENDED_AT) return ''
  const s = Math.round((new Date(r.ENDED_AT.replace(' ', 'T')) - new Date(r.STARTED_AT.replace(' ', 'T'))) / 1000)
  return s >= 60 ? `${Math.floor(s / 60)} m ${s % 60} s` : `${s} s`
}
const isMonthly = (j) => {                                 // a Get Data job whose table reads as a monthly plan
  const c = new Set((j.COLUMNS || []).map(x => String(x).toUpperCase()))
  return (c.has('MONTH_DATE') && c.has('SUB_VALUE') && c.has('CONT_PCT')) || (c.has('PLAN_MONTH') && c.has('ST_CD') && c.has('MAJ_CAT'))
    || (c.has('FIRST_MONTH_DATE') && c.has('M0') && c.has('SUB_VALUE')) || /\.V_GD_CONT_/i.test(j.SOURCE_OBJECT || '')
}
/* the job's own schedule, as Get Data keeps it (Get Data › Sync Jobs sets it) */
const scheduleText = (j) => {
  if (!j) return ''
  if (j.TRIGGER_TYPE === 'on_change') return 'When the source changes'
  if (j.TRIGGER_TYPE !== 'schedule') return 'By hand only'
  const s = j.SCHEDULE_CONFIG || {}
  if (s.freq === 'every_n_hours') return `Every ${s.every_n_hours} h${s.start && s.end ? ` (${s.start}–${s.end})` : ''}`
  const t = (s.times || []).join(', ')
  return s.freq === 'daily' ? `Daily ${t}` : `${s.freq || ''} ${t}`.trim()
}
// from=cont-plan: Get Data shows "Back to CONT% Plan" (user, 2026-12-10)
const jobHref = (j) => `/get-data/snowflake/jobs?${j ? `edit=${j.JOB_ID}&` : ''}from=cont-plan`
const pct = (x) => (x === null || x === undefined ? '' : String(Math.round(Number(x) * 100) / 100))
const btn = 'flex items-center gap-1 px-1.5 py-0.5 rounded border border-gray-300 hover:bg-gray-50 disabled:opacity-40'
const useEsc = (fn) => useEffect(() => {
  const k = (e) => { if (e.key === 'Escape') { e.stopPropagation(); fn() } }
  window.addEventListener('keydown', k, true)
  return () => window.removeEventListener('keydown', k, true)
}, [fn])

/* a full-screen window stacked on the tab (the "new model" drill: back / Esc, Close) */
function Window({ z, back, onBack, onClose, title, sub, children }) {
  return (
    <div className="fixed inset-0 bg-white overflow-auto px-3 pb-3 text-xs" style={{ zIndex: z, margin: 0 }} aria-label={title}>
      <div className="sticky top-0 z-20 -mx-3 mb-3 px-3 py-1.5 bg-indigo-600 text-white flex flex-wrap items-center gap-x-2 gap-y-1 shadow">
        <button onClick={onBack} title="Back to the window under this one (Esc)"
          className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
          <ArrowLeft size={13} /> {back}
        </button>
        <span className="font-semibold">{title}</span>
        {sub && <span className="text-indigo-100">{sub}</span>}
        <button onClick={onClose} title="Close every window" className="ml-auto inline-flex items-center gap-1 px-2 py-0.5 rounded border border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50">
          <X size={13} /> Close
        </button>
      </div>
      {children}
    </div>
  )
}

/* the month converted to an Upload file: Wide (a column per value) or Long (a row per value) */
function DownloadPair({ mc, dl, onDownload }) {
  const one = (layout, title, tip) => (
    <button disabled={!!dl} onClick={() => onDownload(mc, layout)} title={tip} className={btn}>
      {dl === `${mc || '*'}|${layout}` ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />} {title}
    </button>
  )
  return (
    <span className="flex items-center gap-1">
      {one('wide', 'Download Wide', 'GRID, ST_CD, MAJ_CAT and a column per value, CONT %')}
      {one('long', 'Long', 'GRID, ST_CD, MAJ_CAT, VALUE, CONT_PCT — a row per value')}
    </span>
  )
}

/* Compare: the month of the grid's Get Data table against Master_CONT_<grid> — per MAJ_CAT, then one MAJ_CAT in
   Wide (today % → monthly plan %), each a window stacked on the one under it. Nothing is written. */
function Compare({ link, month, canUpload, admin, onUpdate, onClose }) {
  const [sum, setSum] = useState(null)
  const [one, setOne] = useState(null)                   // { mc, status, data | null }
  const [err, setErr] = useState('')
  const [dl, setDl] = useState('')
  useEffect(() => {
    contPlanAPI.sfCompare(link.GRID).then(r => setSum(r.data.data))
      .catch(e => setErr(e?.response?.data?.detail || 'Could not compare the monthly plan'))
  }, [link.GRID])
  const open = useCallback((mc, status) => {
    setOne({ mc, status, data: null })
    contPlanAPI.sfCompare(link.GRID, mc).then(r => setOne(o => (o && o.mc === mc ? { ...o, data: r.data.data } : o)))
      .catch(e => { toast.error(e?.response?.data?.detail || `Could not read ${mc}`, { duration: 8000 }); setOne(null) })
  }, [link.GRID])
  useEsc(useCallback(() => { if (one) setOne(null); else onClose() }, [one, onClose]))
  const download = async (mc, layout = 'wide') => {
    setDl(`${mc || '*'}|${layout}`)
    try {
      saveBlob(await contPlanAPI.sfDownload(link.GRID, mc || '', layout), `monthly_plan_${link.GRID}${layout === 'long' ? '_long' : ''}.xlsx`)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not download the monthly plan', { duration: 8000 })
    } finally {
      setDl('')
    }
  }
  const countCell = (r, k, status) => (r[k] ? <button onClick={() => open(r.MAJ_CAT, status)} className="font-semibold text-indigo-700 hover:underline"><Fig v={r[k]} /></button> : '0')
  const mcCols = [
    { key: 'MAJ_CAT', label: 'MAJ_CAT', render: r => <button onClick={() => open(r.MAJ_CAT)} className="font-semibold text-indigo-700 hover:underline">{r.MAJ_CAT}</button> },
    { key: 'PLANS', label: 'PLANS', align: 'right', render: r => countCell(r, 'PLANS') },
    { key: 'CHANGE', label: 'CHANGE', align: 'right', render: r => countCell(r, 'CHANGE', 'Change') },
    { key: 'SAME', label: 'NO CHANGE', align: 'right', render: r => countCell(r, 'SAME', 'No change') },
    { key: 'ERROR', label: 'ERRORS', align: 'right', render: r => (r.ERROR ? <button onClick={() => open(r.MAJ_CAT, 'Error')} className="font-semibold text-rose-700 hover:underline"><Fig v={r.ERROR} /></button> : '0') },
    { key: 'SKIPPED', label: 'SKIPPED', align: 'right', render: r => countCell(r, 'SKIPPED', 'Skipped') },
  ]
  const d = one?.data
  const valCols = (d?.VALUES || []).map(v => ({
    key: `V:${v}`, label: v, align: 'right', band: 'vals',
    value: r => { const c = r.CELLS[v]; return c ? (c[1] ?? c[0]) : null },
    render: r => {
      const c = r.CELLS[v]
      if (!c) return ''
      const [a, b] = c
      if ((a ?? 0) === (b ?? 0)) return pct(b ?? a)
      return <span className="px-1 rounded bg-amber-50 whitespace-nowrap" title={`today ${a ?? 'not in the plan'} → monthly plan ${b ?? 'not in the plan'}`}>
        <span className="text-gray-400 line-through">{a == null ? '—' : pct(a)}</span> → <b className="text-amber-900">{b == null ? '—' : pct(b)}</b></span>
    },
  }))
  const rowCols = [
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold">{r.ST_CD}</span> },
    { key: 'STATUS', label: 'STATUS', value: r => (r.STATUS === 'FIXED' ? 'Change' : STATUS_TEXT[r.STATUS] || r.STATUS),
      render: r => chip(STATUS_TONE[r.STATUS] || STATUS_TONE.SAME, STATUS_TEXT[r.STATUS] || r.STATUS) },
    { key: 'TOTAL_TODAY', label: 'TOTAL TODAY %', align: 'right', value: r => r.TOTAL_TODAY },
    { key: 'TOTAL', label: 'TOTAL %', align: 'right', value: r => r.TOTAL },
    ...valCols,
    { key: 'CHANGES', label: 'CHANGES', w: 260 },
    { key: 'NOTE', label: 'NOTE', w: 320 },
  ]
  const changes = (sum?.MAJ_CATS || []).reduce((s, r) => s + (r.CHANGE || 0), 0)
  return (
    <>
      <Window z={90} back="Monthly plans" onBack={onClose} onClose={onClose}
        title={`${link.GRID} · ${monthLabel(sum?.MONTH || month)} — Snowflake plan vs ${sum?.PLAN_TABLE || link.PLAN_TABLE || 'the plan table'}`}
        sub="nothing is written · Esc goes back">
        {err && <div className="rounded border border-rose-200 bg-rose-50 px-3 py-2 text-rose-800">{err}</div>}
        {!sum && !err && <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading {link.JOB?.TARGET_TABLE} and comparing every plan with {link.PLAN_TABLE || link.GRID}…</div>}
        {sum && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-gray-600">
              <span>Get Data load #{sum.LOAD_ID} of {fmtDateTime(sum.LOADED_AT, { seconds: false })} · <Fig v={sum.INFO?.PLANS} /> plans</span>
              <span><b className="text-indigo-800"><Fig v={changes} /></b> plan(s) change — only these are updated</span>
              <span className="flex-1" />
              {canUpload && <DownloadPair mc="" dl={dl} onDownload={download} />}
              {admin && (
                <button disabled={!changes || link.RUNNING} onClick={() => onUpdate(link)} title={changes ? `Update the ${changes} changed plan(s) now` : 'Nothing changes'}
                  className="flex items-center gap-1 px-2 py-0.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-40">
                  <Play size={12} /> Update now
                </button>
              )}
            </div>
            <GhTable id="sf.compare.majcat" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={sum.MAJ_CATS} columns={mcCols}
              rowKey={r => r.MAJ_CAT} maxHeight="calc(100vh - 150px)" csvName={`cont_plan_${link.GRID}_monthly_vs_plan`}
              totals={rows => ({ MAJ_CAT: 'TOTAL', ...Object.fromEntries(['PLANS', 'CHANGE', 'SAME', 'ERROR', 'SKIPPED'].map(k => [k, rows.reduce((s, r) => s + (r[k] || 0), 0)])) })}
              emptyText="The month has no plan in your data scope." />
          </div>
        )}
      </Window>
      {one && (
        <Window z={91} back={link.GRID} onBack={() => setOne(null)} onClose={onClose}
          title={`${link.GRID} · ${one.mc} · ${monthLabel(sum?.MONTH || month)} — today % → monthly plan %`}
          sub="a changed value shows today → plan · Esc goes back">
          {!d && <div className="flex items-center gap-2 text-gray-500 py-6 justify-center"><Loader2 size={14} className="animate-spin" /> Reading {one.mc}…</div>}
          {d && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-x-4 text-gray-600">
                <span>{d.ROWS.length} store plan(s), {d.VALUES.length} value(s); a value with no number in the monthly plan becomes 0%</span>
                <span className="flex-1" />
                {canUpload && <DownloadPair mc={one.mc} dl={dl} onDownload={download} />}
              </div>
              <GhTable key={`${one.mc}|${one.status || ''}`} id="sf.compare.wide" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader stickyFirst
                rows={d.ROWS} columns={rowCols} rowKey={r => r.ST_CD} maxHeight="calc(100vh - 140px)"
                bands={[{ key: 'vals', label: 'CONT % — TODAY → MONTHLY PLAN', tip: 'a changed value shows today (struck) → the monthly plan; blank = not in either plan' }]}
                initialFilters={one.status ? { STATUS: { sel: [one.status] } } : undefined}
                csvName={`cont_plan_${link.GRID}_${one.mc}_monthly_vs_plan`} emptyText="No store plan." />
            </div>
          )}
        </Window>
      )}
    </>
  )
}

/* a grid's settings (admins): when it runs, where the changed plans go, the checks; More = the job and its view */
function SettingsBox({ link, onClose, onSaved, onRemoved }) {
  const [f, setF] = useState({
    on_load: !!link.ON_LOAD, update_mode: link.UPDATE_MODE || 'SUBMIT', fix: link.FIX, allow_new: link.ALLOW_NEW,
    allow_unlisted: link.ALLOW_UNLISTED, gd_job_id: link.GD_JOB_ID || '',
  })
  const [more, setMore] = useState(false)
  const [jobs, setJobs] = useState(null)
  const [busy, setBusy] = useState(false)
  const set = (k, v) => setF(x => ({ ...x, [k]: v }))
  useEsc(onClose)
  useEffect(() => {
    if (!more || jobs) return
    contPlanAPI.gdJobs().then(r => setJobs(r.data.data.filter(j => isMonthly(j) || j.JOB_ID === link.JOB_ID)))
      .catch(() => setJobs([]))
  }, [more, jobs, link.JOB_ID])
  const plan = link.PLAN_TABLE || `the ${link.GRID} plan table`
  const save = async () => {
    if (f.on_load && f.update_mode === 'APPLY' && !(link.ON_LOAD && link.UPDATE_MODE === 'APPLY') && !await confirmDialog({
      tone: 'warn', title: `Update ${plan} with no approval?`,
      body: `After each Get Data load of ${link.GRID}, the plans that changed in Snowflake are written to ${plan} at once — nobody approves them. The history names this setting and you.`,
      confirmLabel: 'Yes, update directly' })) return
    setBusy(true)
    try {
      const r = await contPlanAPI.sfLinkSave(link.GRID, {
        gd_job_id: f.gd_job_id ? Number(f.gd_job_id) : null, on_load: f.on_load, update_mode: f.update_mode, fix: f.fix,
        allow_new: f.allow_new, allow_unlisted: f.allow_unlisted,
      })
      toast.success(`${r.data.message}${f.on_load ? ` — updates after each Get Data load (${f.update_mode === 'APPLY' ? 'directly' : 'for approval'})` : ' — by hand only'}`, { duration: 8000 })
      onSaved()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not save the settings', { duration: 8000 })
    } finally {
      setBusy(false)
    }
  }
  // Remove (2026-12-10: "in case if need to remove one of grid and add another one"): off the list, its job switched off
  const remove = async () => {
    const job = link.JOB ? `Its Get Data job ${link.JOB.JOB_NAME} is switched off — kept, with its table and load history (switch it on or delete it in Get Data).` : ''
    if (!await confirmDialog({
      tone: 'danger', title: `Remove ${link.GRID} from Monthly plans?`,
      body: `No more updates of ${plan} from Snowflake after loads, and no Compare / Update now for it. ${job} ${plan}, the update history and requests already sent are not touched. Add grid brings it back.`,
      confirmLabel: 'Remove' })) return
    setBusy(true)
    try {
      const r = await contPlanAPI.sfGridRemove(link.GRID)
      toast.success(r.data.message, { duration: 8000 })
      onRemoved()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not remove the grid', { duration: 8000 })
    } finally {
      setBusy(false)
    }
  }
  const radio = (k, v, title, help) => (
    <label className="flex items-start gap-1.5 cursor-pointer"><input type="radio" className="mt-0.5" checked={f[k] === v} onChange={() => set(k, v)} />
      <span><b>{title}</b>{help && <span className="text-gray-500"> — {help}</span>}</span></label>
  )
  return (
    <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-xl max-h-[90vh] flex flex-col text-xs" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2 px-4 py-3 border-b border-gray-100">
          <Settings size={14} className="text-indigo-600" />
          <b className="text-sm text-gray-800">{link.GRID} · settings</b>
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="p-4 space-y-4 overflow-auto">
          <div className="rounded border border-gray-200 bg-gray-50 px-3 py-2 flex flex-wrap items-center gap-x-2 gap-y-1">
            <CalendarClock size={13} className="text-gray-500" />
            {link.JOB ? <>
              <span>Get Data job <b>{link.JOB.JOB_NAME}</b> runs: <b>{scheduleText(link.JOB)}</b>{link.JOB.ENABLED ? '' : <span className="text-rose-700"> (switched off)</span>}</span>
              <Link to={jobHref(link.JOB)} className="ml-auto inline-flex items-center gap-1 text-indigo-700 hover:underline">Change it in Get Data <ExternalLink size={11} /></Link>
            </> : <span className="text-amber-700">No Get Data job yet — Set up jobs first.</span>}
          </div>
          <div className="space-y-1">
            <div className="font-semibold text-gray-700">1 · After each Get Data load</div>
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={f.on_load} onChange={e => set('on_load', e.target.checked)} />
              <span>When the load ends — on its schedule or run by hand in Get Data — compare with {plan} and update the changed plans <span className="text-gray-500">(on by default; off = only by hand: Compare / Update now)</span></span>
            </label>
          </div>
          <div className="space-y-1">
            <div className="font-semibold text-gray-700">2 · Changed plans go</div>
            {radio('update_mode', 'SUBMIT', 'For approval', 'a request to the approvers (Settings › Approvals)')}
            {radio('update_mode', 'APPLY', `Straight to ${plan}`, 'no approval')}
          </div>
          <div className="space-y-1">
            <div className="font-semibold text-gray-700">3 · Checks</div>
            <label className="flex items-center gap-1.5">A plan that is not 100%
              <select value={f.fix} onChange={e => set('fix', e.target.value)} className="border border-gray-300 rounded px-1.5 py-0.5">
                {Object.entries(FIX_TEXT).map(([k, t]) => <option key={k} value={k}>{k === 'none' ? t : `Make it 100% — ${t.toLowerCase()}`}</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1.5"><input type="checkbox" checked={f.allow_new} onChange={e => set('allow_new', e.target.checked)} />
              Allow values the plan table does not have yet (a new vendor, size …)</label>
            <label className="flex items-center gap-1.5"><input type="checkbox" checked={f.allow_unlisted} onChange={e => set('allow_unlisted', e.target.checked)} />
              Allow stores not in the store master</label>
          </div>
          <div className="border-t border-gray-100 pt-2">
            <button onClick={() => setMore(x => !x)} className="flex items-center gap-1 text-gray-600 hover:text-gray-900">
              {more ? <ChevronDown size={13} /> : <ChevronRight size={13} />} More — Get Data job
            </button>
            {more && (
              <div className="mt-2 space-y-3 pl-4">
                <label className="flex items-center gap-1 text-gray-600">Job
                  <select value={f.gd_job_id} onChange={e => set('gd_job_id', e.target.value)} className="flex-1 border border-gray-300 rounded px-1.5 py-1" aria-label="Get Data job">
                    <option value="">{link.VIEW ? `The job on ${link.VIEW.split('.').pop()}${!link.GD_JOB_ID && link.JOB ? ` — ${link.JOB.JOB_NAME} (#${link.JOB.JOB_ID})` : ''}` : 'Pick a job'}</option>
                    {(jobs || []).map(j => <option key={j.JOB_ID} value={j.JOB_ID}>{j.JOB_NAME} (#{j.JOB_ID}) → {j.TARGET_TABLE}</option>)}
                  </select>
                  {jobs === null && <Loader2 size={12} className="animate-spin text-gray-400" />}
                </label>
                {link.VIEW && <div className="text-gray-500">The view {link.VIEW.split('.').pop()} brings this month's rows of {link.SOURCE ? link.SOURCE.split('.').pop() : `VW_MTF_CONT_${link.SF_NAME}`} as they are; CONT% Plan converts them (× 100, one plan per store × MAJ_CAT).</div>}
              </div>
            )}
          </div>
        </div>
        <div className="flex items-center gap-2 px-4 py-3 border-t border-gray-100">
          <button disabled={busy} onClick={remove} className="flex items-center gap-1 px-2 py-1.5 rounded text-rose-700 hover:bg-rose-50 disabled:opacity-40"
            title="Take this grid off Monthly plans — Add grid brings it back"><Trash2 size={12} /> Remove</button>
          {f.on_load && f.update_mode === 'APPLY' && <span className="text-amber-800">Writes without approval after every load.</span>}
          <div className="flex-1" />
          <button onClick={onClose} className="px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50">Cancel</button>
          <button disabled={busy} onClick={save} className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-40">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Save size={12} />} Save
          </button>
        </div>
      </div>
    </div>
  )
}

/* Add grid (admins, 2026-12-10): a CONT% grid + the planners' Snowflake view VW_MTF_CONT_<X> → checked, linked, its
   Get Data view + job made and loaded once; after each load on, for approval (Settings changes it) */
function AddGrid({ defaultTimes, onClose, onAdded }) {
  const [src, setSrc] = useState(null)
  const [f, setF] = useState({ grid: '', sf_name: '' })
  const [busy, setBusy] = useState(false)
  useEsc(onClose)
  useEffect(() => {
    contPlanAPI.sfSources().then(r => setSrc(r.data.data))
      .catch(e => setSrc({ GRIDS: [], VIEWS: [], ERROR: e?.response?.data?.detail || 'Could not read the grids' }))
  }, [])
  const grids = (src?.GRIDS || []).filter(g => !g.LISTED)
  const views = src?.VIEWS || []
  const pickGrid = (g) => setF(x => ({ grid: g, sf_name: x.sf_name || (views.find(v => !v.USED_BY && v.X === g)?.X || '') }))
  const add = async () => {
    setBusy(true)
    try {
      const r = await contPlanAPI.sfGridAdd({ grid: f.grid, sf_name: f.sf_name, run: true })
      toast[r.data.success ? 'success' : 'error'](r.data.message, { duration: 10000 })
      onAdded(r.data.data?.SETUP ? [r.data.data.SETUP] : null)
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not add the grid', { duration: 10000 })
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-lg max-h-[90vh] flex flex-col text-xs" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2 px-4 py-3 border-b border-gray-100">
          <Plus size={14} className="text-indigo-600" />
          <b className="text-sm text-gray-800">Add a grid to Monthly plans</b>
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="p-4 space-y-3 overflow-auto">
          {!src ? <div className="flex items-center gap-2 text-gray-500"><Loader2 size={13} className="animate-spin" /> Reading the grids and Snowflake…</div> : <>
            <label className="block space-y-1">
              <span className="font-semibold text-gray-700">1 · Grid (its plan table)</span>
              <select value={f.grid} onChange={e => pickGrid(e.target.value)} className="w-full border border-gray-300 rounded px-1.5 py-1">
                <option value="">{grids.length ? 'Pick a grid' : 'Every CONT% grid is on the list'}</option>
                {grids.map(g => <option key={g.GRID} value={g.GRID}>{g.GRID} — {g.TABLE}</option>)}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="font-semibold text-gray-700">2 · Its monthly plan in Snowflake (V2RETAIL.AKS_SILVER)</span>
              <select value={f.sf_name} onChange={e => setF(x => ({ ...x, sf_name: e.target.value }))} className="w-full border border-gray-300 rounded px-1.5 py-1">
                <option value="">{views.some(v => !v.USED_BY) ? 'Pick a view' : 'No free VW_MTF_CONT_<X> view'}</option>
                {views.map(v => <option key={v.X} value={v.X} disabled={!!v.USED_BY}>VW_MTF_CONT_{v.X}{v.USED_BY ? ` — read by ${v.USED_BY}` : ''}</option>)}
              </select>
              {src.ERROR && <div className="text-rose-700">Snowflake could not be read: {src.ERROR}</div>}
              {!src.ERROR && !views.some(v => !v.USED_BY) && <div className="text-amber-800">Every VW_MTF_CONT_&lt;X&gt; view is read by a grid already — the planners publish the new grid's view first (same columns).</div>}
            </label>
            <div className="rounded border border-gray-200 bg-gray-50 px-3 py-2 space-y-0.5 text-gray-600">
              <div className="font-semibold text-gray-700">What happens</div>
              <div>• The view is checked: SRC, ST_CD, MAJ_CAT, SUB_VALUE, MONTH_DATE, CONT_PCT, UPDATED_AT.</div>
              <div>• Get Data gets the view V_GD_CONT_{f.sf_name || '<X>'} (this month's rows as they are) and the job CONT_PLAN_{f.grid || '<GRID>'} — daily {defaultTimes.join(', ')} IST; change it in Get Data. It loads once now.</div>
              <div>• After each load the month is compared with {f.grid ? `the ${f.grid} plan table` : 'the plan table'}; changed plans go for approval (Settings changes it).</div>
            </div>
          </>}
        </div>
        <div className="flex items-center gap-2 px-4 py-3 border-t border-gray-100">
          <div className="flex-1" />
          <button onClick={onClose} className="px-3 py-1.5 rounded border border-gray-300 hover:bg-gray-50">Cancel</button>
          <button disabled={busy || !f.grid || !f.sf_name} onClick={add} className="flex items-center gap-1 px-3 py-1.5 rounded bg-indigo-600 text-white font-semibold hover:bg-indigo-700 disabled:opacity-40">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />} Add grid
          </button>
        </div>
      </div>
    </div>
  )
}

/* the plans one update left out (errors / skipped), on top of the tab */
function RunPlans({ run, onClose }) {
  useEsc(onClose)
  const cols = [
    { key: 'ST_CD', label: 'ST_CD', render: r => <span className="font-semibold">{r.ST_CD}</span> },
    { key: 'MAJ_CAT', label: 'MAJ_CAT' },
    { key: 'STATUS', label: 'STATUS', render: r => chip(r.STATUS === 'ERROR' ? 'bg-rose-50 text-rose-800' : 'bg-amber-50 text-amber-800', r.STATUS === 'ERROR' ? 'Error' : 'Skipped') },
    { key: 'NOTE', label: 'WHY', w: 460 },
  ]
  return (
    <div className="fixed inset-0 z-[80] bg-black/30 flex items-center justify-center p-4" onClick={onClose}>
      <div className="bg-white rounded-lg shadow-2xl w-full max-w-5xl max-h-[90vh] flex flex-col" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2 px-4 py-3 border-b border-gray-100 text-xs">
          <Snowflake size={14} className="text-sky-600" />
          <b className="text-sm text-gray-800">Update #{run.RUN_ID} · {run.GRID} · {monthLabel(run.MONTH)} — plans left out</b>
          <span className="text-gray-500">{fmt(run.ERRORS)} errors, {fmt(run.SKIPPED)} skipped{run.DETAIL.length < (run.ERRORS || 0) + (run.SKIPPED || 0) ? ` (the first ${fmt(run.DETAIL.length)} kept)` : ''}</span>
          <div className="flex-1" />
          <button onClick={onClose} title="Close (Esc)"><X size={15} className="text-gray-400" /></button>
        </div>
        <div className="p-3 overflow-auto">
          <GhTable id="sf.run.plans" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={run.DETAIL} columns={cols}
            rowKey={r => `${r.ST_CD}|${r.MAJ_CAT}`} maxHeight="70vh" csvName={`cont_plan_sf_run_${run.RUN_ID}`} emptyText="No plan was left out." />
        </div>
      </div>
    </div>
  )
}

/* what Set up jobs did, grid by grid */
function SetupResult({ rows, onClose }) {
  const cols = [
    { key: 'GRID', label: 'GRID', render: r => <span className="font-semibold">{r.GRID}</span> },
    { key: 'VIEW_DONE', label: 'SNOWFLAKE VIEW' },
    { key: 'JOB_DONE', label: 'GET DATA JOB', value: r => `${r.JOB_ID ? `#${r.JOB_ID} ` : ''}${r.JOB_DONE}` },
    { key: 'RUN_ID', label: 'LOAD STARTED', value: r => (r.RUN_ID ? `run #${r.RUN_ID}` : '') },
    { key: 'ERROR', label: 'ERROR', w: 320, render: r => (r.ERROR ? <span className="text-rose-700">{r.ERROR}</span> : '') },
  ]
  return (
    <div className="rounded border border-emerald-200 bg-emerald-50/40 p-3 space-y-2">
      <div className="flex items-center gap-2">
        <Wrench size={13} className="text-emerald-700" />
        <b className="text-gray-800">Get Data jobs set up</b>
        <span className="text-gray-500">— the loads show in Get Data › Runs</span>
        <div className="flex-1" />
        <button onClick={onClose} title="Close"><X size={14} className="text-gray-400" /></button>
      </div>
      <GhTable id="sf.setup" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={rows} columns={cols} rowKey={r => r.GRID}
        csvName="cont_plan_get_data_setup" emptyText="Nothing to set up." />
    </div>
  )
}

/* Snowflake → Get Data job → compare → update: the whole flow in one line */
function Flow({ month }) {
  const box = (icon, t, s) => (
    <div className="flex items-center gap-1.5 rounded border border-gray-200 bg-white px-2 py-1">
      {icon}<div><div className="font-semibold text-gray-800">{t}</div><div className="text-[10px] text-gray-500">{s}</div></div>
    </div>
  )
  const arrow = <ArrowRight size={14} className="text-gray-400 shrink-0" />
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {box(<Snowflake size={14} className="text-sky-600" />, 'Snowflake plan', `${monthLabel(month)} rows, as they are`)}
      {arrow}
      {box(<Database size={14} className="text-indigo-600" />, 'Get Data job', 'runs on its schedule (set in Get Data)')}
      {arrow}
      {box(<Shuffle size={14} className="text-indigo-600" />, 'Convert + compare', '× 100, per store × MAJ_CAT, with Master_CONT')}
      {arrow}
      {box(<Play size={14} className="text-emerald-600" />, 'Update', 'when any load ends (schedule or Run now) — changed plans only')}
    </div>
  )
}

export default function SnowflakeTab({ setQ, canUpload }) {
  const [data, setData] = useState(null)
  const [runs, setRuns] = useState([])
  const [busy, setBusy] = useState('')
  const [edit, setEdit] = useState(null)
  const [open, setOpen] = useState(null)                  // an update whose left-out plans are shown
  const [setup, setSetup] = useState(null)                // what Set up jobs did
  const [cmp, setCmp] = useState(null)                    // the grid being compared (stacked windows)
  const [hist, setHist] = useState(false)                 // the update history shown
  const [adding, setAdding] = useState(false)             // the Add grid window
  const load = useCallback(() => Promise.all([contPlanAPI.sfLinks(), contPlanAPI.sfRuns('', 300)])
    .then(([a, b]) => { setData(a.data.data); setRuns(b.data.data) })
    .catch(e => toast.error(e?.response?.data?.detail || 'Could not read the monthly plans', { duration: 8000 })), [])
  useEffect(() => { load() }, [load])
  const links = useMemo(() => data?.links || [], [data])
  const running = runs.some(r => r.STATUS === 'RUNNING') || links.some(l => l.RUNNING || l.JOB?.RUNNING)
  useEffect(() => {                                        // an update or a load going on: read again every 4 s
    if (!running) return undefined
    const t = setTimeout(load, 4000)
    return () => clearTimeout(t)
  }, [running, runs, load])
  const admin = !!data?.admin
  const todo = (data?.missing || 0) + (data?.stale || 0)
  const updateNow = async (l) => {
    const plan = l.PLAN_TABLE || `the ${l.GRID} plan table`
    const direct = l.UPDATE_MODE === 'APPLY'
    if (!await confirmDialog({
      tone: direct ? 'warn' : undefined, title: `Update ${plan} now?`,
      body: `The ${monthLabel(data?.month)} plan of Get Data's last load (#${l.JOB?.LOAD_ID || '—'}, ${fmtAgo(l.JOB?.LOADED_AT)}) is compared with ${plan}; only the plans that changed are ${direct ? 'written at once — no approval' : 'sent for approval'}.`,
      confirmLabel: direct ? 'Update directly' : 'Send for approval' })) return
    setBusy(`run:${l.GRID}`)
    try {
      const r = await contPlanAPI.sfRunNow(l.GRID)
      toast.success(`${r.data.message} — see Last update`, { duration: 6000 })
      load()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not start the update', { duration: 8000 })
    } finally {
      setBusy('')
    }
  }
  const setUp = async () => {
    const miss = links.filter(l => l.NEEDS_SETUP).map(l => l.GRID)
    if (!await confirmDialog({
      title: `Set up the Get Data jobs (${miss.length})?`,
      body: `For ${miss.join(', ')}: the Snowflake view brings this month's rows (${monthLabel(data?.month)}) as they are and the Get Data job CONT_PLAN_<GRID> loads them. A job made now runs daily ${(data?.default_schedule?.times || []).join(', ')} IST; an existing job keeps its schedule (change it in Get Data). Each changed view is loaded once now.`,
      confirmLabel: 'Set up' })) return
    setBusy('setup')
    try {
      const r = await contPlanAPI.sfSetup({ run: 'changed', grids: miss })
      setSetup(r.data.data)
      toast[r.data.success ? 'success' : 'error'](r.data.message, { duration: 8000 })
      load()
    } catch (e) {
      toast.error(e?.response?.data?.detail || 'Could not set up the Get Data jobs', { duration: 8000 })
    } finally {
      setBusy('')
    }
  }
  const reqLink = (id) => (id ? <button onClick={() => setQ({ req: String(id) })} className="font-semibold text-indigo-700 hover:underline">REQ-{id}</button> : '')
  const left = (r) => (r.ERRORS || 0) + (r.SKIPPED || 0)
  const loadCell = (l) => {
    const j = l.JOB
    if (!j) return <span className="text-amber-700">no Get Data job</span>
    if (j.RUNNING) return chip('bg-sky-50 text-sky-800', 'Loading now')
    if (!j.LOAD_ID) return <span className="text-gray-400">never loaded</span>
    const ti = l.TABLE_INFO
    const old = OLD_SHAPE[ti?.SHAPE] || (ti?.MONTH && ti.MONTH !== data.month ? `holds ${monthLabel(ti.MONTH)}` : '')
    const failed = j.LAST_STATUS && j.LAST_STATUS !== 'success' && j.LAST_RUN_ID !== j.LOAD_ID
    return (
      <span title={`Get Data load #${j.LOAD_ID} · ${fmtDateTime(j.LOADED_AT, { seconds: false })}${failed && j.LAST_MESSAGE ? ` · then ${j.LAST_STATUS}: ${j.LAST_MESSAGE}` : ''}`}>
        {fmtAgo(j.LOADED_AT)} <span className="text-gray-500">· <Fig v={j.LOADED_ROWS} /> rows</span>
        {old && <span className="text-amber-700 font-semibold"> · {old}</span>}
        {failed && <> {chip('bg-rose-50 text-rose-800', `last load ${j.LAST_STATUS}`)}</>}
      </span>
    )
  }
  const afterCell = (l) => (!l.ON_LOAD ? chip('bg-gray-100 text-gray-600', 'Off — by hand')
    : l.UPDATE_MODE === 'APPLY' ? chip('bg-amber-50 text-amber-800', 'Update directly') : chip('bg-indigo-50 text-indigo-800', 'Send for approval'))
  const lastCell = (l) => {
    if (l.RUNNING) return chip(RUN_TONE.RUNNING, 'Updating now')
    const r = l.LAST_RUN
    if (!r) return <span className="text-gray-400">never</span>
    return (
      <span title={r.MESSAGE || ''} className="whitespace-nowrap">
        {chip(RUN_TONE[r.STATUS], RUN_TEXT[r.STATUS] || r.STATUS)}
        {r.STATUS === 'OK' && <span className="text-gray-600"> <Fig v={r.CHANGED} /> plans</span>}
        {r.REQ_ID ? <> · {reqLink(r.REQ_ID)}</> : null}
        <span className="text-gray-500"> · {fmtAgo(r.STARTED_AT)}</span>
      </span>
    )
  }
  const linkCols = [
    { key: 'GRID', label: 'GRID', render: l => <span className={`font-semibold ${l.GRID_OK ? 'text-gray-800' : 'text-gray-400 line-through'}`} title={l.GRID_OK ? l.PLAN_TABLE : 'no such plan table'}>{l.GRID}</span> },
    { key: 'JOB', label: 'GET DATA JOB', value: l => (l.JOB ? `${l.JOB.JOB_NAME} #${l.JOB.JOB_ID}` : ''),
      render: l => (l.JOB ? <Link to={jobHref(l.JOB)} className={`hover:underline ${l.JOB.ENABLED ? 'text-indigo-700' : 'text-gray-400 line-through'}`}
        title={`${l.JOB.SOURCE_OBJECT} → ${l.JOB.TARGET_TABLE}${l.JOB.ENABLED ? '' : ' (switched off)'} — opens the job in Get Data`}>{l.JOB.JOB_NAME}</Link>
        : <span className="text-amber-700">none yet</span>) },
    { key: 'SCHEDULE', label: 'SCHEDULE (GET DATA)', value: l => scheduleText(l.JOB),
      render: l => (l.JOB ? <span title="Set in Get Data › Sync Jobs — click the job to change it">{scheduleText(l.JOB)}</span> : '') },
    { key: 'LOAD', label: 'LAST LOAD', value: l => l.JOB?.LOADED_AT || '', render: loadCell },
    { key: 'AFTER', label: 'AFTER EACH LOAD', value: l => (!l.ON_LOAD ? 'Off' : l.MODE_TEXT), render: afterCell },
    { key: 'LAST', label: 'LAST UPDATE', value: l => l.LAST_RUN?.STARTED_AT || '', render: lastCell },
    { key: 'ACT', label: '', value: () => '',
      render: l => (
        <span className="flex gap-1">
          <button disabled={!l.GRID_OK || !l.JOB?.LOAD_ID} onClick={() => setCmp(l)} className={btn}
            title="This month in Snowflake against the plan table, MAJ_CAT by MAJ_CAT — nothing is written">
            <GitCompare size={11} /> Compare
          </button>
          {admin && <>
            <button disabled={!l.GRID_OK || !l.JOB?.LOAD_ID || !!busy || l.RUNNING || l.JOB?.RUNNING} onClick={() => updateNow(l)} className={btn}
              title="Compare and update the changed plans now, from Get Data's last load">
              {busy === `run:${l.GRID}` ? <Loader2 size={11} className="animate-spin" /> : <Play size={11} />} Update now
            </button>
            <button onClick={() => setEdit(l)} className={btn} title="After each load, where changed plans go, checks"><Settings size={11} /> Settings</button>
          </>}
        </span>
      ) },
  ]
  const runCols = [
    { key: 'RUN_ID', label: 'UPDATE', render: r => <span className="font-semibold">#{r.RUN_ID}</span> },
    { key: 'GRID', label: 'GRID' },
    { key: 'STARTED_AT', label: 'WHEN (IST)', value: r => r.STARTED_AT, render: r => fmtDateTime(r.STARTED_AT, { seconds: false, label: false }) },
    { key: 'TRIGGER_BY', label: 'BY', value: r => (r.TRIGGER_BY === 'MANUAL' ? `Update now · ${r.BY_USER}` : `After load #${r.LOAD_ID || '—'}`) },
    { key: 'STATUS', label: 'RESULT', value: r => RUN_TEXT[r.STATUS], render: r => chip(RUN_TONE[r.STATUS], RUN_TEXT[r.STATUS] || r.STATUS) },
    { key: 'CHANGED', label: 'CHANGED', align: 'right' },
    { key: 'LEFT', label: 'LEFT OUT', align: 'right', value: left,
      render: r => (left(r) ? <button onClick={() => setOpen(r)} className="text-rose-700 font-semibold hover:underline"><Fig v={left(r)} /></button> : '0') },
    { key: 'REQ_ID', label: 'REQUEST', render: r => <span>{reqLink(r.REQ_ID)}{r.REQ_STATUS ? <span className="text-gray-500"> {String(r.REQ_STATUS).toLowerCase()}</span> : ''}</span> },
    { key: 'TOOK', label: 'TOOK', value: took },
    { key: 'MESSAGE', label: 'WHAT HAPPENED', w: 420 },
  ]
  if (!data) return <div className="flex items-center gap-2 text-xs text-gray-500 p-3"><Loader2 size={14} className="animate-spin" /> Reading the monthly plans…</div>
  return (
    <div className="space-y-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <Flow month={data.month} />
        <div className="flex-1" />
        {admin && (
          <button disabled={!!busy} onClick={() => setAdding(true)} className={btn} title="Add another CONT% grid whose monthly plan the planners keep in Snowflake (VW_MTF_CONT_<X>)">
            <Plus size={12} /> Add grid
          </button>
        )}
        {admin && todo > 0 && (
          <button disabled={!!busy} onClick={setUp} className={btn} title="Make each grid's Get Data view bring this month's rows as they are (its schedule is kept)">
            {busy === 'setup' ? <Loader2 size={12} className="animate-spin" /> : <Wrench size={12} />} Set up jobs ({todo})
          </button>
        )}
        <button onClick={load} className={btn}><RefreshCw size={12} className={running ? 'animate-spin' : ''} /> Refresh</button>
      </div>
      {todo > 0 && !admin && <div className="rounded border border-amber-200 bg-amber-50 px-3 py-1.5 text-amber-800">{todo} grid(s) are not set up yet — an admin does it here.</div>}
      {setup && <SetupResult rows={setup} onClose={() => setSetup(null)} />}
      <GhTable id="sf.links.v2" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={links} columns={linkCols} rowKey={l => l.GRID}
        csvName="cont_plan_monthly_plans" emptyText="No grid has a monthly plan." />
      <div>
        <button onClick={() => setHist(x => !x)} className="flex items-center gap-1 font-semibold text-gray-700 hover:text-gray-900">
          {hist ? <ChevronDown size={13} /> : <ChevronRight size={13} />} Update history <span className="font-normal text-gray-400">({runs.length})</span>
        </button>
        {hist && (
          <div className="mt-1">
            <GhTable id="sf.runs.v2" prefsPrefix={PREFS} exportPage={PAGE} compact wrapHeader rows={runs} columns={runCols} rowKey={r => r.RUN_ID}
              maxHeight="50vh" csvName="cont_plan_monthly_plan_updates" emptyText="No update yet." />
          </div>
        )}
      </div>
      {edit && <SettingsBox key={edit.GRID} link={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load() }}
        onRemoved={() => { setEdit(null); load() }} />}
      {adding && <AddGrid defaultTimes={data?.default_schedule?.times || []} onClose={() => setAdding(false)}
        onAdded={(rows) => { setAdding(false); if (rows) setSetup(rows); load() }} />}
      {open && <RunPlans run={open} onClose={() => setOpen(null)} />}
      {cmp && <Compare link={cmp} month={data.month} canUpload={canUpload} admin={admin} onClose={() => setCmp(null)}
        onUpdate={async (l) => { await updateNow(l) }} />}
    </div>
  )
}
