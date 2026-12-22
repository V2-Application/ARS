/**
 * Settings › Server (role ADMIN / SUPER_ADMIN; backend endpoints/server_jobs.py, services/job_queue.py; 2026-12-15).
 *
 * 1. The switch: Get Data loads, reports, SAP pulls and approval mails in a second process, so they cannot slow the
 *    pages and a restart of the pages does not stop them. Saved in this server's .env (super admin only); it starts
 *    with the next restart of ARS.
 * 2. The switch "this server is PROD": it records a version at the first start after a code pull (What's New).
 * 3. Whether the second process is running, and the jobs handed to it in the last 7 days. A mail that was being sent
 *    when it stopped is never sent again by itself: "Send again" here.
 *
 * access: export-open — the tab and its API are for ADMIN / SUPER_ADMIN only; the table's Export ▾ still goes through
 * GhTable's can(exportPage, 'EXPORT').
 */
import { useCallback, useEffect, useState } from 'react'
import toast from 'react-hot-toast'
import { RefreshCw, Server } from 'lucide-react'
import { serverAPI } from '@/services/api'
import { GhTable } from '@/components/reports/GhTable'
import { confirmDialog } from '@/components/ui/ConfirmDialog'
import useAuthStore from '@/store/authStore'
import usePoll from '@/hooks/usePoll'
import { fmtDateTime } from '@/utils/istTime'

const at = (v) => (v ? fmtDateTime(v, { label: false }) : '')
const STATUS = {
  QUEUED: ['Waiting', 'text-amber-700'], RUNNING: ['Running', 'text-blue-700'], DONE: ['Done', 'text-emerald-700'],
  FAILED: ['Failed', 'text-red-700 font-semibold'], CANCELLED: ['Stopped', 'text-gray-500'],
}
const took = (s) => {
  if (s == null) return ''
  const m = Math.floor(s / 60)
  return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : m ? `${m} min ${s % 60} s` : `${s} s`
}

const lostMail = (r) => r.KIND === 'MAIL' && r.STATUS === 'FAILED'

