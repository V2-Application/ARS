/**
 * Searchable multi-select: type to search (code, name or the `extra` tokens), paste a list, arrow keys + Enter,
 * one-click groups (RDC / HUB / SEG / DIV …). Moved here unchanged from ListingPage 2026-11-30 so FA & CONS
 * Allocation picks stores and MAJ_CATs the same way (user: "selection of store and maj_cat as like listing page
 * with searchable feature").
 */
import { useState, useEffect, useRef } from 'react'
import { Filter, Search, ChevronDown, ChevronUp } from 'lucide-react'
import { C } from '@/theme/colors'

/* ── Searchable Multi-Select (dropdown only on search) ────────────────── */
export default function SearchSelect({ label, items, selected, setSelected, placeholder, labels, extra, groups, unit = 'stores' }) {
  const [search, setSearch] = useState('')
  const [open, setOpen] = useState(false)
  const [activeIdx, setActiveIdx] = useState(0)
  // Tags are collapsed by default once the user picks more than a handful —
  // we only show the count + first 3, and let the user expand to see all.
  const [tagsExpanded, setTagsExpanded] = useState(false)
  const ref = useRef(null)
  const listRef = useRef(null)

  // With a labels map (code → name from master), search matches either the
  // code or the name, and the dropdown shows "CODE — NAME".  The optional
  // `extra` map (code → "RDC HUB") widens the match to those tokens, and
  // `groups` ([{kind, code, stores}]) adds bulk-select rows when the query
  // hits an RDC/HUB code.
  const filtered = items.filter(s => {
    if (!search) return false
    const q = search.toLowerCase()
    return s.toLowerCase().includes(q)
      || (labels?.[s] || '').toLowerCase().includes(q)
      || (extra?.[s]  || '').toLowerCase().includes(q)
  }).slice(0, 40)

  // Rank matched groups so an exact code match (e.g. SSN "S") always surfaces
  // first, then prefix matches, then substrings; shorter codes win ties.
  // Without this, a short query like "s" is a substring of many longer codes
  // (MENS, LADIES, SSNL, …) and — combined with the old slice(0,6) in
  // SEG→DIV→SUB_DIV→SSN insertion order — pushed the exact SSN:S group off the
  // list so it never showed. Cap raised to 8 to leave room across kinds.
  const matchedGroups = (search && groups)
    ? (() => {
        const q = search.toLowerCase()
        const rank = c => { const lc = c.toLowerCase(); return lc === q ? 0 : lc.startsWith(q) ? 1 : 2 }
        return groups
          .filter(g => g.code.toLowerCase().includes(q))
          .sort((a, b) => rank(a.code) - rank(b.code) || a.code.length - b.code.length)
          .slice(0, 8)
      })()
    : []

  const toggleGroup = (g) => {
    setSelected(prev => {
      const allIn = g.stores.every(s => prev.includes(s))
      return allIn
        ? prev.filter(s => !g.stores.includes(s))        // deselect whole group
        : [...new Set([...prev, ...g.stores])]           // select whole group
    })
  }

  // Reset active index when filter results change
  useEffect(() => { setActiveIdx(0) }, [search])

  // Scroll active item into view when navigating with arrow keys
  useEffect(() => {
    if (!open || !listRef.current) return
    const el = listRef.current.querySelector(`[data-idx="${activeIdx}"]`)
    if (el) el.scrollIntoView({ block: 'nearest' })
  }, [activeIdx, open])

  // close dropdown on outside click
  useEffect(() => {
    const handler = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false) }
    document.addEventListener('mousedown', handler)
    return () => document.removeEventListener('mousedown', handler)
  }, [])

  const toggle = (item) => {
    setSelected(prev => prev.includes(item) ? prev.filter(x => x !== item) : [...prev, item])
  }

  const handleKeyDown = (e) => {
    if (!open || filtered.length === 0) {
      if (e.key === 'ArrowDown' && search) setOpen(true)
      return
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setActiveIdx(i => (i + 1) % filtered.length)
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setActiveIdx(i => (i - 1 + filtered.length) % filtered.length)
    } else if (e.key === 'Enter') {
      e.preventDefault()
      const item = filtered[activeIdx]
      if (item) toggle(item) // stay open so multiple items can be picked
    } else if (e.key === 'Escape') {
      setOpen(false)
    } else if (e.key === 'Tab') {
      setOpen(false)
    }
  }

  return (
    <div style={{ background: C.card, border: `1px solid ${C.cardBorder}`, borderRadius: 8, padding: 12 }}>
      <div style={{ fontSize: 11, fontWeight: 700, color: C.text, marginBottom: 4, display: 'flex', alignItems: 'center', gap: 4 }}>
        <Filter size={11} color={C.primary}/>
        {label}
        {selected.length === 0 && (
          <span style={{ fontSize: 9, color: C.textMuted, fontWeight: 400 }}>All</span>
        )}
      </div>

      {/* Selected tags — collapsed by default once > 3 picks */}
      {selected.length > 0 && (() => {
        const COLLAPSE_LIMIT = 3
        const showAll = tagsExpanded || selected.length <= COLLAPSE_LIMIT
        const visible = showAll ? selected : selected.slice(0, COLLAPSE_LIMIT)
        const hidden  = selected.length - visible.length
        return (
          <div style={{ display: 'flex', gap: 2, flexWrap: 'wrap', marginBottom: 4, alignItems: 'center' }}>
            <span style={{
              fontSize: 8, fontWeight: 700, color: '#fff', background: C.primary,
              padding: '1px 5px', borderRadius: 3,
            }}>
              {selected.length} selected
            </span>
            {visible.map(s => (
              <span key={s} onClick={() => toggle(s)}
                title={labels?.[s] ? `${labels[s]} — click to remove` : 'Click to remove'}
                style={{ fontSize: 8, padding: '1px 5px', borderRadius: 3, cursor: 'pointer',
                  background: C.primaryLt, color: C.primary, border: `1px solid ${C.primaryBd}` }}>
                {s} x
              </span>
            ))}
            {hidden > 0 && !tagsExpanded && (
              <button onClick={() => setTagsExpanded(true)}
                style={{ fontSize: 8, padding: '1px 5px', borderRadius: 3, cursor: 'pointer',
                  background: '#f1f5f9', color: C.textSub, border: '1px solid #e2e8f0',
                  display: 'inline-flex', alignItems: 'center', gap: 2 }}>
                <ChevronDown size={8}/> +{hidden} more
              </button>
            )}
            {tagsExpanded && selected.length > COLLAPSE_LIMIT && (
              <button onClick={() => setTagsExpanded(false)}
                style={{ fontSize: 8, padding: '1px 5px', borderRadius: 3, cursor: 'pointer',
                  background: '#f1f5f9', color: C.textSub, border: '1px solid #e2e8f0',
                  display: 'inline-flex', alignItems: 'center', gap: 2 }}>
                <ChevronUp size={8}/> collapse
              </button>
            )}
            <button onClick={() => setSelected([])}
              style={{ fontSize: 8, color: C.red, background: 'none', border: 'none', cursor: 'pointer', textDecoration: 'underline' }}>
              Clear
            </button>
          </div>
        )
      })()}

      {/* Search + Paste input */}
      <div ref={ref} style={{ position: 'relative' }}>
        <Search size={9} style={{ position: 'absolute', left: 5, top: 7, color: C.textMuted, pointerEvents: 'none' }}/>
        <input value={search}
          onChange={e => { setSearch(e.target.value); setOpen(true) }}
          onFocus={() => { if (search) setOpen(true) }}
          onKeyDown={handleKeyDown}
          onPaste={e => {
            e.preventDefault()
            const pasted = e.clipboardData.getData('text')
            // Parse pasted: comma, newline, tab, space separated
            const vals = pasted.split(/[,\n\t;]+/).map(v => v.trim()).filter(Boolean)
            if (vals.length > 1) {
              // Multi-paste: add all valid items
              const valid = vals.filter(v => items.includes(v))
              if (valid.length > 0) {
                setSelected(prev => [...new Set([...prev, ...valid])])
                setSearch('')
              } else {
                // Try case-insensitive match
                const lower = items.map(i => ({ orig: i, low: i.toLowerCase() }))
                const matched = vals.map(v => lower.find(l => l.low === v.toLowerCase())?.orig).filter(Boolean)
                if (matched.length > 0) setSelected(prev => [...new Set([...prev, ...matched])])
              }
            } else {
              setSearch(pasted.trim())
              setOpen(true)
            }
          }}
          placeholder={placeholder || 'Search or paste multiple...'}
          style={{ height: 24, fontSize: 10, padding: '0 6px 0 18', borderRadius: 4,
            border: '1px solid #e2e8f0', outline: 'none', background: '#fff',
            width: '100%', boxSizing: 'border-box' }}/>

        {/* Dropdown */}
        {open && search && (filtered.length > 0 || matchedGroups.length > 0) && (
          <div ref={listRef} style={{ position: 'absolute', top: 26, left: 0, right: 0, zIndex: 20,
            background: '#fff', border: '1px solid #e2e8f0', borderRadius: 4, boxShadow: '0 4px 12px rgba(0,0,0,0.1)',
            maxHeight: 160, overflowY: 'auto' }}>
            {/* Bulk-select rows — query matched an RDC/HUB code */}
            {matchedGroups.map(g => {
              const allIn = g.stores.every(s => selected.includes(s))
              const someIn = !allIn && g.stores.some(s => selected.includes(s))
              return (
                <div key={`${g.kind}:${g.code}`}
                  onClick={() => toggleGroup(g)}
                  title={allIn ? `Deselect all ${g.stores.length} ${unit} of ${g.kind} ${g.code}`
                               : `Select all ${g.stores.length} ${unit} of ${g.kind} ${g.code}`}
                  style={{ padding: '4px 8px', fontSize: 9, cursor: 'pointer',
                    display: 'flex', alignItems: 'center', gap: 5,
                    background: allIn ? C.primaryLt : '#f8fafc',
                    borderBottom: '1px solid #e2e8f0',
                    color: C.primary, fontWeight: 700 }}>
                  <input type="checkbox" checked={allIn} readOnly
                    ref={el => { if (el) el.indeterminate = someIn }}
                    style={{ margin: 0, width: 11, height: 11, cursor: 'pointer',
                      accentColor: C.primary, flexShrink: 0, pointerEvents: 'none' }}/>
                  {(() => {
                    const kc = {
                      RDC:     ['#eef2ff', C.primary, C.primaryBd],
                      HUB:     ['#ecfeff', '#0891b2', '#a5f3fc'],
                      SEG:     ['#ecfdf5', '#059669', '#a7f3d0'],
                      DIV:     ['#fffbeb', '#d97706', '#fde68a'],
                      SUB_DIV: ['#f5f3ff', '#7c3aed', '#ddd6fe'],
                      SSN:     ['#fdf2f8', '#db2777', '#fbcfe8'],
                    }[g.kind] || ['#eef2ff', C.primary, C.primaryBd]
                    return (
                      <span style={{ fontSize: 8, padding: '0 4px', borderRadius: 3,
                        background: kc[0], color: kc[1], border: `1px solid ${kc[2]}` }}>{g.kind}</span>
                    )
                  })()}
                  {g.code}
                  <span style={{ color: C.textMuted, fontWeight: 400 }}>
                    — {allIn ? 'deselect' : 'select'} all {g.stores.length} {unit}
                  </span>
                </div>
              )
            })}
            {filtered.map((item, idx) => {
              const isSel = selected.includes(item)
              const isActive = idx === activeIdx
              const bg = isActive ? '#dbeafe' : (isSel ? C.primaryLt : 'transparent')
              return (
                <div key={item} data-idx={idx}
                  onClick={() => toggle(item)}
                  onMouseEnter={() => setActiveIdx(idx)}
                  style={{ padding: '3px 8px', fontSize: 9, cursor: 'pointer',
                    display: 'flex', alignItems: 'center', gap: 5,
                    background: bg,
                    color: isSel ? C.primary : C.text,
                    fontWeight: isSel ? 700 : 400,
                    borderLeft: isActive ? `2px solid ${C.primary}` : '2px solid transparent' }}>
                  <input type="checkbox" checked={isSel} readOnly
                    style={{ margin: 0, width: 11, height: 11, cursor: 'pointer',
                      accentColor: C.primary, flexShrink: 0, pointerEvents: 'none' }}/>
                  <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {item}
                    {labels?.[item] && (
                      <span style={{ color: isSel ? C.primary : C.textMuted, fontWeight: 400 }}>
                        {' — '}{labels[item]}
                      </span>
                    )}
                  </span>
                  {extra?.[item] && (
                    <span style={{ color: C.textMuted, fontWeight: 400, fontSize: 8, flexShrink: 0 }}>
                      {extra[item].split(' ').join(' · ')}
                    </span>
                  )}
                </div>
              )
            })}
          </div>
        )}
        {open && search && filtered.length === 0 && matchedGroups.length === 0 && (
          <div style={{ position: 'absolute', top: 26, left: 0, right: 0, zIndex: 20,
            background: '#fff', border: '1px solid #e2e8f0', borderRadius: 4, padding: '6px 8px',
            fontSize: 9, color: C.textMuted }}>
            No match
          </div>
        )}
      </div>
    </div>
  )
}
