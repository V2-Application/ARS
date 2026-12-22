/**
 * The note admins see on every page when the second process needs them (2026-12-15; Settings › Server):
 * red — it is not running, so loads, reports and mails wait; amber — mails failed and wait for "Send again".
 * Asked once a minute while the tab is shown; with the second process off only once per page load (that answer
 * costs the server no query).
 */
import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { AlertTriangle } from 'lucide-react'
import { serverAPI } from '@/services/api'
import useAuthStore from '@/store/authStore'
import usePoll from '@/hooks/usePoll'
import { fmtDateTime } from '@/utils/istTime'

export default function JobsNote() {
  const admin = useAuthStore(s => s.roles.includes('SUPER_ADMIN') || s.roles.includes('ADMIN'))
  const [st, setSt] = useState(null)
  const read = useCallback(() => serverAPI.status().then(r => setSt(r.data.data)).catch(() => {}), [])
  useEffect(() => {
    if (!admin) return undefined
    read()
    window.addEventListener('ars:jobs', read)
    return () => window.removeEventListener('ars:jobs', read)
  }, [admin, read])
  usePoll(read, { busyMs: 60000, idleMs: 60000, immediate: false, enabled: admin && !!st?.two })

  const j = st?.two ? st.jobs : null
  if (!admin || !j || (j.alive && !j.failed_mails)) return null
  return (
    <div role="alert" className={`flex items-center gap-2 px-3 py-1.5 text-sm border-b ${j.alive
      ? 'bg-amber-50 border-amber-200 text-amber-900' : 'bg-red-50 border-red-200 text-red-800'}`}>
      <AlertTriangle size={15} className="shrink-0" />
      <span className="min-w-0">
        {j.alive
          ? `${j.failed_mails} approval mail${j.failed_mails > 1 ? 's were' : ' was'} not sent.`
          : `The second process on ${st.host} is not running${j.seen_at ? ` since ${fmtDateTime(j.seen_at)}` : ''}. Loads, reports, SAP pulls and mails wait (${j.waiting}).`}
      </span>
      <Link to="/settings?tab=server" className="underline font-medium shrink-0">Open</Link>
    </div>
  )
}
