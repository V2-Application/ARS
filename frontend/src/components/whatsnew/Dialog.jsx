import { useEffect } from 'react'
import { X } from 'lucide-react'

/** The window of What's New (feature form, share note): Esc or a click outside closes it. */
export default function Dialog({ title, width = 620, onClose, foot, children }) {
  useEffect(() => {
    const esc = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-[80] bg-black/45 flex items-center justify-center p-4" onMouseDown={e => { if (e.target === e.currentTarget) onClose() }}>
      <div role="dialog" aria-modal="true" aria-label={title} className="bg-white rounded-xl border border-gray-200 shadow-xl w-full max-h-[90vh] flex flex-col" style={{ maxWidth: width }}>
        <div className="flex items-center justify-between px-4 py-3 border-b border-gray-200">
          <h2 className="text-sm font-semibold text-gray-900">{title}</h2>
          <button onClick={onClose} aria-label="Close" className="p-1 rounded hover:bg-gray-100"><X size={16} className="text-gray-500" /></button>
        </div>
        <div className="p-4 overflow-auto flex-1 min-h-0">{children}</div>
        <div className="px-4 py-3 border-t border-gray-200 flex items-center justify-end gap-2">{foot}</div>
      </div>
    </div>
  )
}
