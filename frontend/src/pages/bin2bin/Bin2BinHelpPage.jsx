import { BookOpen, Calculator, Workflow, HelpCircle, PackageX } from 'lucide-react'
import { C } from '@/theme/colors'
import { Panel, DataTable } from '@/components/sz1/Sz1Ui'
import { BbaHeader, REASON_WORDS } from '@/components/bin2bin/BbaUi'

// BIN2BIN ALC — Help: the rules in plain words, the worked example (the same
// numbers as tests/test_bba_engine.py::test_worked_example), and the FAQ.

const FX = { fontFamily: 'ui-monospace, Consolas, monospace', fontSize: 12, background: C.pageBg, border: `1px solid ${C.cardBorder}`,
             borderRadius: 8, padding: '10px 12px', whiteSpace: 'pre-wrap', lineHeight: 1.6, margin: 0 }

const EXAMPLE = [
  { BIN: 'B1', CONTENTS: 'M_TEES 32 · M_JEANS 8', TOTAL: 40, BEST_STORE: 'HC02', CONT_PCT: 82.5, EXCESS: 7, RESULT: 'sent at 75%' },
  { BIN: 'B2', CONTENTS: 'M_TEES 16 · M_JEANS 4', TOTAL: 20, BEST_STORE: 'HB05', CONT_PCT: 80.0, EXCESS: 4, RESULT: 'sent at 75%' },
  { BIN: 'B4', CONTENTS: 'M_TEES 18 · M_JEANS 2', TOTAL: 20, BEST_STORE: 'HB05', CONT_PCT: 70.0, EXCESS: 6, RESULT: 'sent at 70% (cascade)' },
  { BIN: 'B3', CONTENTS: 'M_JEANS 30', TOTAL: 30, BEST_STORE: 'HD22', CONT_PCT: 13.3, EXCESS: null, RESULT: 'stays — below threshold' },
]

const FAQ = [
  ['Can a bin be split?', 'No. A bin goes whole to one store, or stays in the warehouse. That is what makes it bin-to-bin.'],
  ['Where does the requirement come from?', 'The live ARS grid, with the same formula as 1SZ ALC Step 2: max(MBQ − stock, 0), split by size with the Listing size ladder. Stock includes open Pending Allocation, so nothing approved is asked for twice.'],
  ['Where does the bin stock come from?', 'SAP LQUA (warehouse quants) pulled into Rep_Data, mapped to category and size through the product master. GRT ALC’s loaded Bin Master can be used instead.'],
  ['What is excess?', 'The units of a bin the store did not need. They still travel, because the bin moves whole. A higher threshold means less excess but fewer bins moved — the simulator on the Run page shows the trade-off.'],
  ['Why did my bin not move?', 'Open the session, click the bin. “Why?” shows what it holds, each pass’s best stores against the threshold, and who used the requirement first.'],
  ['Why must I choose the warehouse rule every time?', 'There is no default on purpose: a default of “any warehouse” once moved half of GRT ALC’s units across RDCs without anyone choosing it.'],
  ['What is a pack?', 'The store list, bin inventory and requirement frozen together. A run reads only a pack, so its inputs never change under it, and every session says exactly what it read.'],
  ['What does approve do?', 'After a re-check on live data, one transaction posts the session to Pending Allocation (session BBA-<id>, mode and source BIN2BIN, type GRT by default), updates MSA and the grid, and locks every bin it sends. The next inventory build skips locked bins, so no bin goes twice. Needs ACT_BBA_APPROVE.'],
  ['A bin changed since the run — what now?', 'The re-check compares the latest LQUA with what the session sends. Tick “approve without these bins”: they are neither posted nor locked and stay free for the next cycle.'],
  ['When does a lock end?', 'DISPATCHED when a newer LQUA shows the bin empty (checked on every LQUA inventory build, or “Check LQUA”); RELEASED by a revert, or by hand with a reason.'],
]

export default function Bin2BinHelpPage() {
  return (
    <div className="space-y-3" style={{ paddingBottom: 12 }}>
      <BbaHeader current="help" title="Help" subtitle="BIN2BIN ALC in plain words." />
      <Panel title="How a bin finds a store" icon={Calculator} collapseKey="bba-help-rule">
        <pre style={FX}>{`For each store, how much of the bin does it need?
  potential = Σ over the bin's categories (or category × size) of
                min(units of it in the bin, the store's remaining requirement)
  CONT %    = potential ÷ ALL units in the bin × 100

The bin goes WHOLE to the store with the highest CONT % — only if it is at least
the threshold (for example 75 %). No store priority: a tie goes to the store
that needs the bin's categories most, then to the biggest total requirement.

Excess = units in the bin the store did not need.
Cascading: bins that found no store at 80 % are tried again at 75 %, then 70 % …
           bins placed earlier stay placed.`}</pre>
      </Panel>
      <Panel title="The steps" icon={Workflow} collapseKey="bba-help-steps">
        <pre style={FX}>{`1 Prepare   A store list   (VW_MASTER_STORE: listed stores + plant master, filters)
            B bin inventory (SAP LQUA or GRT Bin Master → bins with their articles)
            C requirement  (the grid, for those stores and the categories the bins hold)
            D validate & freeze → the pack
2 Run       strategy · match level · threshold · warehouse rule → a session
3 Review    bins sent, bins left and why, stores, categories, passes, the log, exports
4 Approve   re-check on live data → Pend ALC rows (BBA-<id>, BIN2BIN, GRT) + one lock per bin
            → transfer list for the warehouse, in walking order · revert until a BDC / DO`}</pre>
      </Panel>
      <Panel title="Worked example — 4 bins, 3 stores, MAJ_CAT, cascading 75 → 70" icon={BookOpen} collapseKey="bba-help-example"
        tip="Requirement: HB05 TEES 30 · HC02 TEES 25, JEANS 10 · HD22 TEES 10, JEANS 4.">
        <DataTable rows={EXAMPLE} maxHeight={240} toolbar={false} />
        <div style={{ fontSize: 12, color: C.textSub, marginTop: 6 }}>3 of 4 bins moved · 80 units · excess 17 (21.25 %). B4 needed the 70 % step: B2 had already used HB05’s TEES.</div>
      </Panel>
      <Panel title="Why a bin stays" icon={PackageX} collapseKey="bba-help-reasons">
        <DataTable rows={Object.entries(REASON_WORDS).map(([k, v]) => ({ REASON: k, NAME: v.name, MEANS: v.help }))} maxHeight={320} toolbar={false} />
      </Panel>
      <Panel title="Questions" icon={HelpCircle} collapseKey="bba-help-faq">
        <div style={{ display: 'grid', gap: 10 }}>
          {FAQ.map(([q, a]) => (
            <div key={q}><div style={{ fontSize: 13, fontWeight: 700 }}>{q}</div><div style={{ fontSize: 12.5, color: C.textSub, lineHeight: 1.6 }}>{a}</div></div>
          ))}
        </div>
      </Panel>
    </div>
  )
}
