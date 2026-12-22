/**
 * A value with a small table behind it. Hover → the table in a card beside the
 * value, kept inside the window (flips above / scrolls when there is no room).
 * Click → the detail in a modal sized to the window (Esc or outside closes,
 * Maximize for full screen). A detail with `table` shows it there in the shared
 * GhTable with the parent table's settings (`tableProps`: exportPage,
 * prefsPrefix, stickyFirst, wrapHeader, compact …), so the window has the
 * page's search, filters, sort, columns, autofit, totals and CSV — detail
 * windows use the parent table (docs/obsidian/Table Standard.md). The hover
 * card stays a plain read-only preview.
 *
 *   detail = { title, sub, head: [..], rows: [[..]], total: [..], foot, empty,
 *              right: Set of right-aligned column indexes,
 *              mark: { rowIndex: 'bg-… class' },        foot: modal only
 *              table: { id, columns, rows, rowKey, totals, rowClass, csvName, emptyText } }   modal only
 */
import { useState, useRef, useLayoutEffect, useEffect } from 'react'
import { createPortal } from 'react-dom'
import { X, Maximize2, Minimize2 } from 'lucide-react'
import { GhTable } from './GhTable'

const GAP = 6
const EDGE = 8

function DetailTable({ detail, sticky }) {
  const { head = [], rows = [], total, right = new Set(), mark = {} } = detail
  const td = (j) => `px-2 py-1 whitespace-nowrap ${right.has(j) ? 'text-right tabular-nums' : 'text-left'}`
  return (
    <table className="w-full text-xs border-collapse">
      <thead className={sticky ? 'sticky top-0 z-[1]' : ''}>
        <tr className="bg-slate-100 text-gray-600">
          {head.map((h, j) => <th key={j} className={`${td(j)} font-semibold border-b border-gray-200`}>{h}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className={`border-b border-gray-100 ${mark[i] || ''}`}>
            {r.map((x, j) => <td key={j} className={td(j)}>{x}</td>)}
          </tr>
        ))}
        {!rows.length && <tr><td colSpan={head.length || 1} className="px-2 py-3 text-center text-gray-400">{detail.empty || 'Nothing to show'}</td></tr>}
      </tbody>
      {total && (
        <tfoot className={sticky ? 'sticky bottom-0' : ''}>
          <tr className="bg-slate-50 font-semibold border-t border-gray-300">
            {total.map((x, j) => <td key={j} className={td(j)}>{x}</td>)}
          </tr>
        </tfoot>
      )}
    </table>
  )
}

function HoverCard({ detail, rect }) {
  const ref = useRef(null)
  const [pos, setPos] = useState({ left: rect.left, top: rect.bottom + GAP, maxH: 320, ready: false })
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const vw = window.innerWidth
    const vh = window.innerHeight
    const below = vh - rect.bottom - GAP - EDGE
    const above = rect.top - GAP - EDGE
    const h = el.scrollHeight
    // below when it fits (or has more room), else above; scrolls inside past the room
    const down = h <= below || below >= above
    const maxH = Math.max(120, down ? below : above)
    const top = down ? rect.bottom + GAP : Math.max(EDGE, rect.top - GAP - Math.min(h, maxH))
    const left = Math.min(Math.max(EDGE, rect.left), vw - el.offsetWidth - EDGE)
    setPos({ left: Math.max(EDGE, left), top, maxH, ready: true })
  }, [rect])
  return (
    <div ref={ref} style={{ left: pos.left, top: pos.top, maxHeight: pos.maxH, visibility: pos.ready ? 'visible' : 'hidden' }}
      className="fixed z-[1500] pointer-events-none bg-white border border-gray-300 rounded-md shadow-xl overflow-hidden flex flex-col max-w-[min(560px,calc(100vw-16px))]">
      <div className="px-2.5 py-1.5 border-b border-gray-200 bg-slate-50">
        <div className="text-xs font-semibold text-gray-800">{detail.title}</div>
        {detail.sub && <div className="text-[11px] text-gray-500">{detail.sub}</div>}
      </div>
      <div className="overflow-hidden min-h-0">
        <DetailTable detail={detail} />
      </div>
      <div className="px-2.5 py-1 border-t border-gray-200 text-[10px] text-gray-400 flex items-center gap-1">
        <Maximize2 size={10} /> {detail.rows?.length ? `${detail.rows.length} row${detail.rows.length > 1 ? 's' : ''} · ` : ''}click for the full view
      </div>
    </div>
  )
}

