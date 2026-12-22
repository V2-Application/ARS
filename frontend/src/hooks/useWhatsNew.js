import { useCallback } from 'react'
import { create } from 'zustand'
import useAuthStore from '@/store/authStore'
import useBuildInfo from './useBuildInfo'

// The small "New" mark next to the version, until this user has opened What's New for it. Kept in the browser per user:
// losing it only shows the mark once more.
const keyOf = (user) => `ars.whatsnew.${user || ''}`
const read = (user) => { try { return Number(localStorage.getItem(keyOf(user))) || 0 } catch { return 0 } }
const useSeen = create(() => ({ tick: 0 }))

export default function useWhatsNew() {
  const user = useAuthStore(s => s.user?.username)
  const { release } = useBuildInfo()
  useSeen(s => s.tick)
  const id = release?.features ? release.id || 0 : 0       // a version with nothing to read needs no mark
  const markSeen = useCallback(() => {
    if (!user || id <= read(user)) return
    try { localStorage.setItem(keyOf(user), String(id)) } catch { /* private window: the mark stays */ }
    useSeen.setState(s => ({ tick: s.tick + 1 }))
  }, [user, id])
  return { isNew: !!user && id > read(user), markSeen }
}
