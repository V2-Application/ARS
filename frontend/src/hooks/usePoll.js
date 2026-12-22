import { useEffect, useRef } from 'react'

/**
 * Background refresh that goes easy on the server.
 *
 * - Self-scheduling (not setInterval): the next call is planned only after the
 *   previous one finished, so a slow server never piles up requests.
 * - Fast while something runs, slow while idle: `busy()` is read before each
 *   wait, so the page decides from its latest state.
 * - Paused while the tab is hidden; one immediate refresh when it comes back.
 *
 * Usage:
 *   usePoll(loadAll, { busyMs: 10000, idleMs: 30000, busy: () => anyRunning })
 *
 * `fn` and `busy` may change every render; the latest ones are used.
 * Pass `immediate: false` when the page already loads once on mount.
 */
export default function usePoll(fn, { busyMs = 5000, idleMs = 30000, busy = () => false, immediate = true, enabled = true } = {}) {
  const fnRef = useRef(fn)
  const busyRef = useRef(busy)
  fnRef.current = fn
  busyRef.current = busy

  useEffect(() => {
    if (!enabled) return undefined
    let cancelled = false
    let timer = null
    let inFlight = false

    const schedule = () => {
      if (cancelled) return
      let isBusy = false
      try { isBusy = !!busyRef.current() } catch { isBusy = false }
      timer = setTimeout(run, isBusy ? busyMs : idleMs)
    }
    const run = async () => {
      if (cancelled || inFlight) return
      if (document.hidden) { schedule(); return }
      inFlight = true
      try { await fnRef.current() } catch { /* the page shows its own errors */ }
      finally { inFlight = false; schedule() }
    }
    const onVisible = () => {
      if (document.hidden || cancelled) return
      clearTimeout(timer)
      run()
    }

    if (immediate) run(); else schedule()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      cancelled = true
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [busyMs, idleMs, immediate, enabled])
}
