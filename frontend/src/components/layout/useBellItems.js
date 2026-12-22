/**
 * The header bell's items (Header.jsx), from every module on the approval engine
 * (GET /approvals/inbox — CONT% Plan today): requests waiting for this user's approval, and
 * what others did to the user's own requests in the last 7 days. Also FA & CONS notices
 * (KIND 'notice'): stock older than day-1, with whether a Calculate is needed (RUN_NEEDED). Read every 60 s (a hidden
 * tab does not ask; it asks once when it is shown again), when the window gets focus, and at once when the bell is
 * opened or a page says something changed (window event 'ars:bell'). The server keeps a user's list for 20 s;
 * only those last two ask it to look again (fresh).
 *
 * Read / cleared items are remembered per user in this browser (localStorage), by the
 * item's stable ID: an approval item comes back if the request moves to another level.
 * A new item waiting for approval shows a toast once.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import toast from 'react-hot-toast'
import { approvalsAPI } from '@/services/api'
import usePoll from '@/hooks/usePoll'

const POLL_MS = 60000
const KEEP = 400                       // ids remembered per list

const load = (key) => {
  try { return new Set(JSON.parse(localStorage.getItem(key) || '[]')) } catch { return new Set() }
}
const save = (key, set) => {
  try { localStorage.setItem(key, JSON.stringify([...set].slice(-KEEP))) } catch { /* private window */ }
}

export default function useBellItems(username, enabled) {
  const [items, setItems] = useState([])
  const [seen, setSeen] = useState(() => load(`ars.bell.seen.${username}`))
  const [cleared, setCleared] = useState(() => load(`ars.bell.cleared.${username}`))
  const toasted = useRef(new Set())

  useEffect(() => {                    // another user signed in: their own lists
    setSeen(load(`ars.bell.seen.${username}`))
    setCleared(load(`ars.bell.cleared.${username}`))
  }, [username])

  const read = useCallback((fresh = false) => {
    if (!enabled || !username) return undefined
    return approvalsAPI.inbox(fresh).then(r => {
      const list = r.data.data || []
      setItems(list)
      const seenNow = load(`ars.bell.seen.${username}`)
      list.filter(x => x.KIND === 'approve' && !seenNow.has(x.ID) && !toasted.current.has(x.ID)).slice(0, 3).forEach(x => {
        toasted.current.add(x.ID)
        toast(x.TITLE, { icon: '🔔', duration: 6000 })
      })
      // FA & CONS stock older than day-1 where a Calculate is needed: one toast per notice
      list.filter(x => x.KIND === 'notice' && x.RUN_NEEDED && !seenNow.has(x.ID) && !toasted.current.has(x.ID)).slice(0, 2).forEach(x => {
        toasted.current.add(x.ID)
        toast(`${x.TITLE} — run needed`, { icon: '⚠️', duration: 8000 })
      })
    }).catch(() => {})
  }, [enabled, username])

  const refresh = useCallback(() => read(true), [read])

  usePoll(read, { busyMs: POLL_MS, idleMs: POLL_MS, immediate: false, enabled })
  useEffect(() => {
    read()
    if (!enabled) return undefined
    const onFocus = () => read()
    window.addEventListener('focus', onFocus)
    window.addEventListener('ars:bell', refresh)
    return () => { window.removeEventListener('focus', onFocus); window.removeEventListener('ars:bell', refresh) }
  }, [read, refresh, enabled])

  const shown = items.filter(x => !cleared.has(x.ID)).map(x => ({
    id: x.ID, kind: x.KIND, title: x.TITLE, message: x.MESSAGE, time: x.AT, link: x.LINK, read: seen.has(x.ID),
    runNeeded: !!x.RUN_NEEDED,
  }))
  const markAllRead = () => {
    const s = new Set([...seen, ...shown.map(x => x.id)])
    setSeen(s); save(`ars.bell.seen.${username}`, s)
  }
  const dismiss = (id) => {
    const c = new Set([...cleared, id])
    setCleared(c); save(`ars.bell.cleared.${username}`, c)
  }
  const clearAll = () => {
    const c = new Set([...cleared, ...shown.map(x => x.id)])
    setCleared(c); save(`ars.bell.cleared.${username}`, c)
  }
  return { items: shown, refresh, markAllRead, dismiss, clearAll }
}
