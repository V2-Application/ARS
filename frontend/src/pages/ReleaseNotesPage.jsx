/**
 * What's New: the versions of ARS and their features (2026-12-16; backend services/version_service.py).
 *
 * PROD records a version by itself at the first start after a code pull. Left: the versions, newest first. Right: what
 * was new, better or fixed, by module, in simple words with an example. Everybody signed in reads it; a super admin also
 * sees the checks of that start, what is to be done once after the deploy, and may correct or add a feature. On a test
 * copy super admins see the notes PROD has not recorded yet as "Next version".
 */
import { useCallback, useEffect, useState } from 'react'
import { History } from 'lucide-react'
import { releaseNotesAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import useWhatsNew from '@/hooks/useWhatsNew'
import { fmtDate, fmtDateTime } from '@/utils/istTime'
import VersionView from '@/components/whatsnew/VersionView'
import OlderNotes from '@/components/whatsnew/OlderNotes'

const NEXT = 'next', OLDER = 'older'
const count = (c) => [['New', 'new'], ['Better', 'better'], ['Fixed', 'fixed']].filter(([k]) => c?.[k]).map(([k, w]) => `${c[k]} ${w}`).join(' · ') || 'Nothing to see for users'

export default function ReleaseNotesPage() {
  const isSuper = !!useAuthStore(s => s.isSuperAdmin?.())
  const { markSeen } = useWhatsNew()
  const [list, setList] = useState(null)
  const [next, setNext] = useState([])
  const [pick, setPick] = useState(null)          // version id, NEXT or OLDER
  const [detail, setDetail] = useState(null)
  const [failed, setFailed] = useState('')

  const load = useCallback(async () => {
    try {
      const d = (await releaseNotesAPI.versions()).data.data
      const waiting = isSuper ? (await releaseNotesAPI.waiting()).data.data : []
      setList(d)
      setNext(waiting)
      setPick(p => p ?? (d.running?.id || d.versions[0]?.id || (waiting.length ? NEXT : OLDER)))
      setFailed('')
    } catch (e) { setFailed(e.response?.data?.detail || 'The versions could not be read.') }
  }, [isSuper])
  useEffect(() => { load() }, [load])
  useEffect(() => { markSeen() }, [markSeen])

  const loadDetail = useCallback(async (id) => {
    try { setDetail((await releaseNotesAPI.version(id)).data.data) }
    catch (e) { setFailed(e.response?.data?.detail || 'This version could not be read.') }
  }, [])
  useEffect(() => { if (typeof pick === 'number') loadDetail(pick) }, [pick, loadDetail])

  if (!list) {
    return <div className="p-6 text-sm text-gray-500">{failed ? <>{failed} <button onClick={load} className="text-primary-600 hover:underline">Try again</button></> : 'Loading…'}</div>
  }
  const { versions, running, log } = list
  const entry = (id, title, sub, badge) => (
    <button key={id} onClick={() => setPick(id)} aria-current={pick === id}
      className={`w-full text-left rounded-lg px-3 py-2 border-l-2 ${pick === id ? 'bg-primary-50 border-primary-600' : 'border-transparent hover:bg-gray-50'}`}>
      <span className="flex items-center justify-between gap-2">
        <span className={`text-[13px] font-semibold ${pick === id ? 'text-primary-700' : 'text-gray-800'}`}>{title}</span>
        {badge && <span className="text-[10px] font-semibold text-emerald-700 whitespace-nowrap">{badge}</span>}
      </span>
      <span className="block text-[11px] text-gray-500">{sub}</span>
    </button>
  )
  const v = versions.find(x => x.id === pick)

  return (
    <div className="p-4">
      <h1 className="page-title">What's New</h1>
      <p className="text-[12px] text-gray-500 mt-0.5 mb-4">What changed in ARS, version by version.</p>
      {failed && <p className="text-sm text-red-700 mb-3">{failed}</p>}
      {running?.kind === 'BACK' && (
        <p className="text-[13px] text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-3 py-2 mb-4">
          ARS went back to {running.version ? `version ${running.version}` : 'code from before the first version'} on {fmtDateTime(running.at, { seconds: false })}. Features of later versions are not there now.
        </p>
      )}
      <div className="flex flex-col md:flex-row gap-4 items-start">
        <nav aria-label="Versions" className="card p-2 w-full md:w-56 shrink-0 md:sticky md:top-3 space-y-0.5 max-h-[40vh] md:max-h-[80vh] overflow-auto">
          {next.length > 0 && entry(NEXT, 'Next version', `${next.length} features, not on PROD yet`)}
          {versions.map(x => entry(x.id, `Version ${x.version}`, <>{fmtDate(x.at)}<br />{count(x.counts)}</>, running?.id === x.id ? 'Running' : ''))}
          {entry(OLDER, 'Older notes', 'Until 24 Jul 2026')}
          {isSuper && log.length > 0 && (
            <div className="px-3 pt-2 mt-1 border-t border-gray-100 text-[11px] text-gray-500 space-y-1">
              <div className="font-semibold text-gray-600 flex items-center gap-1"><History size={11} /> Other starts</div>
              {log.slice(0, 5).map((l, i) => <div key={i}>{fmtDateTime(l.at, { seconds: false, label: false })}: {l.kind === 'BACK' ? 'back' : 'forward'} to {l.version || 'older code'}</div>)}
            </div>
          )}
        </nav>
        <div className="flex-1 min-w-0 w-full">
          {pick === OLDER && <OlderNotes isSuper={isSuper} />}
          {pick === NEXT && <VersionView key={NEXT} title="Next version" isSuper={isSuper} onChanged={load}
            sub="PROD records these at its first start after the code pull. Only super admins see this list." data={{ id: null, features: next, checks: null }} />}
          {v && detail?.id === pick && <VersionView key={pick} title={`Version ${detail.version}`} data={detail} isSuper={isSuper}
            sub={`On PROD since ${fmtDateTime(detail.at, { seconds: false })}`} onChanged={() => { load(); loadDetail(pick) }} />}
          {v && detail?.id !== pick && !failed && <div className="card p-6 text-sm text-gray-500">Loading…</div>}
        </div>
      </div>
    </div>
  )
}
