// GAP Report parts: the scope filter helpers and the sortable, filterable drill table.
import { useState, useEffect, useMemo, useRef } from 'react'
import { createPortal } from 'react-dom'
import { passRange, RangeOp } from '@/components/facons/ColumnFilter'

const fmt = (n) => (n == null || isNaN(n)) ? '-' : Number(n).toLocaleString('en-IN', { maximumFractionDigits: 0 })

export const EMPTY_SCOPE = { date:'', sid:'', mc:[], werks:[], rdc:[], hub:[], status:[], div:[], ssn:[] }

export function scopeParams(scope) {
  const out = {}
  if (scope.date)         out.date    = scope.date
  if (scope.sid)          out.sid     = scope.sid
  if (scope.mc?.length)   out.mc      = scope.mc.join(',')
  if (scope.werks?.length) out.werks  = scope.werks.join(',')
  if (scope.rdc?.length)  out.rdc     = scope.rdc.join(',')
  if (scope.hub?.length)  out.hub     = scope.hub.join(',')
  if (scope.status?.length) out.status = scope.status.join(',')
  if (scope.div?.length)  out.div     = scope.div.join(',')
  if (scope.ssn?.length)  out.ssn     = scope.ssn.join(',')
  return out
}

// Stringify scope into a stable dep value for React.useEffect
export function scopeKey(scope) {
  return JSON.stringify(scopeParams(scope))
}

