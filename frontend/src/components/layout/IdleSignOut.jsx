import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Clock } from 'lucide-react'
import useAuthStore from '@/store/authStore'
import { authAPI, actionsInFlight } from '@/services/api'

/**
 * Idle sign-out (Business Rule SEC_IDLE_LOGOUT; settings come with /auth/me).
 *
 * - Idle = no mouse, key, click, scroll or touch in ANY ARS tab of this
 *   browser: every tab writes its last activity to one localStorage key.
 *   Background refreshes are not activity.
 * - The clock does not run while an action is waiting for the server
 *   (actionsInFlight) or while a job this user started is running (asked
 *   from /auth/running-jobs when the warning is due, then every minute while
 *   one runs — the clock starts again when the job ends).
 * - Warning `warn_minutes` before `idle_minutes`, with Stay signed in; then
 *   sign-out, which closes the server session too. Other tabs follow.
 * Signing out never stops a job: jobs run on the server.
 */
const KEY = 'ars_last_activity'
const readLast = () => { try { return Number(localStorage.getItem(KEY)) || 0 } catch { return 0 } }
const writeLast = (t = Date.now()) => { try { localStorage.setItem(KEY, String(t)) } catch { /* private mode */ } }
const EVENTS = ['mousemove', 'mousedown', 'keydown', 'wheel', 'scroll', 'touchstart']

export default function IdleSignOut() {
  const policy = useAuthStore(s => s.user?.session_policy)
  const logout = useAuthStore(s => s.logout)
  const navigate = useNavigate()
  const [secondsLeft, setSecondsLeft] = useState(null)   // warning countdown
  const lastWrite = useRef(0)
  const jobs = useRef({ running: false, checkedAt: 0, busy: false })

  const on = !!policy?.idle_logout
  const idleMs = Math.max(5, Number(policy?.idle_minutes) || 30) * 60000
  const warnMs = Math.min(Math.max(1, Number(policy?.warn_minutes) || 2) * 60000, idleMs - 60000)

  // Activity → the shared clock (written at most every 5 s)
  useEffect(() => {
    if (!on) return undefined
    writeLast()
    const mark = () => {
      const t = Date.now()
      if (t - lastWrite.current > 5000) { lastWrite.current = t; writeLast(t) }
    }
    EVENTS.forEach(e => window.addEventListener(e, mark, { passive: true, capture: true }))
    return () => EVENTS.forEach(e => window.removeEventListener(e, mark, { capture: true }))
  }, [on])

  // Signed out in another tab → this tab goes to the login page too
  useEffect(() => {
    const onStorage = (e) => {
      if ((e.key === 'access_token' || e.key === null) && !localStorage.getItem('access_token')) {
        window.location.href = '/login'
      }
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [])

  // The clock
  useEffect(() => {
    if (!on) return undefined
    const askJobs = async () => {
      if (jobs.current.busy) return
      jobs.current.busy = true
      try {
        const { data } = await authAPI.runningJobs()
        jobs.current.running = !!data?.data?.running
      } catch {
        jobs.current.running = false     // can't tell: the normal clock applies
      } finally {
        jobs.current.checkedAt = Date.now()
        jobs.current.busy = false
      }
    }
    const tick = async () => {
      if (actionsInFlight() > 0) { writeLast(); setSecondsLeft(null); return }
      const now = Date.now()
      // While a job of this user runs: keep the clock at zero, re-ask every minute
      if (jobs.current.running) {
        writeLast(now)
        setSecondsLeft(null)
        if (now - jobs.current.checkedAt > 60000) await askJobs()
        return
      }
      const idle = now - readLast()
      if (idle < idleMs - warnMs) { setSecondsLeft(null); return }
      // Warning due: ask once whether a job runs (again if the last answer is old)
      if (now - jobs.current.checkedAt > 60000) {
        await askJobs()
        if (jobs.current.running) { writeLast(); setSecondsLeft(null); return }
      }
      const left = Math.ceil((idleMs - (Date.now() - readLast())) / 1000)
      if (left > 0) { setSecondsLeft(left); return }
      setSecondsLeft(null)
      logout({ reason: 'idle' })
      navigate('/login')
    }
    const id = setInterval(tick, 1000)
    return () => clearInterval(id)
  }, [on, idleMs, warnMs, logout, navigate])

  if (!on || secondsLeft == null) return null
  const mm = Math.floor(secondsLeft / 60)
  const ss = String(secondsLeft % 60).padStart(2, '0')
  const stay = () => { writeLast(); setSecondsLeft(null) }
  return (
    <div className="fixed inset-0 z-[1000] flex items-center justify-center bg-black/30 px-4" role="alertdialog"
         aria-modal="true" aria-labelledby="idle-title" aria-describedby="idle-desc">
      <div className="w-full max-w-sm rounded-lg bg-white shadow-xl p-5 space-y-3">
        <div className="flex items-center gap-2 text-gray-900">
          <Clock className="w-5 h-5 text-amber-600" />
          <h2 id="idle-title" className="font-semibold">You will be signed out in {mm}:{ss}</h2>
        </div>
        <p id="idle-desc" className="text-sm text-gray-600">
          No activity in any ARS tab for {Math.round((idleMs - warnMs) / 60000)} minutes.
          Jobs you started keep running on the server either way.
        </p>
        <div className="flex justify-end gap-2">
          <button type="button" onClick={() => { logout(); navigate('/login') }}
                  className="px-3 py-1.5 text-sm rounded-md border border-gray-300 bg-white hover:bg-gray-50">
            Sign out now
          </button>
          <button type="button" onClick={stay} autoFocus
                  className="px-3 py-1.5 text-sm rounded-md bg-primary-600 text-white hover:bg-primary-700">
            Stay signed in
          </button>
        </div>
      </div>
    </div>
  )
}