export default function ServerPanel() {
  const isSuper = useAuthStore(s => s.isSuperAdmin?.())
  const [st, setSt] = useState(null)
  const [jobs, setJobs] = useState([])
  const [failed, setFailed] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(async () => {
    try {
      const s = (await serverAPI.status(true)).data.data
      setSt(s)
      setJobs(s.two || s.wanted ? (await serverAPI.jobs()).data.data || [] : [])
      setFailed('')
    } catch (e) {
      setFailed(e.response?.data?.detail || 'The server status could not be read.')
    }
  }, [])
  useEffect(() => { load() }, [load])
  usePoll(load, { busyMs: 5000, idleMs: 15000, busy: () => jobs.some(j => j.STATUS === 'QUEUED' || j.STATUS === 'RUNNING'), immediate: false, enabled: !!st?.two })

  const save = async (on) => {
    const ok = await confirmDialog({
      title: on ? 'Switch the second process on?' : 'Switch the second process off?',
      body: on
        ? `After the next restart of ARS on ${st.host}, Get Data loads, reports, SAP pulls and approval mails run in their own window, "PROD Jobs". Keep that window open. Until the restart nothing changes.`
        : `After the next restart of ARS on ${st.host}, one process does everything again, as before. Jobs still waiting are then done by it. Until the restart nothing changes.`,
      confirmLabel: on ? 'Switch on' : 'Switch off' })
    if (!ok) return
    setBusy(true)
    try {
      const r = await serverAPI.secondProcess(on)
      toast.success(r.data.message, { duration: 8000 })
      await load()
    } catch (e) { toast.error(e.response?.data?.detail || 'Not saved') } finally { setBusy(false) }
  }

  const saveVersions = async (on) => {
    const ok = await confirmDialog({
      title: on ? `Is ${st.host} the PROD server?` : `Stop recording versions on ${st.host}?`,
      body: on
        ? "Switch this on only on the PROD server. ARS then records the version that runs now, and a new one at the first start after each code pull. Everybody sees it on What's New."
        : "New code on this server then makes no new version. The versions already recorded stay on What's New.",
      confirmLabel: on ? 'Yes, this is PROD' : 'Switch off' })
    if (!ok) return
    setBusy(true)
    try { toast.success((await serverAPI.versionMaster(on)).data.message, { duration: 8000 }) }
    catch (e) { toast.error(e.response?.data?.detail || 'Not saved', { duration: 8000 }) }
    await load()
    setBusy(false)
  }

  const sendAgain = async (r) => {
    const ok = await confirmDialog({ title: 'Send this mail again?',
      body: `${r.TITLE}. Some people may already have got it and will get it twice.`, confirmLabel: 'Send again' })
    if (!ok) return
    try {
      toast.success((await serverAPI.sendAgain(r.JOB_ID)).data.message)
      window.dispatchEvent(new Event('ars:jobs'))
    } catch (e) { toast.error(e.response?.data?.detail || 'Not sent') }
    load()
  }

  const columns = [
    { key: 'JOB_ID', label: 'No.', render: r => String(r.JOB_ID) },
    { key: 'TITLE', label: 'Job' },
    { key: 'KIND_LABEL', label: 'Kind' },
    { key: 'STATUS', label: 'Status', value: r => STATUS[r.STATUS]?.[0] || r.STATUS,
      render: r => <span className={STATUS[r.STATUS]?.[1]}>{STATUS[r.STATUS]?.[0] || r.STATUS}</span> },
    ...(st?.two && jobs.some(lostMail) ? [{ key: 'again', label: 'Mail', nofilter: true, value: () => '',
      render: r => (lostMail(r) ? <button onClick={() => sendAgain(r)} className="text-indigo-600 hover:underline whitespace-nowrap">Send again</button> : null) }] : []),
    { key: 'ATTEMPTS', label: 'Try no.', align: 'right', tip: 'How often it was started. A Get Data load that was cut off starts again by itself, up to 3 tries.' },
    { key: 'CREATED_BY', label: 'Asked by' },
    { key: 'CREATED_AT', label: 'Asked (IST)', render: r => <span title={at(r.CREATED_AT)}>{at(r.CREATED_AT).replace(/ \d{4},/, '')}</span> },
    { key: 'SECONDS', label: 'Run time', align: 'right', render: r => took(r.SECONDS) },
    { key: 'MESSAGE', label: 'Message', wrap: true },
  ]

  if (!st) {
    return (
      <div className="card p-6 text-sm text-gray-500">
        {failed ? <>{failed} <button onClick={load} className="text-indigo-600 hover:underline">Try again</button></> : 'Loading…'}
      </div>
    )
  }
  const j = st.jobs
  return (
    <div className="card p-6 space-y-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="font-semibold text-gray-900 text-lg flex items-center gap-2"><Server size={18} /> Server {st.host}</h3>
          <p className="text-gray-500 text-sm mt-0.5">{st.two
            ? 'Two processes: the pages, and the jobs (loads, reports, SAP pulls, mails).'
            : 'One process does everything: pages, loads, reports, SAP pulls and mails.'}</p>
        </div>
        <button onClick={load} className="btn-secondary text-sm"><RefreshCw size={14} /> Refresh</button>
      </div>
      {failed && <p className="text-sm text-red-700">{failed}</p>}

      <div className="border border-gray-200 rounded-lg px-3 py-2.5 bg-gray-50">
        <label className="flex items-start gap-2 cursor-pointer">
          <input type="checkbox" className="w-4 h-4 mt-0.5 rounded border-gray-300" checked={st.wanted}
            disabled={!isSuper || busy || st.fixed} onChange={e => save(e.target.checked)} />
          <span>
            <span className="text-sm font-medium text-gray-800">Run loads, reports, SAP pulls and approval mails in a second process</span>
            <span className="block text-xs text-gray-500 mt-0.5">
              They can then not slow the pages, and a restart of the pages does not stop them. For this server only; it
              starts with the next restart of ARS.{!isSuper && ' Only a super admin can change it.'}
            </span>
          </span>
        </label>
        {st.restart_needed && (
          <p className="text-xs text-amber-800 bg-amber-50 border border-amber-200 rounded px-2 py-1.5 mt-2">
            Saved, not active yet: switched {st.wanted ? 'on' : 'off'} with the next restart of ARS on {st.host} (START_SERVERS.cmd restart).
          </p>
        )}
        <label className="flex items-start gap-2 cursor-pointer mt-4 pt-4 border-t border-gray-100">
          <input type="checkbox" className="w-4 h-4 mt-0.5 rounded border-gray-300" checked={!!st.version_master}
            disabled={!isSuper || busy || st.version_master_fixed} onChange={e => saveVersions(e.target.checked)} />
          <span>
            <span className="text-sm font-medium text-gray-800">This is the PROD server: record a version after each code pull</span>
            <span className="block text-xs text-gray-500 mt-0.5">
              At the first start with new code ARS makes the next version and lists its features on What's New. Leave it off
              on test PCs.{!isSuper && ' Only a super admin can change it.'}
            </span>
          </span>
        </label>
      </div>

      {st.two && j && (
        <p className={`text-sm ${j.alive ? 'text-gray-700' : 'text-red-700 font-medium'}`}>
          {j.alive
            ? <>The second process is <b className="text-emerald-700">running</b> since {at(j.started_at)} (IST). {j.running} running, {j.waiting} waiting.</>
            : <>The second process is <b>not running</b>{j.seen_at ? ` (last seen ${at(j.seen_at)} IST)` : ''}. {j.waiting} waiting.
                Start it on {st.host} with <code className="font-mono">START_SERVERS.cmd jobs</code>.</>}
        </p>
      )}

      {(st.two || jobs.length > 0) && (
        <GhTable id="jobs" prefsPrefix="settings.server." exportPage="APP_SETTINGS" rows={jobs} columns={columns} rowKey={r => r.JOB_ID}
          csvName="Server_jobs" maxHeight="55vh" stickyFirst emptyText="No job was handed over in the last 7 days." />
      )}
    </div>
  )
}