/* ────────────────────────────────────────────────────────────────────────
   ColumnFilter — portal-rendered dropdown, anchored beneath its column header.
   Renders into document.body so it isn't clipped by the table's overflow.
   For "number" columns: min/max inputs.
   For "text" columns:   contains text input + multi-select of distinct values.
─────────────────────────────────────────────────────────────────────── */
function ColumnFilter({ open, onClose, anchorEl, dataType, distinct, current, onChange }) {
  const ref = useRef()
  const [pos, setPos] = useState({ top: 0, left: 0 })

  // Position below the anchor element, right-aligned, kept in viewport
  useEffect(() => {
    if (!open || !anchorEl) return
    const recompute = () => {
      const rect = anchorEl.getBoundingClientRect()
      const popW = 240
      const top  = rect.bottom + 4
      let left   = rect.right - popW
      if (left < 8) left = Math.max(8, rect.left)
      if (left + popW > window.innerWidth - 8) left = window.innerWidth - popW - 8
      setPos({ top, left })
    }
    recompute()
    window.addEventListener('scroll', recompute, true)
    window.addEventListener('resize', recompute)
    return () => {
      window.removeEventListener('scroll', recompute, true)
      window.removeEventListener('resize', recompute)
    }
  }, [open, anchorEl])

  useEffect(() => {
    if (!open) return
    const h = (e) => {
      if (ref.current && !ref.current.contains(e.target) &&
          anchorEl && !anchorEl.contains(e.target)) onClose()
    }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [open, onClose, anchorEl])

  if (!open) return null
  const v = current || {}
  const node = (
    <div ref={ref}
         style={{ position: 'fixed', top: pos.top, left: pos.left, width: 240, zIndex: 9999 }}
         className="bg-white border border-gray-200 rounded-md shadow-xl p-2 text-left">
      {dataType === 'number' ? (
        <div className="space-y-1.5">
          <div className="text-[10px] uppercase tracking-wider text-gray-500">Numeric filter</div>
          {/* < ≤ > ≥ (Table Standard 5.5): pick the comparison, then the figure */}
          <div className="flex items-center gap-1">
            <RangeOp side="min" value={v.minOp} onChange={op => onChange({ ...v, minOp: op })}
                     className="text-xs font-semibold text-indigo-700 border border-gray-200 rounded px-0.5 py-1 bg-white shrink-0" />
            <input type="number" placeholder="from" value={v.min ?? ''}
                   onChange={e => onChange({ ...v, min: e.target.value === '' ? undefined : Number(e.target.value) })}
                   className="w-full min-w-0 text-xs border border-gray-200 rounded px-1.5 py-1" />
            <RangeOp side="max" value={v.maxOp} onChange={op => onChange({ ...v, maxOp: op })}
                     className="text-xs font-semibold text-indigo-700 border border-gray-200 rounded px-0.5 py-1 bg-white shrink-0" />
            <input type="number" placeholder="to" value={v.max ?? ''}
                   onChange={e => onChange({ ...v, max: e.target.value === '' ? undefined : Number(e.target.value) })}
                   className="w-full min-w-0 text-xs border border-gray-200 rounded px-1.5 py-1" />
          </div>
          <button onClick={() => onChange({})}
                  className="w-full text-[11px] text-rose-600 hover:text-rose-700 py-0.5">clear</button>
        </div>
      ) : (
        <div className="space-y-1.5">
          <div className="text-[10px] uppercase tracking-wider text-gray-500">Contains</div>
          <input type="text" placeholder="search…" value={v.contains ?? ''}
                 onChange={e => onChange({ ...v, contains: e.target.value || undefined })}
                 className="w-full text-xs border border-gray-200 rounded px-1.5 py-1" autoFocus />
          {distinct && distinct.length > 0 && distinct.length <= 50 && (
            <div className="max-h-48 overflow-y-auto border-t border-gray-100 pt-1.5">
              <div className="text-[10px] uppercase tracking-wider text-gray-500 mb-0.5">Pick values</div>
              {distinct.map(d => {
                const sel = (v.in || []).includes(d)
                return (
                  <label key={d} className="flex items-center gap-1 px-1 py-0.5 text-xs hover:bg-gray-50 cursor-pointer rounded">
                    <input type="checkbox" checked={sel} onChange={() => {
                      const next = sel ? (v.in || []).filter(x => x !== d) : [ ...(v.in || []), d ]
                      onChange({ ...v, in: next.length ? next : undefined })
                    }} />
                    <span className="truncate" title={String(d)}>{String(d)}</span>
                  </label>
                )
              })}
            </div>
          )}
          <button onClick={() => onChange({})}
                  className="w-full text-[11px] text-rose-600 hover:text-rose-700 py-0.5">clear</button>
        </div>
      )}
    </div>
  )
  return createPortal(node, document.body)
}

/* useSortableFilteredRows — hook that wraps a rows[] + columns[] with sort
   state + per-column filter state. Returns the projected rows.
   Column shape: { k, l, align?, fmt?, render?, warn?, type? }  (type defaults to text)
─────────────────────────────────────────────────────────────────────── */
function useSortableFilteredRows(rows, columns) {
  const [sort,    setSort]    = useState({ key: null, dir: 'desc' })
  const [filters, setFilters] = useState({})    // { col_key: {contains?, in?, min?, max?} }

  const toggleSort = (key) => {
    setSort(s => s.key !== key ? { key, dir: 'desc' } : { key, dir: s.dir === 'desc' ? 'asc' : 'desc' })
  }
  const setColFilter = (key, val) => setFilters(f => {
    const next = { ...f }
    if (!val || (val.contains == null && (val.in == null || val.in.length === 0) && val.min == null && val.max == null && !val.minOp && !val.maxOp)) {
      delete next[key]
    } else next[key] = val
    return next
  })
  const colType = (col) => col.type || (col.align === 'right' || col.fmt ? 'number' : 'text')
  const valFor = (row, col) => {
    if (col.sortValue) return col.sortValue(row)
    return row[col.k]
  }

  const distinctByCol = useMemo(() => {
    const out = {}
    columns.forEach(c => {
      if (colType(c) !== 'text') return
      const set = new Set()
      rows.forEach(r => {
        const v = valFor(r, c)
        if (v != null && v !== '') set.add(String(v))
      })
      out[c.k] = [...set].sort().slice(0, 200)
    })
    return out
  }, [rows, columns])

  const filtered = useMemo(() => {
    if (!Object.keys(filters).length) return rows
    return rows.filter(r => {
      for (const c of columns) {
        const f = filters[c.k]
        if (!f) continue
        const v = valFor(r, c)
        if (colType(c) === 'number') {
          if (!passRange(f, Number(v) || 0)) return false
        } else {
          if (f.contains && !String(v ?? '').toLowerCase().includes(String(f.contains).toLowerCase())) return false
          if (f.in && f.in.length && !f.in.includes(String(v ?? ''))) return false
        }
      }
      return true
    })
  }, [rows, columns, filters])

  const sorted = useMemo(() => {
    if (!sort.key) return filtered
    const col = columns.find(c => c.k === sort.key)
    if (!col) return filtered
    const isNum = colType(col) === 'number'
    const dir   = sort.dir === 'asc' ? 1 : -1
    return [...filtered].sort((a, b) => {
      const av = valFor(a, col)
      const bv = valFor(b, col)
      if (av == null && bv == null) return 0
      if (av == null) return 1
      if (bv == null) return -1
      if (isNum) return (Number(av) - Number(bv)) * dir
      return String(av).localeCompare(String(bv)) * dir
    })
  }, [filtered, sort, columns])

  return { rows: sorted, sort, toggleSort, filters, setColFilter, distinctByCol }
}

/* Flat drill table — sortable + per-column filterable */
export function FlatDrillTable({ rows, columns, onRowClick, emptyText }) {
  const { rows: viewRows, sort, toggleSort, filters, setColFilter, distinctByCol } =
    useSortableFilteredRows(rows, columns)
  const [openFilterCol, setOpenFilterCol] = useState(null)
  const [openAnchor,    setOpenAnchor]    = useState(null)
  const openFilter = (k, el) => { setOpenFilterCol(k); setOpenAnchor(el) }
  const closeFilter = () => { setOpenFilterCol(null); setOpenAnchor(null) }

  return (
    <div className="border border-gray-200 rounded-lg bg-white overflow-auto" style={{ maxHeight: 'calc(100vh - 380px)' }}>
      <table className="w-full text-sm">
        <thead className="bg-gray-50 sticky top-0 z-10">
          <tr>{columns.map(c => {
            const isActive = sort.key === c.k
            const fk = filters[c.k]   // a comparison picked with no figure yet filters nothing
            const hasFilter = !!fk && (fk.contains != null || fk.in?.length > 0 || fk.min != null || fk.max != null)
            const dataType = c.type || (c.align === 'right' || c.fmt ? 'number' : 'text')
            return (
              <th key={c.k} className={`px-3 py-2 text-[10px] uppercase tracking-wider text-gray-500 ${c.align === 'right' ? 'text-right' : 'text-left'} relative select-none`}>
                <div className={`inline-flex items-center gap-1 ${c.align === 'right' ? 'flex-row-reverse' : ''}`}>
                  <button onClick={() => toggleSort(c.k)}
                          className="inline-flex items-center gap-0.5 hover:text-gray-900">
                    <span>{c.l}</span>
                    <span className="text-[9px] text-gray-400">
                      {isActive ? (sort.dir === 'asc' ? '▲' : '▼') : '↕'}
                    </span>
                  </button>
                  <button onClick={(e) => {
                            e.stopPropagation()
                            if (openFilterCol === c.k) closeFilter()
                            else openFilter(c.k, e.currentTarget)
                          }}
                          className={`text-[10px] ${hasFilter ? 'text-indigo-600' : 'text-gray-300 hover:text-gray-600'}`}
                          title="Filter">⏷</button>
                </div>
              </th>
            )
          })}</tr>
        </thead>
        <tbody>
          {viewRows.length === 0 && <tr><td colSpan={columns.length} className="text-center text-xs text-gray-400 py-6">{emptyText || 'no rows'}</td></tr>}
          {viewRows.map((r, i) => (
            <tr key={i} onClick={() => onRowClick && onRowClick(r)}
                className={`border-t border-gray-100 ${onRowClick ? 'hover:bg-indigo-50 cursor-pointer' : ''}`}>
              {columns.map(c => {
                const v = r[c.k]
                const isWarn = c.warn && Number(v) > 0
                return (
                  <td key={c.k} className={`px-3 py-1.5 ${c.align === 'right' ? 'text-right font-mono' : ''} ${c.cls || ''} ${isWarn ? 'text-amber-700 font-semibold' : ''}`}>
                    {c.render ? c.render(r) : (c.fmt ? fmt(v) : (v ?? '—'))}
                  </td>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {/* Portal-rendered filter dropdown — anchored to the active header */}
      {openFilterCol && (() => {
        const c = columns.find(x => x.k === openFilterCol)
        if (!c) return null
        const dataType = c.type || (c.align === 'right' || c.fmt ? 'number' : 'text')
        return (
          <ColumnFilter open={true}
                        onClose={closeFilter}
                        anchorEl={openAnchor}
                        dataType={dataType}
                        distinct={distinctByCol[openFilterCol]}
                        current={filters[openFilterCol]}
                        onChange={(v) => setColFilter(openFilterCol, v)} />
        )
      })()}
    </div>
  )
}
