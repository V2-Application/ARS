/**
 * MultiPick — pick several values from a list: a search box, tick boxes, Tick all / shown,
 * Clear. Each option can show the open pending it has (lines · units · stores).
 * Used by Pending Allocation › Generate BDC (SRC RDC, MAJ_CAT) and BDC Hold (MAJ_CAT, division).
 *
 *   options   [{ value, lines?, units?, stores? }]
 *   value     the ticked values (array); onChange(next)
 *   mode / onMode   optional 'IN' (Only these) / 'OUT' (Leave out these) switch
 *   noneText  button text when nothing is ticked (default 'All (n)'); noneMeans = footer word
 *   loading   the options are still coming (button shows '…')
 * A ticked value that is no longer in the options stays listed (marked) so it can be unticked.
 */
import { useState, useEffect, useRef } from 'react'
import { ChevronDown, Search, X } from 'lucide-react'

const n0 = (v) => Math.round(v || 0).toLocaleString('en-IN')
const uniq = (a) => [...new Set(a)]

export default function MultiPick({ id, label, tip, value, onChange, options, disabled, width, alignRight, mode, onMode,
  noneText, noneMeans = 'All', loading = false, goneText = 'nothing to send' }) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const box = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const away = (e) => { if (box.current && !box.current.contains(e.target)) { setOpen(false); setQ('') } }
    const esc = (e) => { if (e.key === 'Escape') { setOpen(false); setQ('') } }
    document.addEventListener('mousedown', away); document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', esc) }
  }, [open])
  const sel = new Set(value)
  const all = [...value.filter(v => !options.some(o => o.value === v)).map(v => ({ value: v, gone: true })), ...options]
  const needle = q.trim().toLowerCase()
  const shown = needle ? all.filter(o => o.value.toLowerCase().includes(needle)) : all
  const shownOn = shown.filter(o => sel.has(o.value)).length
  const toggle = (v) => onChange(sel.has(v) ? value.filter(x => x !== v) : [...value, v])
  const out = mode === 'OUT'
  const list = `${value.slice(0, 3).join(', ')}${value.length > 3 ? ' …' : ''}`
  const text = !value.length ? (loading ? `${noneText ?? 'All'} (…)` : noneText ?? `All (${options.length})`)
    : out ? `Leave out ${value.length}: ${list}`
      : value.length === 1 ? value[0] : `${value.length} picked: ${list}`
  const facts = (o) => {
    if (o.gone) return goneText
    if (o.lines == null) return ''
    if (!o.lines) return 'no open pending'
    return `${n0(o.lines)} lines · ${n0(o.units)} u · ${o.stores} st`
  }
  return (
    <div ref={box} className="relative">
      {label && <label htmlFor={id} className="block text-[9px] font-bold text-gray-500 tracking-wide mb-1" title={tip}>{label}</label>}
      <button id={id} type="button" onClick={() => setOpen(o => !o)} disabled={disabled} title={tip}
        aria-haspopup="listbox" aria-expanded={open}
        className={`flex items-center justify-between gap-2 text-[11px] px-2 py-1 border rounded bg-white disabled:opacity-50 ${!value.length ? 'border-gray-200' : out ? 'border-red-400 text-red-700' : 'border-indigo-400 text-indigo-700'} ${width || ''}`}>
        <span className="truncate font-mono">{text}</span><ChevronDown size={11} className="shrink-0 text-gray-400" />
      </button>
      {open && (
        <div className={`absolute z-30 mt-1 w-[380px] max-w-[90vw] bg-white border border-gray-200 rounded-lg shadow-lg ${alignRight ? 'right-0' : 'left-0'}`}>
          {onMode && (
            <div className="px-2 pt-2 flex items-center gap-1 text-[10px]" role="group" aria-label={`${label}: only these or leave these out`}>
              {[['IN', 'Only these'], ['OUT', 'Leave out these']].map(([m, t]) => (
                <button key={m} type="button" onClick={() => onMode(m)} aria-pressed={(mode || 'IN') === m}
                  title={m === 'IN' ? 'Take only the ticked values' : 'Take everything except the ticked values — for every store'}
                  className={`px-2 py-0.5 rounded-full border font-bold ${(mode || 'IN') === m ? (m === 'OUT' ? 'bg-red-600 border-red-600 text-white' : 'bg-indigo-600 border-indigo-600 text-white') : 'bg-white border-gray-200 text-gray-600'}`}>{t}</button>
              ))}
            </div>
          )}
          <div className="p-2 border-b border-gray-100 flex items-center gap-1.5">
            <Search size={12} className="text-gray-400" />
            <input autoFocus value={q} onChange={e => setQ(e.target.value)} aria-label={`Search ${label || ''}`}
              placeholder={loading ? 'Loading the values…' : `Search ${options.length} value(s)…`} className="flex-1 text-[11px] outline-none" />
            {q && <button type="button" onClick={() => setQ('')} aria-label="Clear the search"><X size={11} className="text-gray-400" /></button>}
          </div>
          <div className="px-2 py-1 flex items-center gap-2 text-[10px] border-b border-gray-100">
            <button type="button" onClick={() => onChange(uniq([...value, ...shown.map(o => o.value)]))}
              disabled={!shown.length || shownOn === shown.length}
              className="font-bold text-indigo-700 disabled:text-gray-300">Tick {needle ? 'shown' : 'all'} ({shown.length})</button>
            <button type="button" onClick={() => onChange(needle ? value.filter(v => !shown.some(o => o.value === v)) : [])}
              disabled={needle ? !shownOn : !value.length}
              className="font-bold text-gray-600 disabled:text-gray-300">Clear{needle ? ' shown' : ''}</button>
            <span className="ml-auto text-gray-400">{value.length ? `${value.length} ${out ? 'left out' : 'picked'}` : `none picked = ${noneMeans}`}</span>
          </div>
          <div className="max-h-[300px] overflow-auto" role="listbox" aria-multiselectable="true" aria-label={label}>
            {shown.map(o => (
              <label key={o.value} className={`flex items-center gap-2 px-2 py-1 cursor-pointer hover:bg-indigo-50 ${sel.has(o.value) ? 'bg-indigo-50/60' : ''}`}>
                <input type="checkbox" checked={sel.has(o.value)} onChange={() => toggle(o.value)} className="accent-indigo-600" />
                <span className="font-mono font-bold flex-1 truncate" title={o.value}>{o.value}</span>
                <span className={`text-[10px] tabular-nums whitespace-nowrap ${!o.gone && o.lines === 0 ? 'text-gray-300' : 'text-gray-500'}`}>{facts(o)}</span>
              </label>
            ))}
            {!shown.length && <div className="p-3 text-center text-gray-400">{loading ? 'Loading…' : q ? `No value matches “${q}”` : 'No values'}</div>}
          </div>
        </div>
      )}
    </div>
  )
}
