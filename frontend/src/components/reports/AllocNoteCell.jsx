/**
 * The plain-language result of an allocation line (backend alloc_notes.py, Part 8.38):
 * ALLOC_RESULT / ALLOC_WHY / ALLOC_NOTE / ALLOC_STEPS on ARS_LISTING_WORKING (article) and
 * ARS_ALLOC_WORKING (size line).
 *
 *   <AllocResultChip row={r} />   Sent in full / Sent in part / Not sent / Not needed / Not in this run
 *   <AllocNoteCell row={r} />     the note on one line; hover = a table: Result, Reason, Note, then
 *                                 every step (Table Standard 7.3: every hover card is a table)
 *
 * Rows from runs before the notes existed have no ALLOC_NOTE: the cell shows a dash, no hover.
 */
import { useState } from 'react'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'

const RESULT_COLOR = {
  'Sent in full': '#047857',
  'Sent in part': '#b45309',
  'Not sent': '#b91c1c',
  'Not needed': '#475569',
  'Not in this run': '#64748b',
}

export function AllocResultChip({ row }) {
  const r = row?.ALLOC_RESULT
  if (!r) return <span style={{ color: '#d1d5db' }}>—</span>
  const c = RESULT_COLOR[r] || '#475569'
  return (
    <span style={{ color: c, fontWeight: 600, fontSize: 10, whiteSpace: 'nowrap' }}>{r}</span>
  )
}

// "1. Round 1: sent 2 pcs." → ['1', 'Round 1: sent 2 pcs.']
function stepRows(steps) {
  return String(steps || '')
    .split('\n')
    .map(s => s.trim())
    .filter(Boolean)
    .map((s, i) => {
      const m = s.match(/^(\d+)\.\s+(.*)$/)
      return m ? [m[1], m[2]] : [String(i + 1), s]
    })
}

export function AllocNoteCell({ row, maxWidth = 420 }) {
  const [at, setAt] = useState(null)
  const note = row?.ALLOC_NOTE
  if (!note) return <span style={{ color: '#d1d5db' }}>—</span>
  const steps = stepRows(row.ALLOC_STEPS)
  return (
    <span
      onMouseEnter={e => { const b = e.currentTarget.getBoundingClientRect(); setAt({ x: b.left, y: b.bottom, top: b.top }) }}
      onMouseLeave={() => setAt(null)}
      style={{ display: 'block', maxWidth, whiteSpace: 'nowrap', overflow: 'hidden',
               textOverflow: 'ellipsis', cursor: 'default' }}>
      {note}
      {at && (
        <FloatCard at={at} width={460}>
          <HoverTable
            title="Why — in plain words"
            rows={[
              ['Result', row.ALLOC_RESULT || '—'],
              ['Reason', row.ALLOC_WHY || '—'],
              ['Note', note],
            ]}
          />
          {steps.length > 0 && (
            <HoverTable
              className="mt-2"
              title="How it went, step by step"
              head={['#', 'Step']}
              align={['right', 'left']}
              rows={steps}
            />
          )}
        </FloatCard>
      )}
    </span>
  )
}

export default AllocNoteCell
