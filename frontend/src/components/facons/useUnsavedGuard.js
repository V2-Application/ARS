/**
 * Unsaved edits on a page (2026-12-01 review follow-up: SLOC Settings and Store Master dropped their edits without a word
 * on a stream switch, Refresh, an upload or leaving the page).
 *
 *   const askDiscard = useUnsavedGuard(dirtyCount, 'change')
 *   if (!await askDiscard()) return          // before anything that reloads the page's rows
 *
 * While count > 0: closing or reloading the tab asks (the browser's own question), and an in-app link — the menu or any
 * link on the page — asks in our dialog first; Discard follows the link. askDiscard() resolves true at once when nothing
 * is unsaved. The app runs on <BrowserRouter> (no data router, so no useBlocker): links are caught on the document,
 * before React Router sees the click.
 */
import { useCallback, useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { confirmDialog } from '@/components/ui/ConfirmDialog'

export default function useUnsavedGuard(count, what = 'change') {
  const navigate = useNavigate()
  const n = useRef(count)
  n.current = count
  const dirty = count > 0

  const askDiscard = useCallback(async () => {
    const k = n.current
    if (!k) return true
    return confirmDialog({
      tone: 'warn', title: `Discard ${k} unsaved ${what}${k === 1 ? '' : 's'}?`,
      body: 'They are only on this page until you press Save. Discard drops them; Keep editing stays here.',
      confirmLabel: 'Discard', cancelLabel: 'Keep editing',
    })
  }, [what])

  useEffect(() => {
    if (!dirty) return undefined
    const onUnload = e => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', onUnload)
    return () => window.removeEventListener('beforeunload', onUnload)
  }, [dirty])

  useEffect(() => {
    if (!dirty) return undefined
    const onClick = async e => {
      if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
      const a = e.target?.closest?.('a[href]')
      if (!a || (a.target && a.target !== '_self') || a.hasAttribute('download')) return
      const url = new URL(a.href, window.location.href)
      if (url.origin !== window.location.origin) return
      if (url.pathname === window.location.pathname && url.search === window.location.search) return
      e.preventDefault()
      e.stopPropagation()
      if (await askDiscard()) {
        n.current = 0
        navigate(url.pathname + url.search + url.hash)
      }
    }
    document.addEventListener('click', onClick, true)
    return () => document.removeEventListener('click', onClick, true)
  }, [dirty, askDiscard, navigate])

  return askDiscard
}
