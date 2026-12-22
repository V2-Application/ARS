/**
 * Every hover card is a table (Table Standard 7.3 — user rule 2026-11-10: "all hovers should
 * looks like tables"): a header row and rows, never loose lines of text or a several-line
 * browser tooltip. Use HoverTable inside any hover card; GhTable shows its header tips with
 * TipLayer; a plain text tip ("what\n= how\nSource: …") becomes rows with tipRows.
 */
import { forwardRef, useImperativeHandle, useLayoutEffect, useRef, useState } from 'react'

// FloatCard: the floating white box every hover card sits in (fixed layer, above modals). It measures
// what it holds and widens itself (up to the screen) when the content is wider than `width`, then
// keeps itself on screen — so text never runs past the white box onto the page (user, 2026-11-10:
// "not visualize due to transparent"). at = {x, y, top} of the thing hovered (its rect).
export function FloatCard({ at, width = 340, className = 'p-3', children }) {
  const ref = useRef(null)
  const [fit, setFit] = useState(null)     // {w, h} measured
  useLayoutEffect(() => { setFit(null) }, [at, width])
  useLayoutEffect(() => {                   // after every render, before paint
    const el = ref.current
    if (!el) return
    const w = el.scrollWidth > el.clientWidth + 1 ? Math.min(el.scrollWidth + 8, window.innerWidth - 16) : el.offsetWidth
    const h = el.offsetHeight
    if (!fit || Math.abs(fit.w - w) > 1 || Math.abs(fit.h - h) > 1) setFit({ w, h })
  })
  const W = fit?.w || width
  const H = fit?.h || 0
  const room = window.innerHeight
  const below = room - at.y - 12, above = at.top - 12
  let top = H <= below || below >= above ? at.y + 4 : at.top - 4 - H
  top = Math.max(8, Math.min(top, room - H - 8))
  return (
    <span ref={ref} style={{ left: Math.max(8, Math.min(at.x, window.innerWidth - W - 8)), top, width: W }}
      className={`fixed z-[95] block bg-white border border-gray-200 rounded-lg shadow-xl text-xs text-gray-700 font-normal text-left whitespace-normal pointer-events-none ${className}`}>
      {children}
    </span>
  )
}

// The look of every hover table, in one place (user 2026-12-09: "hover should be looks like same msa rem
// opts"): HoverTable draws with it, and a card that draws its own table (rows that open a second card,
// counts that click) uses the same classes so it reads the same — white card, title line, bordered cells,
// grey header row, grey bold total rows, small grey note under the table.
export const HT = {
  card: 'bg-white border border-gray-200 rounded-lg shadow-xl text-xs text-gray-700 font-normal text-left normal-case tracking-normal leading-snug',
  title: 'block font-semibold text-gray-800 mb-1',
  table: 'w-full border-collapse text-[11px] normal-case tracking-normal',
  th: 'px-1.5 py-0.5 bg-gray-50 border border-gray-200 font-semibold text-gray-600 whitespace-nowrap',
  td: 'px-1.5 py-0.5 border border-gray-200 align-top',
  num: 'text-right tabular-nums',
  foot: 'bg-gray-50 font-semibold text-gray-800',
  note: 'block text-[10px] text-gray-400 mt-1',
}

// HoverTable: head = column titles (optional), rows = [[cell, cell, …]], foot = a total row or a
// list of total rows, align = per column 'left' | 'right'; title / note = a line above / below the table
export function HoverTable({ title, head, rows, foot, align = [], note, className = '' }) {
  const al = (i) => (align[i] === 'right' ? HT.num : 'text-left')
  const foots = foot ? (Array.isArray(foot[0]) ? foot : [foot]) : []
  return (
    <span className={`block ${className}`}>
      {title && <span className={HT.title}>{title}</span>}
      <table data-hn-skip="" className={HT.table}>
        {head && (
          <thead>
            <tr>{head.map((h, i) => (
              <th key={i} className={`${HT.th} ${al(i)}`}>{h}</th>))}
            </tr>
          </thead>
        )}
        <tbody>
          {(rows || []).map((r, ri) => (
            <tr key={ri}>{r.map((c, i) => (
              // a label | value card: the value wraps, long codes too, so the table fits its card
              <td key={i} className={`${HT.td} ${i === 0 && !head ? 'font-semibold text-gray-600 whitespace-nowrap bg-gray-50/60' : `text-gray-700${head ? '' : ' [overflow-wrap:anywhere]'}`} ${al(i)}`}>{c}</td>))}
            </tr>
          ))}
          {foots.map((f, fi) => (
            <tr key={`f${fi}`} className={HT.foot}>{f.map((c, i) => (
              <td key={i} className={`${HT.td} ${al(i)}`}>{c}</td>))}
            </tr>
          ))}
        </tbody>
      </table>
      {note && <span className={HT.note}>{note}</span>}
    </span>
  )
}

// a text tip → rows: the first line → What; then "= …" → How, "Label: value" (short label, e.g.
// "Source: …") → [Label, value], any other line → Note
export function tipRows(text) {
  if (text == null) return []
  if (Array.isArray(text)) return text
  const out = []
  for (const raw of String(text).split('\n')) {
    const t = raw.trim()
    if (!t) continue
    if (t.startsWith('= ')) out.push(['How', t.slice(2)])
    else if (!out.length) out.push(['What', t])
    else {
      const m = t.match(/^([A-Za-z][\w %/().-]{0,24}):\s+(.+)$/)
      out.push(m ? [m[1], m[2]] : ['Note', t])
    }
  }
  return out
}

// a renamed header's hover rows (GhTable and HeaderNamesLayer — user 2026-11-30: "changed name show me everywhere as
// hover or tooltips as applied and add internal also"): the name applied for every user, the page's own name, the
// column's internal name; shownNow false = an admin looking at the default names (Display › Header names: Default)
export function nameRows(shown, def, internal, shownNow = true) {
  return [
    ['Shown name', shownNow ? shown : `${shown} (your screen shows the default names — Display › Header names)`],
    ['Default name', def || '—'],
    ['Internal name', internal || '—'],
  ]
}

// the card for a tip (text or rows), placed at a header's rect; its own state, so showing it does
// not redraw the table. ref.show(tip, rect, title) / ref.hide()
export const TipLayer = forwardRef(function TipLayer(_, ref) {
  const [at, setAt] = useState(null)
  useImperativeHandle(ref, () => ({
    show: (tip, rect, title) => (tip ? setAt({ tip, title, x: rect.left, y: rect.bottom, top: rect.top }) : setAt(null)),
    hide: () => setAt(null),
  }), [])
  if (!at) return null
  return (
    <FloatCard at={at} width={380} className="p-2">
      <HoverTable title={at.title} rows={tipRows(at.tip)} />
    </FloatCard>
  )
})
