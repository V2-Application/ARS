import { useMemo } from 'react'
import { Search, X, Check } from 'lucide-react'
import { C } from '@/theme/colors'

// Shared faceted column filter for the FA & CONS tables.
//   filter shape: { sel: string[], q: string, mode: 'in' | 'out' }
//     • sel  = ticked distinct values (exact match)  → drives the filter when non-empty
//     • q    = free text; when nothing is ticked it acts as a comma-separated OR
//              "contains" filter; it also filters the value checklist (find-as-you-type)
//     • mode = 'in' (keep matches) | 'out' (exclude matches)
//   extended (GhTable, Table Standard): + min / max (a range on figures) with their comparison
//     minOp '>=' (default) | '>' and maxOp '<=' (default) | '<' (Table Standard 5.5),
//     blank = 'any' | 'blank' | 'notblank'; both apply before sel / q

// ── number range with < ≤ > ≥ (Table Standard 5.5, rule for every number filter) ──
// { min, minOp, max, maxOp }: minOp '>' = above min (not equal), else at least min;
// maxOp '<' = below max (not equal), else at most max. A missing op is the inclusive one, so
// filters saved before the choice existed keep working. Every number filter uses these.
export const MIN_OPS = [['>=', '≥'], ['>', '>']]
export const MAX_OPS = [['<=', '≤'], ['<', '<']]
export function passRange(f, n) {
  if (!f) return true
  if (f.min != null && (f.minOp === '>' ? !(n > f.min) : n < f.min)) return false
  if (f.max != null && (f.maxOp === '<' ? !(n < f.max) : n > f.max)) return false
  return true
}
// the range as words for a chip: "< 50", "≥ 10", "> 0", "10 – 50", "> 10 and ≤ 50", "= 0"
export function rangeText(f) {
  if (!f || (f.min == null && f.max == null)) return ''
  const strictLo = f.minOp === '>' || (f.min > 0 && f.min < 0.001)   // the old "> 0" button stored 0.000001
  const lo = f.min == null ? '' : strictLo ? `> ${f.min > 0 && f.min < 0.001 ? 0 : f.min}` : `≥ ${f.min}`
  const hi = f.max == null ? '' : f.maxOp === '<' ? `< ${f.max}` : `≤ ${f.max}`
  if (lo && hi) {
    if (!strictLo && f.maxOp !== '<') return f.min === f.max ? `= ${f.min}` : `${f.min} – ${f.max}`
    return `${lo} and ${hi}`
  }
  return lo || hi
}
// a cell's figure for the range: numbers as they are; shown text such as "45%", "1,23,456" or
// "₹ 499" read as the number (a table that filters on its shown text still gets a range)
export function toNum(v) {
  if (typeof v === 'number') return v
  if (v == null) return NaN
  const t = String(v).replace(/[,%₹\s]/g, '')
  return t === '' ? NaN : Number(t)
}
// the ≥ / > (side 'min') or ≤ / < (side 'max') picker in front of a range box
export function RangeOp({ side, value, onChange, className, style }) {
  const ops = side === 'min' ? MIN_OPS : MAX_OPS
  const strict = side === 'min' ? '>' : '<'
  return (
    <select value={value === strict ? strict : ops[0][0]} onChange={e => onChange(e.target.value === strict ? strict : undefined)}
      aria-label={side === 'min' ? 'From: at least (≥) or above (>)' : 'To: at most (≤) or below (<)'}
      title={side === 'min' ? '≥ at least the figure (it counts) · > above it (it does not count)' : '≤ at most the figure (it counts) · < below it (it does not count)'}
      className={className} style={style}>
      {ops.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
    </select>
  )
}

export function passColumn(f, rawVal) {
  if (!f) return true
  const blank = rawVal == null || rawVal === ''
  if (f.blank === 'blank' && !blank) return false
  if (f.blank === 'notblank' && blank) return false
  if (f.min != null || f.max != null) {
    const n = toNum(rawVal)
    if (blank || !Number.isFinite(n)) return false
    if (!passRange(f, n)) return false
  }
  const sel = f.sel || []
  const q = (f.q || '').trim().toLowerCase()
  const val = rawVal == null ? '' : String(rawVal)
  let match
  if (sel.length) match = sel.includes(val)
  else if (q) {
    const toks = q.split(',').map(t => t.trim()).filter(Boolean)
    match = toks.length ? toks.some(t => val.toLowerCase().includes(t)) : true
  } else return true
  return f.mode === 'out' ? !match : match
}

export function filterActive(f) {
  return !!(f && ((f.sel && f.sel.length) || (f.q && f.q.trim()) || f.min != null || f.max != null || (f.blank && f.blank !== 'any')))
}

// Global search across an array of a row's cell values — comma = OR.
export function matchGlobal(gq, vals) {
  const toks = (gq || '').toLowerCase().split(',').map(t => t.trim()).filter(Boolean)
  if (!toks.length) return true
  return vals.some(v => {
    const s = String(v ?? '').toLowerCase()
    return toks.some(t => s.includes(t))
  })
}

// Cascading filters (Table Standard 5.7, rule for every ARS table): the values a column's
// filter offers are the ones in the rows that pass EVERY OTHER column's filter and the
// search — as in Excel. Its own filter is left out, so its choice can still change; a value
// it has ticked that the other filters have taken away stays in the list (count 0) so it can
// be unticked. → { values (sorted), counts: Map(value → rows), narrowed: other filters / search on }
// A page's popup: <ColumnFilterPopover values={v.values} counts={v.counts} narrowed={v.narrowed} …/>
// with v = cascadeValues(rows after the page's own filters, columns, colq, key, cellVal, search).
//   rows, columns: the table's; filters: { key: filter }; key: the column asked about;
//   valOf(col, row): the value a column filters on; search: the search box text
const _coll = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' })
export function cascadeValues(rows, columns, filters, key, valOf, search) {
  const col = columns.find(c => c.key === key)
  const counts = new Map()
  if (!col) return { values: [], counts }
  const others = columns.filter(c => c.key !== key && filterActive(filters?.[c.key]))
  const q = (search || '').trim()
  for (const r of rows || []) {
    if (others.length && !others.every(c => passColumn(filters[c.key], valOf(c, r)))) continue
    if (q && !matchGlobal(q, columns.map(c => valOf(c, r)))) continue
    const v = valOf(col, r)
    const s = v == null ? '' : String(v)
    counts.set(s, (counts.get(s) || 0) + 1)
  }
  for (const s of filters?.[key]?.sel || []) if (!counts.has(s)) counts.set(s, 0)
  return { values: [...counts.keys()].sort((a, b) => _coll.compare(a, b)), counts, narrowed: others.length > 0 || !!q }
}

// A page filter's choices with counts (cascading): how many rows each choice would show,
// over the rows every OTHER filter leaves. rows: those rows; keyOf(row) → the choice the row
// belongs to, or a list of choices; → Map(choice → rows)
export function countChoices(rows, keyOf) {
  const m = new Map()
  for (const r of rows || []) {
    const k = keyOf(r)
    for (const x of Array.isArray(k) ? k : [k]) m.set(x, (m.get(x) || 0) + 1)
  }
  return m
}

// Client-side CSV export of the currently-shown rows. `valueFn(col,row)` returns the
// plain cell value; defaults to a formatted/raw read. Opens in Excel (UTF-8 BOM).
// access: export-open — helper; each page's CSV button checks can(page, 'EXPORT')
export function exportCsv(filename, columns, rows, valueFn) {
  const val = valueFn || ((c, r) => (c.fmt ? c.fmt(r[c.key]) : r[c.key]))
  const esc = v => {
    const s = v == null ? '' : String(v)
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s
  }
  const header = columns.map(c => esc(c.label)).join(',')
  const body = rows.map(r => columns.map(c => esc(val(c, r))).join(',')).join('\n')
  const blob = new Blob(['﻿' + header + '\n' + body], { type: 'text/csv;charset=utf-8' })
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = filename.endsWith('.csv') ? filename : filename + '.csv'
  document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(a.href)
}

const MAX_SHOWN = 500

// numeric: a figure column — the range first (≥ / > from, ≤ / < to: RangeOp), then the value list; extended: blank / not blank;
// counts (Map value → rows, from cascadeValues): shown beside each value, and the list is then
// the values left by the other filters (a note says so when other filters are on: narrowed)
export default function ColumnFilterPopover({ label, values, value, onChange, onClose, pos, numeric, extended, counts, narrowed, note }) {
  const f = value || { sel: [], q: '', mode: 'in' }
  const sel = f.sel || []
  const q = f.q || ''
  const setRange = (k, raw) => onChange({ ...f, sel, q, mode: f.mode || 'in', [k]: raw === '' || raw == null ? null : Number(raw) })

  const shown = useMemo(() => {
    const s = q.trim().toLowerCase()
    const base = values || []
    const list = s ? base.filter(v => String(v).toLowerCase().includes(s)) : base
    return list
  }, [values, q])
  const shownCapped = shown.slice(0, MAX_SHOWN)

  const setF = (patch) => onChange({ ...f, sel, q, mode: f.mode || 'in', ...patch })
  const toggle = (v) => setF({ sel: sel.includes(v) ? sel.filter(x => x !== v) : [...sel, v] })
  const selectAllShown = () => setF({ sel: [...new Set([...sel, ...shown])] })
  const clearSel = () => setF({ sel: [] })

  const btn = (on) => ({
    flex: 1, fontSize: 10, fontWeight: 700, padding: '4px 6px', cursor: 'pointer', borderRadius: 5,
    border: `1px solid ${on ? C.primary : C.inputBd}`, background: on ? C.primaryLt : C.card, color: on ? C.primary : C.textMuted,
  })
  const numStyle = { width: '100%', minWidth: 0, fontSize: 12, padding: '4px 5px', border: `1px solid ${C.inputBd}`, borderRadius: 5, background: C.inputBg, color: C.text, boxSizing: 'border-box' }
  const opStyle = { fontSize: 12, fontWeight: 700, padding: '3px 1px', border: `1px solid ${C.inputBd}`, borderRadius: 5, background: C.card, color: C.primary, cursor: 'pointer', flexShrink: 0 }

  return (
    <>
      <div onClick={onClose} style={{ position: 'fixed', inset: 0, zIndex: 65 }} />
      <div style={{ position: 'fixed', left: Math.min(pos.x, window.innerWidth - 270), top: Math.min(pos.y + 4, window.innerHeight - 360),
        zIndex: 66, width: 258, background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 8, boxShadow: '0 10px 30px rgba(0,0,0,.16)', padding: 10 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
          <span style={{ fontSize: 11, fontWeight: 700, color: C.textSub }}>Filter · {label}</span>
          <button onClick={onClose} style={{ background: 'none', border: 'none', cursor: 'pointer' }}><X size={13} color={C.textMuted} /></button>
        </div>

        {numeric && (
          <div style={{ marginBottom: 8 }}>
            {/* < ≤ > ≥ (Table Standard 5.5): pick the comparison, then the figure; leave a side empty for one-sided */}
            <div style={{ display: 'flex', gap: 3, alignItems: 'center' }}>
              <RangeOp side="min" value={f.minOp} onChange={op => setF({ minOp: op })} style={opStyle} />
              <input type="number" value={f.min ?? ''} onChange={e => setRange('min', e.target.value)} placeholder="from" aria-label="From"
                style={numStyle} />
              <RangeOp side="max" value={f.maxOp} onChange={op => setF({ maxOp: op })} style={opStyle} />
              <input type="number" value={f.max ?? ''} onChange={e => setRange('max', e.target.value)} placeholder="to" aria-label="To"
                style={numStyle} />
            </div>
            <div style={{ display: 'flex', gap: 4, marginTop: 4 }}>
              <button onClick={() => setF({ min: 0, max: 0, minOp: undefined, maxOp: undefined })} style={btn(f.min === 0 && f.max === 0 && !f.minOp && !f.maxOp)}>= 0</button>
              <button onClick={() => setF({ min: 0, minOp: '>', max: null, maxOp: undefined })}
                style={btn(f.max == null && ((f.min === 0 && f.minOp === '>') || (f.min > 0 && f.min < 0.001)))}>&gt; 0</button>
              <button onClick={() => setF({ min: null, max: 0, minOp: undefined, maxOp: '<' })} style={btn(f.min == null && f.max === 0 && f.maxOp === '<')}>&lt; 0</button>
              <button onClick={() => setF({ min: null, max: null, minOp: undefined, maxOp: undefined })} style={btn(false)}>Any</button>
            </div>
          </div>
        )}
        {extended && (
          <div style={{ display: 'flex', gap: 4, marginBottom: 6 }}>
            {[['any', 'Any'], ['blank', 'Blank only'], ['notblank', 'Not blank']].map(([m, lbl]) => (
              <button key={m} onClick={() => setF({ blank: m })} style={btn((f.blank || 'any') === m)}>{lbl}</button>
            ))}
          </div>
        )}

        <div style={{ display: 'flex', gap: 4, marginBottom: 6 }}>
          {[['in', '= includes'], ['out', '≠ excludes']].map(([m, lbl]) => (
            <button key={m} onClick={() => setF({ mode: m })} style={btn((f.mode || 'in') === m)}>{lbl}</button>
          ))}
        </div>

        <div style={{ position: 'relative', marginBottom: 6 }}>
          <Search size={12} style={{ position: 'absolute', left: 7, top: 7, color: C.textMuted }} />
          <input autoFocus={!numeric} value={q} onChange={e => setF({ q: e.target.value })}
            placeholder="Search values, or a,b,c…"
            style={{ width: '100%', fontSize: 12, padding: '5px 7px 5px 24px', border: `1px solid ${C.inputBd}`, borderRadius: 5, background: C.inputBg, color: C.text, boxSizing: 'border-box' }} />
          {q && <button onClick={() => setF({ q: '' })} style={{ position: 'absolute', right: 5, top: 6, background: 'none', border: 'none', cursor: 'pointer' }}><X size={11} color={C.textMuted} /></button>}
        </div>

        {note && <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 4 }}>{note}</div>}
        {narrowed && (
          <div style={{ fontSize: 10, color: C.textMuted, marginBottom: 4 }} title="The list shows only the values in the rows the other column filters and the search leave (cascading, as in Excel). Clear those to see every value.">
            Only values left by the other filters
          </div>
        )}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
          <span style={{ fontSize: 10, color: C.textMuted }}>
            {sel.length ? `${sel.length} selected` : `${shown.length} value${shown.length === 1 ? '' : 's'}`}
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button onClick={selectAllShown} disabled={!shown.length} style={{ fontSize: 10, fontWeight: 700, color: C.primary, background: 'none', border: 'none', cursor: 'pointer' }}>Select shown</button>
            <button onClick={clearSel} disabled={!sel.length} style={{ fontSize: 10, color: C.textMuted, background: 'none', border: 'none', cursor: 'pointer' }}>Clear</button>
          </div>
        </div>

        <div style={{ maxHeight: 190, overflow: 'auto', border: `1px solid ${C.cardBorder}`, borderRadius: 6 }}>
          {shownCapped.length ? shownCapped.map(v => {
            const on = sel.includes(v)
            return (
              <label key={v} title={v} style={{ display: 'flex', alignItems: 'center', gap: 7, padding: '4px 8px', fontSize: 12, cursor: 'pointer', color: C.textSub, borderBottom: `1px solid ${C.headerBg}` }}>
                <span style={{ width: 14, height: 14, borderRadius: 3, border: `1.5px solid ${on ? C.primary : C.inputBd}`, background: on ? C.primary : C.card, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
                  {on && <Check size={10} color="#fff" />}
                </span>
                <input type="checkbox" checked={on} onChange={() => toggle(v)} style={{ display: 'none' }} />
                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }}>{v === '' ? '(blank)' : v}</span>
                {counts && (
                  <span style={{ fontSize: 10, color: counts.get(v) ? C.textMuted : C.inputBd, flexShrink: 0 }}
                    title={counts.get(v) ? `${counts.get(v).toLocaleString('en-IN')} rows` : 'No rows with the other filters — untick it'}>
                    {(counts.get(v) || 0).toLocaleString('en-IN')}
                  </span>
                )}
              </label>
            )
          }) : <div style={{ padding: 10, fontSize: 11, color: C.textMuted, textAlign: 'center' }}>No matching values</div>}
        </div>
        {shown.length > MAX_SHOWN && (
          <div style={{ fontSize: 10, color: C.textMuted, marginTop: 4 }}>Showing first {MAX_SHOWN} — refine the search.</div>
        )}

        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6, marginTop: 8 }}>
          <button onClick={() => onChange(null)} style={{ fontSize: 11, color: C.textMuted, background: 'none', border: 'none', cursor: 'pointer' }}>Reset column</button>
          <button onClick={onClose} style={{ fontSize: 11, fontWeight: 700, color: C.primary, background: 'none', border: 'none', cursor: 'pointer' }}>Done</button>
        </div>
      </div>
    </>
  )
}