const MAX_KEY = 'detailHover.max'   // full screen or window, kept for the next detail

// access: export-open — the window's GhTable shows CSV only on can(tableProps.exportPage, 'EXPORT')

export function DetailModal({ detail, onClose, tableProps }) {
  const downOutside = useRef(false)
  const [max, setMax] = useState(() => { try { return localStorage.getItem(MAX_KEY) === '1' } catch { return false } })
  useEffect(() => { try { localStorage.setItem(MAX_KEY, max ? '1' : '0') } catch { /* private window */ } }, [max])
  useEffect(() => {
    // Esc closes this window only: caught on document in the capture phase — after a GhTable
    // layer inside it (window capture) and before a window it was opened from (window bubble)
    const k = (e) => { if (e.key === 'Escape') { e.stopImmediatePropagation(); onClose() } }
    document.addEventListener('keydown', k, true)
    return () => document.removeEventListener('keydown', k, true)
  }, [onClose])
  const t = detail.table
  // clicks stop here: React bubbles portal events to the cell that opened it
  return createPortal(
    <div className={`fixed inset-0 z-[1400] bg-black/30 flex items-center justify-center cursor-default ${max ? 'p-2' : 'p-4'}`}
      onMouseDown={e => { downOutside.current = e.target === e.currentTarget }}
      onClick={e => { e.stopPropagation(); if (downOutside.current && e.target === e.currentTarget) onClose() }}>
      <div className={`bg-white rounded-lg shadow-2xl w-full flex flex-col ${max ? 'h-full' : `${t ? 'max-w-5xl' : 'max-w-3xl'} max-h-[calc(100vh-32px)]`}`}>
        <div className="flex items-start gap-2 px-4 py-3 border-b border-gray-100">
          <div>
            <div className="font-semibold text-gray-800 text-sm">{detail.title}</div>
            {detail.sub && <div className="text-xs text-gray-500 mt-0.5">{detail.sub}</div>}
          </div>
          <button onClick={() => setMax(m => !m)} className="ml-auto p-1 rounded hover:bg-gray-100" title={max ? 'Back to a window' : 'Full screen'}>
            {max ? <Minimize2 size={14} className="text-gray-500" /> : <Maximize2 size={14} className="text-gray-500" />}
          </button>
          <button onClick={onClose} className="p-1 rounded hover:bg-gray-100" title="Close (Esc)"><X size={15} className="text-gray-500" /></button>
        </div>
        {t ? (
          <div className="p-3 min-h-0 flex-1 overflow-auto">
            <GhTable {...tableProps} id={t.id} rows={t.rows} columns={t.columns} rowKey={t.rowKey} totals={t.totals}
              rowClass={t.rowClass} csvName={t.csvName} emptyText={t.emptyText || detail.empty}
              maxHeight={max ? 'calc(100vh - 170px)' : '60vh'} />
          </div>
        ) : (
          <div className="overflow-auto min-h-0 flex-1">
            <DetailTable detail={detail} sticky />
          </div>
        )}
        {detail.foot && <div className="px-4 py-2 border-t border-gray-100 text-[11px] text-gray-500">{detail.foot}</div>}
      </div>
    </div>,
    document.body,
  )
}

export default function DetailHover({ detail, children, className = '', tableProps }) {
  const [rect, setRect] = useState(null)
  const [open, setOpen] = useState(false)
  const timer = useRef(null)
  useEffect(() => () => clearTimeout(timer.current), [])
  if (!detail) return <span className={className}>{children}</span>
  const enter = (e) => {
    const r = e.currentTarget.getBoundingClientRect()
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setRect(r), 120)
  }
  const leave = () => { clearTimeout(timer.current); setRect(null) }
  return (
    <span className={`cursor-pointer ${className}`} onMouseEnter={enter} onMouseLeave={leave}
      onClick={e => { e.stopPropagation(); leave(); setOpen(true) }}>
      {children}
      {rect && !open && createPortal(<HoverCard detail={detail} rect={rect} />, document.body)}
      {open && <DetailModal detail={detail} tableProps={tableProps} onClose={() => { setOpen(false); leave() }} />}
    </span>
  )
}
