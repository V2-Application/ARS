/**
 * Approve for a parked run is off when the run cannot be approved (FSD R-08, 2026-12-11).
 *
 * Every Parked Runs row from GET /listing/parked-runs carries `approve_block`
 * (backend parked_history.approve_block_reason): the plain reason when the run's STATUS is not
 * SUCCESS or its PARKED_STATUS is not PARKED, else null. The page turns the Approve button off
 * for such a run; hovering it shows this card. The card is a table (Table Standard 7.3: every hover
 * card is a table): run status, park status, where it stopped (when known) and the reason.
 * The server refuses such an approve with HTTP 409 anyway; this says so before the click.
 *
 *   <ApproveBlockHover run={r}><button disabled={busy || !!r.approve_block} …>Approve</button></ApproveBlockHover>
 *
 * A disabled button gets no mouse events, so the button inside should have pointer-events: none
 * while blocked (approveBlockedStyle) and this span takes the hover.
 */
import { useState } from 'react'
import { FloatCard, HoverTable } from '@/components/reports/HoverTable'

// pointer-events off on the disabled button so the wrapper below gets the hover
export const approveBlockedStyle = (run) => (run?.approve_block ? { pointerEvents: 'none' } : null)

export function ApproveBlockHover({ run, children }) {
  const [at, setAt] = useState(null)
  const reason = run?.approve_block
  if (!reason) return children
  const rows = [
    ['Run status', run.run_status || '—'],
    ['Park status', run.parked_status || '—'],
  ]
  if (run.fail_stage) rows.push(['Stopped at', run.fail_stage])
  rows.push(['Why', reason])
  return (
    <span
      data-testid="approve-blocked"
      onMouseEnter={e => { const b = e.currentTarget.getBoundingClientRect(); setAt({ x: b.left, y: b.bottom, top: b.top }) }}
      onMouseLeave={() => setAt(null)}
      style={{ display: 'inline-block', cursor: 'not-allowed' }}>
      {children}
      {at && (
        <FloatCard at={at} width={360} className="p-2">
          <HoverTable
            title="Approve is off for this run"
            rows={rows}
            note="Only a run with run status SUCCESS and park status PARKED can be approved."
          />
        </FloatCard>
      )}
    </span>
  )
}

export default ApproveBlockHover
