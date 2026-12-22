/**
 * FA & CONS shared screen parts (2026-12-01 review follow-up: every page drew its own window, header and button
 * group, each a little different). One place for:
 *  - FcModal   — the window: dark overlay, title bar with ✕, Esc / click outside closes (not while `busy`),
 *                body scrolls inside, optional footer.
 *  - FcHeader  — the page title "FA & CONS · <page>" + data scope note + one-line description + right-hand slot.
 *  - Segmented — a row of joined buttons (stream FA / CONS, UPC / Old / All, tabs), optional icon and count.
 *  - LoadError — the note a page shows when a background read failed (it used to fail silently and leave
 *                an empty or wrong-looking table), with Try again.
 */
import { useEffect } from 'react'
import { X, AlertTriangle } from 'lucide-react'
import ScopeNote from '@/components/rls/ScopeNote'

export function FcModal({ title, onClose, children, width = 520, footer, busy = false, bodyClass = 'p-4 space-y-3 text-xs' }) {
  const close = () => { if (!busy) onClose?.() }
  useEffect(() => {
    const k = e => { if (e.key === 'Escape' && !busy) onClose?.() }
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [busy, onClose])
  return (
    <div className="fixed inset-0 z-[80] bg-black/40 flex items-center justify-center p-4" onMouseDown={close}>
      <div role="dialog" aria-modal="true" className="bg-white rounded-xl shadow-2xl max-h-[90vh] flex flex-col overflow-hidden"
        style={{ width, maxWidth: '96vw' }} onMouseDown={e => e.stopPropagation()}>
        <div className="flex items-center justify-between gap-3 px-4 py-2.5 border-b shrink-0">
          <div className="font-semibold text-sm text-gray-900 min-w-0">{title}</div>
          <button type="button" onClick={close} disabled={busy} aria-label="Close" className="p-1 rounded hover:bg-gray-100 disabled:opacity-40"><X size={16} /></button>
        </div>
        <div className={`flex-1 min-h-0 overflow-auto ${bodyClass}`}>{children}</div>
        {footer && <div className="px-4 py-2.5 border-t shrink-0">{footer}</div>}
      </div>
    </div>
  )
}

export function FcHeader({ title, scope = true, children, right }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="flex-1 min-w-0">
        <h1 className="page-title">FA &amp; CONS · {title}{scope && <> <ScopeNote className="ml-2 align-middle" /></>}</h1>
        {children && <p className="text-[11px] text-gray-500 mt-0.5 max-w-4xl">{children}</p>}
      </div>
      {right && <div className="flex flex-wrap items-center gap-2 shrink-0">{right}</div>}
    </div>
  )
}

const ON = { primary: 'bg-primary-600 text-white', dark: 'bg-gray-800 text-white', indigo: 'bg-indigo-600 text-white' }

// options: [{ key, label, icon?, count?, title? }] — count null / undefined = no count shown
export function Segmented({ options, value, onChange, tone = 'primary', title, big = false, className = '' }) {
  return (
    <div role="group" title={title} className={`inline-flex rounded-lg border border-gray-300 overflow-hidden shadow-sm ${className}`}>
      {options.map(o => {
        const on = value === o.key
        return (
          <button key={o.key} type="button" aria-pressed={on} title={o.title} onClick={() => onChange(o.key)}
            className={`flex items-center gap-1.5 ${big ? 'px-3 py-1.5' : 'px-2.5 py-1'} text-[11px] font-semibold transition-colors ${on ? ON[tone] : 'bg-white text-gray-600 hover:bg-gray-50'}`}>
            {o.icon && <o.icon size={13} />}{o.label}
            {o.count != null && <span className="font-normal opacity-70">{Number(o.count).toLocaleString('en-IN')}</span>}
          </button>
        )
      })}
    </div>
  )
}

export const errText = e => {
  const d = e?.response?.data?.detail
  return typeof d === 'string' ? d : d?.message || e?.message || ''
}

// what = the thing that failed ("Live SLOC stock"); why = the server's message when it gave one
export function LoadError({ what, why, onRetry, className = '' }) {
  return (
    <div role="status" className={`flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-md px-2.5 py-1 ${className}`}>
      <AlertTriangle size={12} className="text-amber-600 shrink-0" />
      <span><b>{what}</b> could not be loaded{why ? ` — ${why}` : ''}.</span>
      {onRetry && <button type="button" onClick={onRetry} className="font-semibold text-primary-700 hover:underline">Try again</button>}
    </div>
  )
}
